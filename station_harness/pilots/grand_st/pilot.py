"""Replay the curated Grand St (L) example on the project's MTA downloads."""
import argparse
from collections import defaultdict, deque
from copy import deepcopy
import json
from pathlib import Path
import sys

from shapely import from_wkt
from shapely.geometry import Point
from shapely.ops import unary_union

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "station_harness"))

from compile import prepare_spatial, read_csv, sources
from harness import apply_packets, write_text

# NYC State Plane EPSG:2263 is in US survey feet.
METERS_PER_FOOT = 1200 / 3937


def require(condition, message):
    if not condition:
        raise ValueError(message)


def nearest(point, targets):
    return sorted((point.distance(geometry) * METERS_PER_FOOT, key)
                  for key, geometry in targets.items())


def fare_path(graph, start, goal, *, paid, elevator_only=False, street=None):
    """Traverse station paths and count fare events. Street is a test fixture."""
    adjacent = defaultdict(list)
    for a, b, mode, travel, fare, _, _ in graph["edges"]:
        adjacent[a].append((b, mode, "enter" if fare == "enter_at_end" else None))
        if travel == "both":
            adjacent[b].append((a, mode, "exit" if fare == "enter_at_end" else None))
    if street:
        a, b = street
        adjacent[a].append((b, "street", None))
        adjacent[b].append((a, "street", None))

    pending = deque([(start, paid, ())])
    seen = {(start, paid)}
    while pending:
        node, inside, events = pending.popleft()
        if node == goal:
            return events
        for dest, mode, event in adjacent[node]:
            if (elevator_only and mode == "stairs") or (mode == "street" and inside):
                continue
            if (event == "enter" and inside) or (event == "exit" and not inside):
                continue
            next_paid = event == "enter" or (inside and event != "exit")
            state = (dest, next_paid)
            if state not in seen:
                seen.add(state)
                pending.append((*state, events + (event,) if event else events))
    return None


