"""Portable, replay-validated adaptive search state and local run ownership."""
import fcntl
import hashlib
import os
from pathlib import Path

from beam import State
from solve import Leg, replay


def acquire(directory):
    """An inherited flock keeps the run owned even if the API server exits."""
    fd = os.open(Path(directory) / "worker.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise RuntimeError("This run already has a live worker")
    return fd


def owned(directory):
    try:
        fd = acquire(directory)
    except RuntimeError:
        return True
    os.close(fd)
    return False


def fingerprint(compiled, extra):
    """Hash the exact graph/timetable files actually read by load()."""
    hashes = {}
    for i, directory in enumerate([compiled, *extra]):
        names = ("service.json", "sources.json", "coverage.json", "graph.json",
                 "stations.jsonl", "connectors.jsonl", "transitions.jsonl") if i == 0 else ("service.json", "sources.json")
        for name in names:
            digest = hashlib.sha256()
            with (directory / name).open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            hashes[f"{i}/{name}"] = digest.hexdigest()
    return hashes


def encode(state):
    if state is None:
        return None
    legs, start = state.itinerary()
    return {"start": start, "ready": state.ready, "strategy": state.strategy,
            "legs": [vars(leg) for leg in legs], "visited": bin(state.visited).count("1"),
            "elapsedS": state.elapsed}


def decode(graph, index, config, record):
    """Rebuild parent chains from exact trip intervals, never trust saved masks."""
    if record is None:
        return None
    ready, start = record["ready"], record["start"]
    legs = [Leg(row["trip"], row["board"], row["alight"]) for row in record["legs"]]
    report = replay(graph, legs, ready, (start,))
    if not legs or report["depart"] > ready + config.launch_window:
        raise ValueError("Invalid saved launch window")
    if report["visited"] != record["visited"] or report["elapsedS"] != record["elapsedS"]:
        raise ValueError("Saved itinerary no longer agrees with independent replay")
    strategy = record.get("strategy", "beam")
    state = State(start, ready, None, 0, strategy=strategy)
    for leg, row in zip(legs, report["legs"]):
        mask = sum(index.bits[target] for target in row["new"])
        transfer = row["transfer"]
        risk = 0 if not transfer else max(0, config.target_margin - transfer["marginS"]) * config.margin_weight
        state = State(row["to"], row["arrive"], report["depart"], state.visited | mask,
                      state.risk + risk, state, leg, strategy)
    return state


def tuples(value):
    return tuple(tuples(item) for item in value) if isinstance(value, list) else value
