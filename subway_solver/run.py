"""Run the offline subway challenge proof and export a self-contained inspector."""
import argparse
from dataclasses import replace
from datetime import date, datetime, time
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from experiment import rank, simulate
from graph import TemporalGraph, read_jsonl
from inspector import write_inspector
from solve import Leg, direct, replay, solve


def load(path, extra, crowd, *, use_gtfs_floors=True, max_street_walk_m=0, walk_speed_mps=1.4):
    def read(p, name):
        return json.loads((p / name).read_text())

    service = read(path, "service.json")
    manifest = read(path, "coverage.json")
    sources = read(path, "sources.json")
    days = [service["date"]]
    base = date.fromisoformat(service["date"])
    ny = ZoneInfo("America/New_York")
    midnight = datetime.combine(base, time(), ny).timestamp()
    for i, directory in enumerate(extra, 1):
        day = read(directory, "service.json")
        current = date.fromisoformat(day["date"])
        if (day["status"] != "dated_schedule" or (current - base).days != i or
                day["feedKind"] != service["feedKind"] or
                read(directory, "sources.json")["local"] != sources["local"] or
                any(day[key] != service[key] for key in ("directions", "required", "transfers", "frequencies"))):
            raise ValueError("Continuation days require consecutive compiles with the same scope, inputs and service inventory")
        days.append(day["date"])
        offset = int(datetime.combine(current, time(), ny).timestamp() - midnight)
        known = {p["id"] for p in service["patterns"]}
        service["patterns"].extend(p for p in day["patterns"] if p["id"] not in known)
        service["trips"].extend({**trip, "id": day["date"] + "/" + trip["id"],
                                 "times": [[x + offset if x is not None else None for x in pair]
                                           for pair in trip["times"]]} for trip in day["trips"])
    graph = TemporalGraph(service, read(path, "graph.json"),
                          read_jsonl(path / "stations.jsonl") + read_jsonl(path / "connectors.jsonl"),
                          read_jsonl(path / "transitions.jsonl"), crowd=crowd,
                          use_gtfs_floors=use_gtfs_floors, max_street_walk_m=max_street_walk_m,
                          walk_speed_mps=walk_speed_mps)
    return graph, {"days": days, "coverage": manifest, "inputs": sources["local"]}


def city(graph, ready, starts):
    candidates = []
    for start in starts:
        for extend in (True, False):
            legs = solve(graph, ready, (start,), extend=extend)
            report = replay(graph, legs, ready, (start,))
            candidates.append((report, legs, start, extend))
    return min(candidates, key=lambda c: (len(c[0]["missing"]), c[0]["elapsedS"] or float("inf"),
                                          c[0]["arrive"] or float("inf"), c[2]))


