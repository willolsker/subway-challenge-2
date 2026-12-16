"""Exploratory temporal overlay for the station coverage compiler."""
import json
from collections import defaultdict
from dataclasses import dataclass
from itertools import product
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "station_harness"))
from routing import StationRouter, cost_at


def read_jsonl(path):
    with path.open() as stream:
        return [json.loads(line) for line in stream]


def meters(a, b):
    x, y = map(radians, a)
    u, v = map(radians, b)
    return 12742000 * asin(min(1, sqrt(sin((v - y) / 2) ** 2 +
                                       cos(y) * cos(v) * sin((u - x) / 2) ** 2)))


@dataclass(frozen=True)
class Movement:
    low: float
    high: float
    source: str
    path: tuple = ()
    gates: tuple = ()
    evidence: tuple = ()
    floor: int = 0
    portals: tuple = ()

    def duration(self, crowd=0, fraction=.5):
        return max(self.floor, (self.low + fraction * (self.high - self.low)) * (1 + crowd))


@dataclass(frozen=True)
class Trip:
    id: str
    route: str
    calls: tuple
    times: tuple


class TemporalGraph:
    def __init__(self, service, graph=None, records=(), edges=(), crowd=0):
        if service["status"] != "dated_schedule":
            raise ValueError("A compiled dated GTFS schedule is required")
        if service.get("frequencies"):
            raise ValueError("Frequency-based service is outside this proof of concept")
        if crowd < 0:
            raise ValueError("Crowding penalty must be nonnegative")
        graph = graph or {}
        self.crowd = crowd
        self.service = service
        self.required = {row["id"] for row in service["required"]}
        self.directions = {row["id"]: row for row in service["directions"]}
        self.targets = {direction: item["id"] for item in service["required"]
                        for direction in item["directionIds"]}
        self.stops = {stop["id"]: stop for row in records for stop in row.get("stops", [])}
        self.nodes = {node[0]: node for row in records for node in row["nodes"]}
        self.edges = {edge["id"]: edge for edge in edges}
        self.faces = graph.get("serviceBindings", {})
        reviews = {x["id"]: x["fare"] for x in graph.get("reversalReviews", [])}
        patterns = {row["id"]: row for row in service["patterns"]}
        self.trips = {}
        for row in service["trips"]:
            pattern = patterns[row["pattern"]]
            times = tuple(tuple(pair) for pair in row["times"])
            flat = [value for pair in times for value in pair]
            if (len(times) != len(pattern["calls"]) or None in flat or
                    any(a > b for a, b in zip(flat, flat[1:]))):
                raise ValueError(f"Unsupported missing or nonmonotonic times in {row['id']}")
            self.trips[row["id"]] = Trip(row["id"], pattern["routeId"],
                                         tuple(tuple(c) for c in pattern["calls"]), times)
        self.connections = sorted(
            (trip.times[i][1], trip.id, i, trip.times[i+1][0], call[0], trip.calls[i+1][0])
            for trip in self.trips.values() for i, call in enumerate(trip.calls[:-1]))
        self.departures = [c[0] for c in self.connections]
        self.moves = defaultdict(dict)
        router = StationRouter(self.nodes, edges)
        by_complex = defaultdict(list)
        by_stop = defaultdict(list)
        for key, row in self.directions.items():
            by_stop[key].append(key)
            if row["parent"] != key:
                by_stop[row["parent"]].append(key)
            by_complex[row["complexId"] or key].append(key)
        rules = defaultdict(dict)
        for row in service["transfers"]:
            if (any(row.get(f"{end}_{selector}_id") for end, selector in
                    product(("from", "to"), ("route", "trip"))) or
                    row["transfer_type"] not in ("0", "1", "2", "3")):
                raise ValueError(f"Unsupported GTFS transfer selector or type: {row}")
            if row["transfer_type"] == "1":
                raise ValueError("Timed/guaranteed transfers are outside this proof of concept")
            a, b = row["from_stop_id"], row["to_stop_id"]
            for u, v in product(by_stop[a], by_stop[b]):
                rank = int(a == u) + int(b == v)
                rule = (row["transfer_type"] == "3", int(row.get("min_transfer_time") or 0))
                if rank in rules[u, v] and rules[u, v][rank] != rule:
                    raise ValueError(f"Conflicting transfer rules for {u}, {v}")
                rules[u, v][rank] = rule
        by_face = defaultdict(list)
        for key, face in self.faces.items():
            if face:
                by_face[face].append(key)
        pairs = set(rules)
        for values in by_complex.values():
            pairs.update(product(values, repeat=2))
        for start, directions in by_face.items():
            for end in router.reachable(start):
                pairs.update(product(directions, by_face.get(end, ())))
        for u, v in sorted(pairs):
            if not self.directions[u]["canAlight"] or not self.directions[v]["canBoard"]:
                continue
            ranked = rules.get((u, v), {})
            prohibited, floor = ranked[max(ranked)] if ranked else (False, 0)
            if prohibited:
                continue
            a, b = self.faces.get(u), self.faces.get(v)
            if a and b:
                path = router.route(a, b, time=True, bound="max",
                                    unknown_time={"kind": "bounded", "min": 5, "max": 90,
                                                  "label": "solver path selection fallback"})
                if path["status"] == "ok":
                    self.moves[u][v] = self.physical(path, floor)
                    continue
            parent_a, parent_b = (self.directions[key]["parent"] for key in (u, v))
            same_fare_unknown = parent_a != parent_b or reviews.get(parent_a) != "separate"
            provenance = ("GTFS transfers.txt and provisional platform access" if ranked else
                          "local complex membership and provisional platform access")
            if parent_a == parent_b:
                bounds = (20, 140) if same_fare_unknown else (110, 350)
            else:
                first = self.stops.get(parent_a, {}).get("lonLat")
                second = self.stops.get(parent_b, {}).get("lonLat")
                distance = meters(first, second) if first and second else 0
                bounds = (55 + distance / 1.6, 250 + 1.35 * distance / .85)
            gate_events = () if same_fare_unknown else ("assumed exit", "assumed entry")
            self.moves[u][v] = Movement(*bounds, "provisional_unknown_fare" if same_fare_unknown
                                         else "provisional_street", gates=gate_events,
                                         evidence=(provenance,), floor=max(1, floor))

    def physical(self, path, floor):
        low, high = 0, 0
        evidence = set()
        for key in path["transitions"]:
            edge = self.edges[key]
            evidence.update(edge["evidence"])
            time, distance = edge["timeS"], edge["distanceM"]
            if time:
                lo, hi = cost_at(time, "min"), cost_at(time, "max")
            elif distance:
                lo, hi = cost_at(distance, "min") / 1.6, cost_at(distance, "max") / .85
            elif edge["mode"] in ("stairs", "ramp", "elevator"):
                lo, hi = {"stairs": (12, 65), "ramp": (10, 55),
                          "elevator": (25, 100)}[edge["mode"]]
            elif edge["mode"] == "public_walk":
                a, b = (self.nodes[key][4] for key in (edge["from"], edge["to"]))
                d = meters(a, b) if a and b else 30
                lo, hi = d / 1.6 + 10, 1.5 * d / .85 + 50
            else:
                lo, hi = {"gate": (4, 18), "platform_access": (4, 28)}.get(edge["mode"], (8, 75))
            low += lo
            high += hi
        return Movement(max(10, low), max(35, high), "reviewed_topology_scenario_time",
                        tuple(path["transitions"]), tuple(event["event"] for event in path["gateEvents"]),
                        tuple(sorted(evidence)), max(1, floor))

    def reconstruct(self, u, v):
        """Estimate a street alternative from mapped exit/entry coordinates."""
        original = self.moves[u][v]
        if not original.source.startswith("provisional") or u == v:
            return None
        first, second = (self.stops.get(self.directions[key]["parent"], {}) for key in (u, v))
        # Same-parent directional portal assignment would require another source.
        if not first or not second or first["id"] == second["id"]:
            return None
        candidates = [(meters(self.nodes[a][4], self.nodes[b][4]), a, b)
                      for a, _, _, exit_ok in first.get("portals", ()) if exit_ok
                      for b, _, entry_ok, _ in second.get("portals", ()) if entry_ok and a != b
                      if a in self.nodes and b in self.nodes and self.nodes[a][4] and self.nodes[b][4]]
        if not candidates:
            return None
        distance, a, b = min(candidates)
        if distance > 400:
            return None
        return Movement(80 + distance / 1.6, 175 + 1.45 * distance / .85,
                        "reconstructed_provisional_street", gates=("assumed exit", "assumed entry"),
                        evidence=(self.nodes[a][5], self.nodes[b][5]), floor=original.floor,
                        portals=(a, b))
