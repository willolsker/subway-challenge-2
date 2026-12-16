"""Coverage denominators and a ranked inventory of unresolved routing claims."""
from collections import defaultdict
from itertools import combinations
from math import floor

from pyproj import Transformer
from shapely.geometry import Point
from shapely.strtree import STRtree

from routing import StationRouter
from topology import US_FOOT_M, pair_id


def metric(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator}


def nearby(portals, stops, scope, radius):
    project = Transformer.from_crs(4326, 2263, always_xy=True).transform
    entries = [p for p in portals.values() if p["stop"] in stops and (p["entry"] or p["exit"])
               and p["kind"] in {"Stair", "Elevator", "Ramp", "Station House", "Easement - Street", "Escalator"}]
    points = [Point(*project(*p["lonLat"])) for p in entries]
    tree = STRtree(points)
    closest = {}
    for i, j in zip(*tree.query(points, predicate="dwithin", distance=radius / US_FOOT_M)):
        if i >= j:
            continue
        a, b = entries[i], entries[j]
        start, end = a["stop"], b["stop"]
        if (not scope.intersection((start, end)) or stops[start]["complexId"] == stops[end]["complexId"]
                or not ((a["exit"] and b["entry"]) or (b["exit"] and a["entry"]))):
            continue
        meters = floor(points[i].distance(points[j]) * US_FOOT_M * 100) / 100
        key = pair_id(start, end)
        candidate = (meters, *sorted((a["id"], b["id"])))
        if key not in closest or candidate < closest[key]:
            closest[key] = candidate
    return {key: {"straightLineLowerBoundM": val[0], "candidatePortals": list(val[1:]),
                  "status": "inferred", "evidence": ["portals#" + portal for portal in val[1:]]}
            for key, val in sorted(closest.items())}


def ride_visits(service):
    """A stop is ride-visitable when at least one public ride can include its call."""
    result = set()
    for pattern in service["patterns"]:
        calls = pattern["calls"]
        boards = [i for i, (_, pickup, _, _) in enumerate(calls) if pickup == 0]
        leaves = [i for i, (_, _, dropoff, _) in enumerate(calls) if dropoff == 0]
        if boards and leaves and boards[0] < leaves[-1]:
            result.update(stop for stop, pickup, dropoff, _ in calls[boards[0]:leaves[-1] + 1]
                          if pickup == 0 or dropoff == 0)
    return result