def run(data, compiled, review, *, baseline=None):
    complex_id, stop_id = review["id"], review["stop"]
    if baseline is None:
        with (compiled / "stations.jsonl").open() as file:
            baseline = next(row for row in map(json.loads, file) if row["id"] == complex_id)
    graph = deepcopy(baseline)
    stop, = graph["stops"]
    require(stop["id"] == stop_id and not graph["edges"] and not graph["faces"],
            "Expected the notes-only Grand St baseline. Use an unpatched compiler output.")

    paths = sources(data)
    project, envelopes, network = prepare_spatial(paths)
    footprint, = [geom for group in envelopes.values() for env_id, geom in group
                  if env_id == stop["envelope"]]
    track_names = {name for name, _ in stop["trackCandidatesFt"]}
    require(len(track_names) == 2, "Expected two candidate tracks for this station")
    tracks = {
        name: unary_union([g.intersection(footprint) for g in network.loc[
            network["RouteName"] == name, "geometry"]])
        for name in sorted(track_names)
    }
    require(all(not track.is_empty for track in tracks.values()), "Expected both active track clips")

    portals = {node[0]: Point(*project(*node[4])) for node in graph["nodes"]}
    require(portals.keys() == review["portals"].keys(), "Portal inventory differs from the review")
    kinds = {portal: kind for portal, kind, _, _ in stop["portals"]}
    require(all(enter is True and exit_ is True for _, _, enter, exit_ in stop["portals"]),
            "Pilot assumes two-way use for each recorded approach")
    elevator_portals = {p: pt for p, pt in portals.items() if kinds[p] == "Elevator"}
    assets = {r["Equipment Code"]: r for r in read_csv(paths["equipment"])
              if r["Station MRN"] == stop["stationId"] and r["Service Status Code"] == "IFIS"}
    require(set(assets) == {code for _, _, code in review["portals"].values() if code},
            "Elevator inventory differs from the review")
    by_direction, equipment_matches = {}, {}
    for code, asset in sorted(assets.items()):
        require(asset["Street Access"] == "YES" and asset["Elevator Platform Access"] == "+"
                and asset["Elevator Number of Landings"] == "2",
                f"Expected a two-landing street/platform elevator for {code}")
        direction = {"Northbound": "N", "Southbound": "S"}[asset["Elevator Direction Serviced"]]
        asset_pt = Point(*project(*from_wkt(asset["Georeference"]).coords[0]))
        (distance, portal), (other_distance, _) = nearest(asset_pt, elevator_portals)
        require(distance <= 6 and other_distance - distance >= 10, f"Ambiguous match for {code}")
        require(review["portals"][portal][1:] == [direction, code],
                f"Asset match for {code} disagrees with the reference")
        require("transfer across the platform" in asset["Alternative Route"].lower(),
                f"Equipment guidance for {code} no longer corroborates opposite-side access")
        portal_track = nearest(portals[portal], tracks)[0][1]
        require(nearest(asset_pt, tracks)[0][1] == portal_track,
                f"Asset and portal points disagree about the nearest track for {code}")
        by_direction[direction] = portal_track
        equipment_matches[code] = {"portal": portal, "distanceM": round(distance, 2),
                                   "nextNearestM": round(other_distance, 2), "direction": direction}
    require(set(by_direction) == set(review["directions"]) and set(by_direction.values()) == track_names,
            "Directional elevators do not resolve to distinct track candidates")
    track_direction = {track: direction for direction, track in by_direction.items()}

    def platform(direction):
        return f"{stop_id}.platform-{direction}"

    for direction, track in sorted(by_direction.items()):
        graph["nodes"].append([platform(direction), "platform", stop_id, -1, None,
                               "grand-st#platform-layout"])
        graph["faces"].append([platform(direction), track, direction, "grand-st#track-fit"])

    approaches = {}
    for portal, point in portals.items():
        (distance, track), (other_distance, _) = nearest(point, tracks)
        direction = track_direction[track]
        corner, expected_direction, code = review["portals"][portal]
        require(direction == expected_direction, f"Geometry disagrees with review at {portal}")
        require((kinds[portal] == "Elevator") == bool(code), f"Wrong entrance mode at {portal}")
        approaches[portal] = {"corner": corner, "direction": direction,
                              "mode": kinds[portal], "trackCandidate": track,
                              "trackMarginM": round(other_distance - distance, 2)}
        outside, inside = portal + ".unpaid", portal + ".paid"
        evidence = "grand-st#fare-approach"
        graph["nodes"].extend([
            [outside, "unpaid_landing", stop_id, -1, None, evidence],
            [inside, "paid_gate_landing", stop_id, -1, None, evidence],
        ])
        graph["edges"].extend([
            [portal, outside, "elevator" if code else "stairs", "both", "none", None, evidence],
            [outside, inside, "gate", "both", "enter_at_end", None, evidence],
            [inside, platform(direction), "walk", "both", "none", None, evidence],
        ])

    graph["unknown"] = [
        [stop_id, "entry_path_distances", "unmeasured"],
        [stop_id, "physical_gate_bank_count_and_positions", "logical_boundaries_only"],
        [stop_id, "physical_portal_landing_positions", "logical_landings_only"],
        [stop_id, "opposite_direction_street_walk", "requires_pedestrian_network"],
    ]
    apply_packets({complex_id: graph}, [], {})

    verified = []
    for portal, (_, direction, code) in review["portals"].items():
        opposite = platform("S" if direction == "N" else "N")
        require(fare_path(graph, portal, platform(direction), paid=False) == ("enter",),
                f"Broken board path at {portal}")
        require(fare_path(graph, platform(direction), portal, paid=True) == ("exit",),
                f"Broken exit path at {portal}")
        require(fare_path(graph, portal, opposite, paid=False) is None,
                f"Unexpected access to the opposite platform from {portal}")
        require(fare_path(graph, portal, platform(direction), paid=False,
                          elevator_only=True) == (("enter",) if code else None),
                f"Wrong step-free access at {portal}")
        verified.extend(["entry", "exit", "opposite-platform", "step-free"])

    street_fixture = tuple(elevator_portals)
    for a, b in [("N", "S"), ("S", "N")]:
        require(fare_path(graph, platform(a), platform(b), paid=True) is None,
                "Unexpected in-station reversal")
        require(fare_path(graph, platform(a), platform(b), paid=True,
                          street=street_fixture) == ("exit", "enter"),
                "A route via the street must cross both fare boundaries")
        verified.extend(["no-in-station-reversal", "street-reversal-exit-and-enter"])

    result_path = compiled / "station-results" / f"{complex_id}.json" if compiled else None
    previous = json.loads(result_path.read_text()) if result_path and result_path.exists() else {}
    return {
        "station": graph,
        "boarding": review["directions"],
        "approaches": approaches,
        "equipmentMatches": equipment_matches,
        "evidence": {
            "grand-st#platform-layout": ["layout", "mta-access"],
            "grand-st#track-fit": ["layout", "tracks", "equipment", "portals"],
            "grand-st#fare-approach": ["entrance-directions", "fare-layout", "mta-access",
                                       "equipment", "portals"],
        },
        "sources": {**review["sources"], **{
            key: {"path": paths[key].name,
                  "locator": {"tracks": "Active DOS_Track_Network clipped to envelope 53",
                              "equipment": "MRN 123, EL785 and EL786, including Alternative Route",
                              "portals": "GTFS stop L12"}[key]}
            for key in ("tracks", "equipment", "portals")
        }},
        "trackAssignmentStatus": "geometry_inference_corroborated_by_directional_elevators",
        "baseline": {"modelStatus": previous.get("status", "missing"),
                     "modelProposals": len(previous.get("proposals", [])),
                     "routableEntrances": 0, "boardingFaces": len(baseline["faces"])},
        "checks": dict(sorted((name, verified.count(name)) for name in set(verified))),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data" / "raw")
    parser.add_argument("--compiled", type=Path, default=ROOT / "outputs" / "stations")
    parser.add_argument("--out", type=Path, default=ROOT / "outputs" / "grand-st-graph.json")
    args = parser.parse_args()
    review = json.loads((HERE / "reference.json").read_text())
    result = run(args.data, args.compiled, review)
    write_text(args.out, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(f'{len(result["approaches"])} mapped approaches, {len(result["station"]["faces"])} '
          f'boarding faces, {sum(result["checks"].values())} routing checks passed.')
    print(args.out)


if __name__ == "__main__":
    main()