def check_report(graph, expected, start):
    legs = [Leg(row["trip"], row["board"], row["alight"]) for row in expected["legs"]]
    actual = replay(graph, legs, expected["ready"], (start,))
    # JSON normalization compares tuple-valued provenance with stored arrays.
    if actual["missing"] or json.loads(json.dumps(actual)) != expected:
        raise ValueError("Saved itinerary does not match a complete replay")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiled", type=Path)
    parser.add_argument("--next-day", type=Path, action="append", default=[])
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--out", type=Path)
    output.add_argument("--check", type=Path, help="Replay a saved result without running the search")
    parser.add_argument("--ready", type=int, help="Seconds after New York service midnight")
    parser.add_argument("--start", action="append", help="Directional GTFS starting platform")
    parser.add_argument("--trials", type=int, default=200)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--delay-sd", type=float, default=45)
    parser.add_argument("--crowd", type=float, default=0)
    args = parser.parse_args()
    if args.trials < 1 or args.delay_sd < 0 or args.crowd < 0 or (args.ready is not None and args.ready < 0):
        parser.error("Trials must be positive and scenario parameters nonnegative")
    if args.check:
        saved = json.loads(args.check.read_text())
        graph, metadata = load(args.compiled, args.next_day, saved["metadata"]["crowdPenalty"])
        if any(metadata[key] != saved["metadata"][key] for key in ("days", "inputs")):
            raise ValueError("Saved itinerary uses different input fingerprints or service dates")
        check_report(graph, saved["baseline"], saved["baselineStart"])
        if saved["iteration"]:
            iteration = saved["iteration"]
            u, v = iteration["target"]
            graph.moves[u][v] = graph.reconstruct(u, v)
            check_report(graph, iteration["itinerary"], iteration["start"])
        print("Saved itineraries passed independent replay with complete coverage.")
        return 0
    graph, metadata = load(args.compiled, args.next_day, args.crowd)
    route = metadata["coverage"]["scope"]["route"]
    ready = args.ready if args.ready is not None else (6 * 3600 if route else 3 * 3600)
    if args.start and set(args.start) - graph.directions.keys():
        parser.error("Unknown directional starting platform")
    if route and not args.start:
        legs = direct(graph, ready)
        if legs:
            start = graph.trips[legs[0].trip].calls[legs[0].board][0]
            report = replay(graph, legs, ready, (start,))
    else:
        legs = []
    if not legs:
        # Prioritize starting at the heads of long scheduled patterns. Add
        # representative outer branches for the NYC baseline.
        longest = sorted(graph.trips.values(), key=lambda t: (-len(t.calls), t.id))
        seeds = dict.fromkeys(trip.calls[0][0] for trip in longest if trip.calls[0][1] == 0)
        outer = ("101S", "A65N", "H11N", "701S", "L29N", "D43N", "204S", "G05S", "R45N")
        starts = args.start or list(dict.fromkeys(key for key in (*outer, *list(seeds)[:18])
                                                     if key in graph.directions))
        report, legs, start, _ = city(graph, ready, starts)
    else:
        starts = [start]

    random_args = dict(trials=args.trials, seed=args.seed, delay_sd=args.delay_sd)
    stress = simulate(graph, legs, report, **random_args)
    ranking = rank(graph, report, stress)
    result = {"metadata": {**metadata, "crowdPenalty": args.crowd, "startsTried": starts},
              "baseline": report, "baselineStart": start, "stochastic": stress,
              "priority": ranking, "iteration": None}
    target = next((item for item in ranking if item["streetCandidate"]), None)
    if target:
        u, v = target["from"], target["to"]
        prior = graph.moves[u][v]
        proposal = graph.reconstruct(u, v)
        endpoints = {}
        for bound in ("low", "high"):
            seconds = getattr(prior, bound)
            graph.moves[u][v] = replace(prior, low=seconds, high=seconds)
            scenario, scenario_legs, _, _ = city(graph, ready, [start])
            endpoints[bound] = {"walkS": graph.moves[u][v].duration(graph.crowd),
                                "visited": scenario["visited"], "elapsedS": scenario["elapsedS"],
                                "sameRideSequence": legs == scenario_legs}
        graph.moves[u][v] = proposal
        after, after_legs, after_start, _ = city(graph, ready, [start])
        result["iteration"] = {"target": [u, v], "before": vars(prior), "after": vars(proposal),
                               "start": after_start, "itinerary": after,
                               "stochastic": simulate(graph, after_legs, after, **random_args),
                               "boundSensitivity": endpoints,
                               "selection": "highest-ranked used pair with eligible mapped portals"}
    coordinates = {key: graph.stops.get(item["parent"], {}).get("lonLat")
                   for key, item in graph.directions.items()}
    names = {key: graph.stops.get(item["parent"], {}).get("name", key)
             for key, item in graph.directions.items()}
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "result.json").open("w") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
    write_inspector(args.out / "inspector.html", result, coordinates, names)
    print(f"{report['visited']}/{report['required']} targets, {len(legs)} rides, "
          f"{report['elapsedS']} s elapsed; {args.out / 'result.json'}")
    return bool(report["missing"])


if __name__ == "__main__":
    raise SystemExit(main())
