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
            "edges": sorted(edges), "required": len(graph.required),
            "streetLinks": getattr(graph, "street_links", 0),
            "useGtfsFloors": getattr(graph, "use_gtfs_floors", True),
            "maxStreetWalkM": getattr(graph, "max_street_walk_m", 0),
            "walkSpeedMps": getattr(graph, "walk_speed_mps", 1.4)}


class RunLog:
    def __init__(self, directory, *, recover=False):
        self.directory = Path(directory)
        self.sequence = 0
        self.last = None
        self.best_key = None
        self.metrics = {}
        self.rounds = {}
        if recover:
            self.recover()

    @staticmethod
    def summary(checkpoint):
        return {**{k: v for k, v in checkpoint.items() if k not in ("partial", "complete", "current")},
                "partialVisited": checkpoint["partial"]["visited"] if checkpoint["partial"] else 0,
                "completeElapsedS": checkpoint["complete"]["elapsedS"] if checkpoint["complete"] else None}

    def recover(self):
        """Repair only an incomplete trailing event; retain committed history."""
        events_path = self.directory / "events.jsonl"
        if events_path.exists():
            with events_path.open("r+b") as stream:
                while True:
                    position = stream.tell()
                    line = stream.readline()
                    if not line:
                        break
                    if not line.endswith(b"\n"):
                        stream.truncate(position)
                        break
                    event = json.loads(line)
                    if event["type"] == "checkpoint":
                        self.sequence = max(self.sequence, event["sequence"])
                    if event["type"] in ("checkpoint", "progress"):
                        self.metrics = {k: v for k, v in event.items() if k not in ("type", "sequence")}
                        if event.get("round"):
                            self.rounds[event["round"]] = event.get("strategy")
        # A crash can occur between atomically writing a checkpoint and
        # appending its summary. Recover any such committed snapshots.
        for path in sorted((self.directory / "checkpoints").glob("*.json"), key=lambda p: int(p.stem)):
            sequence = int(path.stem)
            if sequence > self.sequence:
                checkpoint = read_json(path)
                brief = self.summary(checkpoint)
                self.event("checkpoint", **brief)
                self.metrics = {k: v for k, v in brief.items() if k != "sequence"}
                self.sequence = sequence
        if self.sequence and (self.directory / "checkpoints" / ("%06d.json" % self.sequence)).is_file():
            self.last = read_json(self.directory / "checkpoints" / ("%06d.json" % self.sequence))
            if self.last["complete"]:
                record = self.last["complete"]
                self.best_key = (record["elapsedS"], record["arrive"], float("inf"))
                write_json(self.directory / "best.json", record)

    def resume_state(self):
        path = self.directory / "resume.json"
        persisted = path.is_file()
        state = read_json(path) if persisted else {
            "version": 1, "archive": [],
            "exploration": sum(v in ("diversify", "deepen") for v in self.rounds.values()),
            "exploitation": sum(v in ("exploit", "retime") for v in self.rounds.values())}
        saved_metrics = state.get("metrics", {})
        def watermark(metrics):
            return tuple(metrics.get(key, 0) for key in ("runtimeS", "expanded", "generated", "round"))
        newer_checkpoint = bool(self.last and watermark(self.last) > watermark(saved_metrics))
        if self.last:
            for key in ("partial", "complete"):
                record = self.last.get(key)
                prev = state.get(key)
                if record and (not prev or (-record["visited"], record["elapsedS"]) < (-prev["visited"], prev["elapsedS"])):
                    state[key] = record
            if newer_checkpoint or not persisted:
                state["current"] = self.last.get("current")
        if watermark(self.metrics) > watermark(saved_metrics):
            state["metrics"] = {**saved_metrics, **self.metrics}
        if state.get("current") and (not persisted or newer_checkpoint or state.get("roundInProgress")):
            state["archive"] = [state["current"], *state.get("archive", [])][:32]
        return state

    def event(self, kind, **fields):
        with (self.directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": kind, **fields}, separators=(",", ":"), allow_nan=False) + "\n")

    def status(self, status, **fields):
        path = self.directory / "manifest.json"
        manifest = read_json(path)
        manifest.update(status=status, **fields)
        write_json(path, manifest)
        self.event("status", status=status, **fields)

    def snapshot(self, graph, ready, metrics, partial, complete, current=None):
        def itinerary(state):
            if state is None:
                return None
            legs, start = state.itinerary()
            report = replay(graph, legs, state.ready, (start,))
            if report["visited"] != bin(state.visited).count("1"):
                raise ValueError("Search coverage disagrees with independent replay")
            for leg in report["legs"]:
                leg["callTimes"] = graph.trips[leg["trip"]].times[leg["board"]:leg["alight"] + 1]
            scenario = next((s for s in graph.service.get("scenarios", [])
                             if s["offset"] <= state.ready < s["offset"] + 86400), None)
            if scenario:
                report.update(scenario=scenario["id"], serviceDate=scenario["date"], dateOffset=scenario["offset"])
            return {"start": start, "strategy": state.strategy, **report}

        self.sequence += 1
        checkpoint = {"sequence": self.sequence, **metrics,
                      "partial": itinerary(partial), "complete": itinerary(complete),
                      "current": itinerary(current)}
        write_json(self.directory / "checkpoints" / ("%06d.json" % self.sequence), checkpoint)
        self.last = checkpoint
        if complete is not None:
            key = (complete.elapsed, complete.arrival, complete.risk)
            if self.best_key is None or key < self.best_key:
                write_json(self.directory / "best.json", checkpoint["complete"])
                self.best_key = key
        brief = {**metrics, "sequence": self.sequence,
                 "partialVisited": checkpoint["partial"]["visited"] if checkpoint["partial"] else 0,
                 "completeElapsedS": checkpoint["complete"]["elapsedS"] if checkpoint["complete"] else None}
        self.event("checkpoint", **brief)
        return checkpoint
