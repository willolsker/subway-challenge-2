"""Deterministic, non-routable station reconstruction from planar source geometry.

All links here are candidates, not walking transitions. Track centerlines do not
locate platform edges, prove active boarding or identify grade/fare separation.
"""
from collections import defaultdict
from itertools import combinations

from shapely import force_2d
from shapely.geometry import LineString, Point
from shapely.ops import linemerge, unary_union

METERS_PER_FOOT = 1200 / 3937
SEARCH_RADIUS_M = 120
SEARCH_MAX_OFFSET_M = 75
PARALLEL_MIN_LENGTH_M = 25
PARALLEL_MIN_SPACING_M = 2.5
PARALLEL_MAX_SPACING_M = 25


def line_parts(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type == "LineString":
        return [geometry]
    return [line for part in getattr(geometry, "geoms", ()) for line in line_parts(part)]


def clipped_tracks(network, region):
    grouped = defaultdict(list)
    sources = defaultdict(set)
    for offset in network.sindex.query(region, predicate="intersects"):
        row = network.iloc[offset]
        name = row.RouteName
        if not name:
            continue
        parts = line_parts(force_2d(row.geometry).intersection(region))
        if parts:
            grouped[name].extend(parts)
            sources[name].add(str(row.GlobalID))
    result = {}
    for name, parts in sorted(grouped.items()):
        merged = unary_union(parts)
        if merged.geom_type == "MultiLineString":
            merged = linemerge(merged)
        segments = [line for line in line_parts(merged) if line.length * METERS_PER_FOOT >= 1]
        if segments:
            result[name] = (segments, sorted(sources[name]))
    return result


def local_coordinates(line, origin):
    """Store metric offsets from the exact projected station origin."""
    return [[round((x - origin.x) * METERS_PER_FOOT, 2),
             round((y - origin.y) * METERS_PER_FOOT, 2)]
            for x, y in line.coords]


def parallel_spacing(a, b):
    """Conservative plan-view test; overlapping samples must track along both lines."""
    if min(a.length, b.length) * METERS_PER_FOOT < PARALLEL_MIN_LENGTH_M:
        return None
    # Sample the shorter segment, and require the projections to cover most
    # of its length (crossings/perpendicular tracks fail this criterion).
    if a.length > b.length:
        a, b = b, a
    points = [a.interpolate(a.length * i / 8) for i in range(9)]
    offsets = [point.distance(b) * METERS_PER_FOOT for point in points]
    projections = [b.project(point) for point in points]
    if (min(offsets) < PARALLEL_MIN_SPACING_M or max(offsets) > PARALLEL_MAX_SPACING_M
            or max(offsets) - min(offsets) > max(3, min(offsets) * .6)
            or max(projections) - min(projections) < .75 * a.length):
        return None
    return [round(min(offsets), 2), round(max(offsets), 2)]


def reconstruct_spatial(stop, roster, origin, envelope_matches, network, project, portal_coords):
    """Build a scoped candidate graph (one record per GTFS parent)."""
    envelope = envelope_matches[0] if len(envelope_matches) == 1 else None
    tracks = clipped_tracks(network, envelope[1]) if envelope else {}
    method = "matched_envelope" if tracks else "station_point_search"
    if not tracks:
        # An unmatched envelope is not silently replaced by an invented one.
        # Keep nearby tracks in a clearly weaker search-region candidate set.
        tracks = clipped_tracks(network, origin.buffer(SEARCH_RADIUS_M / METERS_PER_FOOT))
        tracks = {name: item for name, item in tracks.items()
                  if min(line.distance(origin) for line in item[0]) * METERS_PER_FOOT <= SEARCH_MAX_OFFSET_M}
    result = {
        "v": 1, "id": stop["id"], "stationId": stop["stationId"], "complexId": roster["Complex ID"],
        "status": "inferred" if tracks else "unknown", "routable": False, "name": stop["name"],
        "geometryMethod": method if tracks else "no_track_geometry",
        "originLonLat": stop["lonLat"], "originStatePlaneFt": [origin.x, origin.y],
        "coordinateSystem": "EPSG:2263 planar meter offsets from originStatePlaneFt",
        "envelopeCandidates": sorted(key for key, _ in envelope_matches),
        "matchedEnvelope": envelope[0] if envelope else None,
        "searchRegion": {"radiusM": SEARCH_RADIUS_M, "maxTrackOffsetM": SEARCH_MAX_OFFSET_M}
                        if method == "station_point_search" else None,
        "structure": roster["Structure"], "daytimeRoutes": stop["daytimeRoutes"],
        "directionLabels": {d: roster[key] for d, key in
                            (("N", "North Direction Label"), ("S", "South Direction Label"))},
        "evidence": ["stations#" + stop["stationId"], "tracks#DOS_Track_Network"]
                    + (["envelopes#" + envelope[0]] if envelope else []),
        "tracks": [], "portals": [], "parallelTrackPairs": [],
        "directionCandidates": {}, "equipmentAccessCandidates": [], "complexPortalCandidates": [],
        "unresolved": ["platform_edges_and_levels", "track_boarding_assignments",
                       "portal_landings", "paid_connectivity", "walking_distances_and_times"],
    }
    for name, (segments, source_ids) in tracks.items():
        result["tracks"].append({
            "id": name, "status": "inferred", "role": "track_centerline_candidate",
            "sourceGlobalIds": source_ids,
            "segmentsM": [local_coordinates(line.simplify(.2 / METERS_PER_FOOT), origin) for line in segments],
            "clipLengthM": round(sum(line.length for line in segments) * METERS_PER_FOOT, 2),
            "stationPointOffsetM": round(min(origin.distance(line) for line in segments) * METERS_PER_FOOT, 2),
        })
    for portal_id, kind, entry, exit_ in stop.get("portals", []):
        point = Point(*project(*portal_coords[portal_id]))
        candidates = []
        for name, (segments, _) in tracks.items():
            line = min(segments, key=lambda x: x.distance(point))
            nearest = line.interpolate(line.project(point))
            candidates.append({"track": name, "planOffsetM": round(point.distance(nearest) * METERS_PER_FOOT, 2),
                               "projectionM": local_coordinates(nearest, origin)[0]})
        candidates.sort(key=lambda x: (x["planOffsetM"], x["track"]))
        result["portals"].append({
            "id": portal_id, "kind": kind, "entry": entry, "exit": exit_,
            "positionM": local_coordinates(point, origin)[0],
            "trackProjections": candidates, "evidence": ["portals#" + portal_id],
        })
    for a, b in combinations(tracks, 2):
        # Use the longest connected clip of each named track; never join
        # disconnected lines artificially. No claim of adjacency or same level.
        first = max(tracks[a][0], key=lambda x: x.length)
        second = max(tracks[b][0], key=lambda x: x.length)
        spacing = parallel_spacing(first, second)
        if spacing:
            # A geometric midpoint trace is useful for rendering the island
            # hypothesis. It is not a measured platform or a walkable line.
            short, long = (first, second) if first.length <= second.length else (second, first)
            midpoints = []
            for i in range(9):
                point = short.interpolate(short.length * i / 8)
                opposite = long.interpolate(long.project(point))
                midpoint = Point((point.x + opposite.x) / 2, (point.y + opposite.y) / 2)
                midpoints.append(local_coordinates(midpoint, origin)[0])
            result["parallelTrackPairs"].append({
                "tracks": [a, b], "spacingSampleRangeM": spacing, "status": "inferred",
                "islandMidlineHypothesisM": midpoints,
                "layoutHypotheses": ["shared_island_if_same_level_and_adjacent",
                                     "separate_platforms_if_both_boardable",
                                     "non_boarding_or_other_level_tracks"],
                "selectedLayout": None,
            })
    return result


def annotate_reconstruction(spatial, service, assets, topology, scope):
    """Attach schedule and equipment constraints without promoting assumptions."""
    by_stop = defaultdict(list)
    by_complex = defaultdict(list)
    for key, row in spatial.items():
        by_complex[row["complexId"]].append(key)
    for a in assets:
        if a["stop"]:
            by_stop[a["stop"]].append(a)
    directions = defaultdict(list)
    parent = {}
    for item in service["directions"]:
        directions[item["parent"]].append(item)
        parent[item["id"]] = item["parent"]
    # Pattern neighbors indicate shared track-name candidates, not continuity
    # of passenger service on that physical track (express skips are possible).
    adjacent = defaultdict(set)
    for pattern in service["patterns"]:
        calls = [call[0] for call in pattern["calls"]]
        for a, b in zip(calls, calls[1:]):
            if a in parent and b in parent and parent[a] != parent[b]:
                adjacent[a].add((pattern["routeId"], "next", parent[b]))
                adjacent[b].add((pattern["routeId"], "previous", parent[a]))
    track_sets = {key: {t["id"] for t in row["tracks"]} for key, row in spatial.items()}
    for key in sorted(scope.intersection(spatial)):
        record = spatial[key]
        track_ids = track_sets[key]
        portals = {p["id"]: p for p in record["portals"]}
        # Entrance records for complex members are relevant context but are
        # not silently relabeled as entrances serving this parent.
        for other in sorted(by_complex[record["complexId"]]):
            if other == key:
                continue
            for p in spatial[other]["portals"]:
                record["complexPortalCandidates"].append({"portal": p["id"], "ownerParent": other,
                                                          "entry": p["entry"], "exit": p["exit"],
                                                          "evidence": p["evidence"]})
        for asset in by_stop[key]:
            flags = asset["flags"]
            match = asset.get("portalMatch", {})
            if (asset["serviceStatus"] != "IFIS" or asset["kind"] != "Elevator"
                    or flags.get("Street Access") != "YES"):
                continue
            sides = {"Northbound": ["N"], "Southbound": ["S"], "Both": ["N", "S"]}.get(
                flags.get("Elevator Direction Serviced"), [])
            if match.get("status") != "candidate" or match.get("portal") not in portals:
                continue
            portal = portals[match["portal"]]
            record["equipmentAccessCandidates"].append({
                "asset": asset["id"], "portal": portal["id"], "directions": sides,
                "entry": portal["entry"], "exit": portal["exit"],
                "status": "inferred", "basis": "unique_parent_and_nearby_street_elevator",
                "platformAccessFlag": flags.get("Elevator Platform Access"),
                "numberOfLandings": flags.get("Elevator Number of Landings"),
                "mezzanineAccessFlags": [flags.get(field) for field in
                                          ("Elevator Mezzanine 1 Access", "Elevator Mezzanine 2 Access")],
                "twoLandingStreetPlatformCandidate": (
                    flags.get("Elevator Platform Access") == "+"
                    and flags.get("Elevator Number of Landings") == "2"),
                "matchDistanceM": match["candidates"][0][1],
                "evidence": [asset["evidence"], *portal["evidence"]],
            })
        items = directions[key] if service["status"] == "dated_schedule" else [
            {"id": key + d, "canBoard": None, "canAlight": None, "services": []} for d in ("N", "S")]
        for d in items:
            name = d["id"]
            known = topology.boardings.get(name)
            neighbors = [{"route": route, "relation": relation, "parent": other,
                          "sharedTrackNames": sorted(track_ids & track_sets.get(other, set()))}
                         for route, relation, other in sorted(adjacent[name])]
            # Prefer track names found at both adjacent public stops for
            # the same route, but keep every geometry candidate. Shared
            # names do not determine track direction or boarding.
            support = defaultdict(lambda: {"previous": set(), "next": set()})
            for neighbor in neighbors:
                support[neighbor["route"]][neighbor["relation"]].update(neighbor["sharedTrackNames"])
            route_support = {route: {"bothSides": sorted(sides["previous"] & sides["next"]),
                                     "eitherSide": sorted(sides["previous"] | sides["next"])}
                             for route, sides in sorted(support.items())}
            record["directionCandidates"][name] = {
                "canBoard": d["canBoard"], "canAlight": d["canAlight"], "services": d["services"],
                "trackCandidates": sorted(track_ids), "neighborHints": neighbors,
                "trackNameSupportByRoute": route_support,
                "equipmentAccessCandidates": [a["asset"] for a in record["equipmentAccessCandidates"]
                                              if name[-1:] in a["directions"]],
                "reviewedFace": known["id"] if known else None,
                "selectedTrack": known["track"] if known else None,
            }
        record["reviewedLayout"] = topology.layouts.get(key)
        record["reviewedFare"] = topology.reversal_review.get(key)
        yield record


def reconstruction_metrics(records, selected):
    rows = [r for r in records if r["id"] in selected]
    return {
        "parents": len(rows),
        "withTrackGeometry": sum(bool(r["tracks"]) for r in rows),
        "matchedEnvelopeGeometry": sum(r["geometryMethod"] == "matched_envelope" for r in rows),
        "stationPointSearchGeometry": sum(r["geometryMethod"] == "station_point_search" for r in rows),
        "withPortalProjections": sum(bool(r["portals"] and r["tracks"]) for r in rows),
        "withParallelTrackHypotheses": sum(bool(r["parallelTrackPairs"]) for r in rows),
        "withEquipmentAccessCandidates": sum(bool(r["equipmentAccessCandidates"]) for r in rows),
        "withTwoLandingStreetPlatformCandidates": sum(any(a["twoLandingStreetPlatformCandidate"]
                                                          for a in r["equipmentAccessCandidates"]) for r in rows),
        "withComplexPortalContext": sum(bool(r["complexPortalCandidates"]) for r in rows),
        "directionsWithNeighborTrackNameSupport": sum(any(s["eitherSide"] for s in d["trackNameSupportByRoute"].values())
                                                      for r in rows for d in r["directionCandidates"].values()),
        "directionsWithTrackCandidates": sum(bool(d["trackCandidates"]) for r in rows
                                             for d in r["directionCandidates"].values()),
        "directionsWithReviewedFace": sum(bool(d["reviewedFace"]) for r in rows
                                          for d in r["directionCandidates"].values()),
        "publishedWalkingTransitions": 0,
    }


def transfer_reconstruction(records, relationships):
    """For already identified pairs, derive planar approaches, not new paths."""
    by_id = {row["id"]: row for row in records}

    def absolute(row, xy):
        return tuple(offset + origin * METERS_PER_FOOT
                     for offset, origin in zip(xy, row["originStatePlaneFt"]))

    def lines(row):
        return [(track["id"], LineString([absolute(row, xy) for xy in segment]))
                for track in row["tracks"] for segment in track["segmentsM"] if len(segment) >= 2]

    for relation in relationships:
        a, b = relation["stops"]
        if a not in by_id or b not in by_id:
            yield {"id": relation["id"], "parents": [a, b], "basis": relation["basis"],
                   "status": "unknown", "routable": False,
                   "missingParents": [key for key in (a, b) if key not in by_id],
                   "reviewedRelationshipStatus": relation["status"], "reviewedFare": relation["fare"],
                   "minimumCandidateTrackPlanSeparation": None, "geometryMethods": [],
                   "portalPairCandidates": [], "walkingDistanceM": None, "walkingTimeS": None,
                   "evidence": relation["evidence"]}
            continue
        first, second = by_id[a], by_id[b]
        first_lines, second_lines = lines(first), lines(second)
        separation = min(((x.distance(y), tx, ty) for tx, x in first_lines
                          for ty, y in second_lines), default=None)
        approaches = []
        for start, end in ((first, second), (second, first)):
            pairs = [(Point(absolute(start, x["positionM"])).distance(Point(absolute(end, y["positionM"]))),
                      x["id"], y["id"])
                     for x in start["portals"] if x["exit"] is True
                     for y in end["portals"] if y["entry"] is True]
            if pairs:
                distance, x, y = min(pairs)
                approaches.append({"exitPortal": x, "entryPortal": y,
                                   "planSeparationM": round(distance, 2)})
        yield {"id": relation["id"], "parents": [a, b], "basis": relation["basis"],
               "status": "inferred", "routable": False,
               "reviewedRelationshipStatus": relation["status"], "reviewedFare": relation["fare"],
               "minimumCandidateTrackPlanSeparation": ({"separationM": round(separation[0], 2),
                                                       "tracks": list(separation[1:])} if separation else None),
               "geometryMethods": [first["geometryMethod"], second["geometryMethod"]],
               "portalPairCandidates": approaches, "walkingDistanceM": None, "walkingTimeS": None,
               "evidence": [*first["evidence"], *second["evidence"], *relation["evidence"]]}