def audit(topology, inventory, stops, selected, near, public_reviews):
    router = StationRouter(topology.nodes, topology.edges)
    to = {edge["to"] for edge in topology.edges if edge["mode"] != "platform_access"
          and edge["status"] == "observed"}
    from_ = {edge["from"] for edge in topology.edges if edge["mode"] != "platform_access"
             and edge["status"] == "observed"}
    platform_count = defaultdict(int)
    for face in topology.boardings.values():
        platform_count[face["physicalPlatform"]] += 1
    gaps, audit_routes, summaries = [], [], []
    dated = inventory["status"] == "dated_schedule"
    required = inventory["required"]
    direction_rows = inventory["directions"] if dated else [
        {"id": stop + end, "parent": stop, "canBoard": True, "canAlight": True}
        for stop in sorted(selected) for end in ("N", "S")]
    valid_ride_visits = ride_visits(inventory)
    direction_parents = {item["id"]: item["parent"] for item in direction_rows}
    endpoint_status = {}
    usable_stops, anchored_stops = set(), set()
    surface = set(topology.portal_records)
    connectors = {}
    by_complex = defaultdict(list)
    for key, stop in stops.items():
        by_complex[stop["complexId"]].append(key)

    def gap(priority, subject, kind, reason, evidence=(), **details):
        gaps.append({"priority": priority, "subject": subject, "kind": kind, "reason": reason,
                     "evidence": list(evidence), **details})

    def check(kind, a, b, fare):
        report = router.route(a, b, paid_only=fare == "in_fare")
        passed = report["status"] == "ok" and (
            [e["event"] for e in report["gateEvents"]] == ["exit", "enter"] if fare == "out_of_fare"
            else not report["gateEvents"])
        audit_routes.append({"kind": kind, "from": a, "to": b, "expectedFare": fare, **report,
                             "passed": passed})
        return passed

    for item in direction_rows:
        gtfs_id, stop = item["id"], item["parent"]
        face = topology.boardings.get(gtfs_id)
        if face and face["parent"] != stop:
            face = None
        if dated and not item["stationId"]:
            face = None
        if face is None:
            endpoint_status[gtfs_id] = {"face": None, "usable": False, "streetAccess": False}
            item["endpoint"] = endpoint_status[gtfs_id]
            continue
        platform = face["physicalPlatform"]
        shared = platform_count[platform] > 1
        usable = (not item["canBoard"] or shared or platform in to) and (
            not item["canAlight"] or shared or platform in from_)
        can_enter = not item["canBoard"] or bool(surface.intersection(router.reachable(face["id"], reverse=True)))
        can_exit = not item["canAlight"] or bool(surface.intersection(router.reachable(face["id"])))
        if usable:
            usable_stops.add(stop)
        if can_enter and can_exit:
            anchored_stops.add(stop)
        endpoint_status[gtfs_id] = {"face": face["id"], "usable": usable,
                                    "streetAccess": can_enter and can_exit}
        item["endpoint"] = endpoint_status[gtfs_id]

    by_parent = defaultdict(list)
    for item in direction_rows:
        by_parent[item["parent"]].append(item["id"])
    l_terminal = {"L01", "L29"}  # published L line map
    confirmed_reversals = 0
    for stop in sorted(selected):
        name = stops[stop]["name"] if stop in stops else stop
        directions = by_parent[stop]
        missing = [item for item in directions if not endpoint_status[item]["face"]]
        unusable = [item for item in directions if not endpoint_status[item]["usable"]]
        if missing or unusable:
            gap(10 if stop in l_terminal else 15 if len(by_complex[stops[stop]["complexId"]]) > 1 else 25,
                stop, "boarding", f"{name}: missing a platform mapping or a usable walk/transfer endpoint.",
                directionIds=unusable, unmappedDirections=missing)
        if stop not in anchored_stops:
            gap(45 if stop in l_terminal else 70, stop, "street_access",
                f"{name}: at least one direction needs a documented street-to-platform path and fare boundary.")
        reviewed = topology.reversal_review.get(stop)
        if not reviewed:
            gap(12 if stop in l_terminal else 35, stop, "reversal_and_fare",
                f"{name}: resolve the within-stop reversal and physical fare boundaries.")
            continue
        faces = [topology.boardings[stop + end]["id"] for end in ("N", "S")]
        a, b = faces
        if reviewed["fare"] == "separate":
            separated = all(router.route(x, y, paid_only=True)["status"] == "no_path"
                            for x, y in ((a, b), (b, a)))
            if not separated:
                raise ValueError(f"False paid shortcut at {stop}")
            verified_street = [check("reversal", x, y, "out_of_fare") for x, y in ((a, b), (b, a))]
            if not all(verified_street):
                gap(20, stop, "public_reversal", f"{name}: separate fare areas; confirm public path and walk time.",
                    reviewed["evidence"])
            summaries.append({"id": stop, "fare": "separate", "streetPathVerified": all(verified_street)})
        else:
            if not all([check("reversal", a, b, "in_fare"), check("reversal", b, a, "in_fare")]):
                raise ValueError(f"Reviewed reversal missing a paid path at {stop}")
            summaries.append({"id": stop, "fare": "in_fare", "streetPathVerified": None})
        confirmed_reversals += 1

    relationships = defaultdict(set)
    for group in by_complex.values():
        for a, b in combinations(sorted(group), 2):
            if selected.intersection((a, b)):
                relationships[pair_id(a, b)].add("shared_complex")
    for constraint in inventory["transfers"]:
        if constraint.get("transfer_type") == "3":
            continue
        a, b = (direction_parents.get(constraint.get(key), constraint.get(key))
                for key in ("from_stop_id", "to_stop_id"))
        if a and b and a != b and selected.intersection((a, b)):
            relationships[pair_id(a, b)].add("gtfs_constraint")
    for walk in public_reviews:
        a, b = walk["stops"]
        if selected.intersection((a, b)):
            relationships[pair_id(a, b)].add("targeted_public_review")
            gap(7, pair_id(a, b), "public_walk", walk["reason"], walk["evidence"])
    inter_ids = {key for key, review in topology.connection_reviews.items()
                 if selected.intersection(key.split("~"))}
    inter_ids.update(edge["record"] for edge in topology.edges if edge["mode"] == "public_walk"
                     and edge["status"] == "observed" and
                     len(set(edge["record"].split("~"))) == 2 and selected.intersection(edge["record"].split("~")))
    for key in inter_ids:
        relationships[key].add("reviewed_path")
    for key in near:
        relationships[key].add("nearby_portals")

    verified_inter, verified_transfers = 0, 0
    for key, bases in sorted(relationships.items()):
        a, b = key.split("~")
        relation = {"id": key, "stops": [a, b], "status": "unknown", "basis": sorted(bases),
                    "fare": None, "evidence": [], "verifiedEndpointWalk": False}
        if key in topology.connection_reviews:
            claim = topology.connection_reviews[key]
            start, end = claim["nodes"]
            fare = claim["fare"]
            results = [check("transfer", x, y, fare) for x, y in ((start, end), (end, start))]
            if not all(results):
                raise ValueError(f"Reviewed relationship failed routing: {key}")
            relation.update(status="observed", fare=fare, evidence=claim["evidence"],
                            verifiedEndpointWalk=True)
            verified_inter += 1
            verified_transfers += 1
        elif key in inter_ids:
            # Public portal paths prove a street segment. Boarding-to-boarding access still needs a graph path.
            public_edges = [edge for edge in topology.edges if edge["record"] == key
                            and edge["mode"] == "public_walk" and edge["status"] == "observed"]
            endpoints = {stop: [face["id"] for face in topology.boardings.values() if face["parent"] == stop]
                         for stop in (a, b)}
            checks = [check("transfer", x, y, "out_of_fare")
                      for p, q in ((a, b), (b, a)) for x in endpoints[p] for y in endpoints[q]]
            traversable = any(checks)
            relation.update(status="observed" if traversable else "unknown",
                            fare="out_of_fare" if traversable else None, verifiedEndpointWalk=traversable,
                            verifiedPublicSegment=True,
                            evidence=sorted({ref for edge in public_edges for ref in edge["evidence"]}))
            verified_inter += traversable
            verified_transfers += traversable
        else:
            if "shared_complex" in bases or "gtfs_constraint" in bases:
                gap(18, key, "interline_transfer_and_fare",
                    "Confirm the accessible endpoints, walk path and physical fare crossings.")
            if key in near and "targeted_public_review" not in bases:
                candidate = near[key]
                meters = candidate["straightLineLowerBoundM"]
                reason = ("Coincident mapped portals. Confirm a shared public entrance or a duplicate map point."
                          if meters == 0 else
                          "Close portals. Verify pedestrian route, street crossing, fare policy and timed bounds.")
                gap(30 if meters < 75 else 55, key, "public_walk", reason,
                    candidate["evidence"], straightLineLowerBoundM=candidate["straightLineLowerBoundM"])
        connectors[key] = relation

    for item in inventory["issues"]:
        gap(5, str(item.get("id", inventory["date"])), "service_inventory", item["kind"],
            detail=item)
    for item in topology.claims:
        if item["status"] == "conflicting" and not item.get("resolved"):
            gap(8, item["id"], item["kind"], item.get("reason", "Conflicting input requires review."),
                item["evidence"])
    for route in audit_routes:
        if route["passed"] and route["costCoverage"] == "unknown":
            gap(42, pair_id(route["from"], route["to"]), "walk_time", "Verified path lacks measured or bounded walking time.")
    ranked = {}
    for item in gaps:
        ranked[(item["kind"], item["subject"])] = item
    gaps = sorted(ranked.values(), key=lambda item: (item["priority"], item.get("straightLineLowerBoundM", 0),
                                                   item["kind"], item["subject"]))

    represented = {item["id"] for item in inventory["parents"] if item["id"] in stops and item["stationId"] is not None}

    def target_count(parents):
        return sum(bool(parents.intersection(item["parentIds"])) for item in required)

    ride_stops = {direction_parents[stop] for stop in valid_ride_visits if stop in direction_parents}
    through = represented & ride_stops
    passed_routes = [r for r in audit_routes if r["passed"]]
    return ({
        "stopsRepresented": metric(target_count(represented), len(required)),
        "gtfsParentsRepresented": metric(len(represented), len(inventory["parents"])),
        "complexesRepresented": len({stops[stop]["complexId"] for stop in represented}),
        "scheduledDirectionsWithUsableEndpoints": metric(
            sum(item["usable"] for item in endpoint_status.values()), len(direction_rows)) if dated else metric(None, None),
        "provisionalDirectionsWithUsableEndpoints": metric(
            sum(item["usable"] for item in endpoint_status.values()), len(direction_rows)) if not dated else None,
        "physicalDirectionMappings": metric(sum(item["face"] is not None for item in endpoint_status.values()), len(direction_rows)),
        "directionsWithStreetAccess": metric(sum(item["streetAccess"] for item in endpoint_status.values()), len(direction_rows)),
        "stopsWithUsableEndpoint": metric(target_count(usable_stops & represented), len(required)),
        "stopsWithAtLeastOneStreetAccessibleDirection": metric(target_count(anchored_stops & represented), len(required)),
        "rideVisitableStops": metric(target_count(through), len(required)) if dated else metric(None, None),
        "rideVisitableStopsWithStreetAccess": metric(target_count(through & anchored_stops), len(required)) if dated else metric(None, None),
        "interchangeRelationshipsVerified": metric(verified_inter, len(relationships)),
        "reversalAndFareRelationshipsVerified": metric(confirmed_reversals, len(selected)),
        "physicalFareRelationshipsVerified": metric(confirmed_reversals + verified_transfers, len(selected) + len(relationships)),
        "verifiedRoutesWithMeasuredOrBoundedTimes": metric(sum(r["costCoverage"] == "bounded" for r in passed_routes), len(passed_routes)),
        "verifiedRoutesWithMeasuredOrBoundedDistances": metric(sum(r["distanceM"] is not None for r in passed_routes), len(passed_routes)),
        "rideVisitableStopIds": sorted(item["id"] for item in required if through.intersection(item["parentIds"])) if dated else None,
    }, gaps, summaries, list(connectors.values()), audit_routes, endpoint_status)
