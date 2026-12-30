"""Atomic run snapshots and append-only progress events."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from solve import replay


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as stream:
        json.dump(value, stream, separators=(",", ":"), allow_nan=False)
        stream.write("\n")
    os.replace(stream.name, path)


def read_json(path):
    return json.loads(Path(path).read_text())


def network(graph):
    stations = {}
    directions = {}
    for key, row in graph.directions.items():
        parent = row["parent"]
        stop = graph.stops.get(parent, {})
        directions[key] = {"parent": parent, "target": graph.targets.get(key),
                           "complexId": row.get("complexId"), "canBoard": row["canBoard"],
                           "name": stop.get("name", parent),
                           "routes": sorted({s[0] for s in row.get("services", [])})}
        stations[parent] = {"id": parent, "target": graph.targets.get(key),
                            "name": stop.get("name", parent), "lonLat": stop.get("lonLat"),
                            "complexId": row.get("complexId")}
    edges = set()
    patterns = {t.calls for t in graph.trips.values()}
    for calls in patterns:
        for a, b in zip(calls, calls[1:]):
            u, v = directions[a[0]]["parent"], directions[b[0]]["parent"]
            if u != v:
                edges.add(tuple(sorted((u, v))))
    return {"stations": list(stations.values()), "directions": directions,
            "edges": sorted(edges), "required": len(graph.required)}


class RunLog:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.sequence = 0
        self.last = None

    def event(self, kind, **fields):
        with (self.directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": kind, **fields}, separators=(",", ":"), allow_nan=False) + "\n")

    def status(self, status, **fields):
        path = self.directory / "manifest.json"
        manifest = read_json(path)
        manifest.update(status=status, **fields)
        write_json(path, manifest)
        self.event("status", status=status, **fields)

    def snapshot(self, graph, ready, metrics, partial, complete):
        def itinerary(state):
            if state is None:
                return None
            legs, start = state.itinerary()
            report = replay(graph, legs, ready, (start,))
            if report["visited"] != bin(state.visited).count("1"):
                raise ValueError("Search coverage disagrees with independent replay")
            for leg in report["legs"]:
                leg["callTimes"] = graph.trips[leg["trip"]].times[leg["board"]:leg["alight"] + 1]
            return {"start": start, "strategy": state.strategy, **report}

        self.sequence += 1
        checkpoint = {"sequence": self.sequence, **metrics,
                      "partial": itinerary(partial), "complete": itinerary(complete)}
        write_json(self.directory / "checkpoints" / ("%06d.json" % self.sequence), checkpoint)
        self.last = checkpoint
        brief = {**metrics, "sequence": self.sequence,
                 "partialVisited": checkpoint["partial"]["visited"] if checkpoint["partial"] else 0,
                 "completeElapsedS": checkpoint["complete"]["elapsedS"] if checkpoint["complete"] else None}
        self.event("checkpoint", **brief)
        return checkpoint
