"""Run one local beam search and persist replayable progress."""
import argparse
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
import traceback

from beam import Config, search, seeds
from checkpoints import RunLog, network, write_json, read_json
from run import load
from transfers import integrate

ROOT = Path(__file__).resolve().parents[1]
DATASETS = {
    "L": (ROOT / "outputs/solver/L/compiled", []),
    "city": (ROOT / "outputs/solver/city/compiled", [ROOT / "outputs/solver/city/2025-10-16"]),
}


def now():
    return datetime.now(timezone.utc).isoformat()


def validate_options(value):
    if not isinstance(value, dict):
        raise ValueError("Run configuration must be an object")
    allowed = {"scope", "ready", "start", "width", "maxSeconds", "inferred", "seedIncumbent"}
    if set(value) - allowed:
        raise ValueError("Unknown run configuration option")
    scope = value.get("scope", "city")
    if scope not in DATASETS:
        raise ValueError("Scope must be L or city")
    defaults = {"scope": scope, "ready": 6 * 3600 if scope == "L" else 3 * 3600,
                "start": "", "width": 48, "maxSeconds": 60, "inferred": True, "seedIncumbent": True}
    options = {**defaults, **value}
    for key, lower, upper in (("ready", 0, 86399), ("width", 1, 256), ("maxSeconds", 1, 900)):
        if type(options[key]) is not int or not lower <= options[key] <= upper:
            raise ValueError(f"{key} must be an integer between {lower} and {upper}")
    if not isinstance(options["start"], str) or len(options["start"]) > 32 or type(options["inferred"]) is not bool or type(options["seedIncumbent"]) is not bool:
        raise ValueError("Invalid start or inference setting")
    return options


def prepare(directory, options):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    write_json(directory / "manifest.json", {"version": 1, "id": directory.name,
               "status": "queued", "createdAt": now(), "options": validate_options(options)})


def execute(directory):
    directory = Path(directory)
    log = RunLog(directory)
    options = validate_options(read_json(directory / "manifest.json")["options"])
    cancelled = lambda: (directory / "cancel").exists()
    try:
        log.status("loading", phase="Loading historical timetable")
        compiled, extra = DATASETS[options["scope"]]
        graph, metadata = load(compiled, extra, 0)
        write_json(directory / "network.json", network(graph))
        log.event("network")
        if cancelled():
            log.status("cancelled", finishedAt=now(), reason="cancelled")
            return
        log.status("loading", phase="Compiling inferred transfer estimates")
        transfer_info = integrate(graph) if options["inferred"] else {"counts": {}, "versions": {}}
        starts = [options["start"]] if options["start"] else seeds(graph)
        if not starts or any(s not in graph.directions or not graph.directions[s]["canBoard"] for s in starts):
            raise ValueError("Unknown or non-boardable starting platform")
        config = Config(width=options["width"], max_seconds=options["maxSeconds"], seed_incumbent=options["seedIncumbent"])
        write_json(directory / "inputs.json", {"metadata": metadata, "transfers": transfer_info,
                                              "search": asdict(config), "starts": starts})
        log.status("running", phase="Expanding candidate itineraries", dates=metadata["days"],
                   required=len(graph.required), transferCounts=transfer_info["counts"])
        result = search(graph, options["ready"], starts, config,
                        checkpoint=lambda metrics, partial, complete:
                        log.snapshot(graph, options["ready"], metrics, partial, complete),
                        cancelled=cancelled)
        reason = result["reason"]
        checkpoint = log.last
        selected = checkpoint["complete"] or checkpoint["partial"]
        write_json(directory / "result.json", {"reason": reason, "checkpoint": checkpoint["sequence"],
                                              "complete": checkpoint["complete"] is not None,
                                              "itinerary": selected})
        log.status("cancelled" if reason == "cancelled" else
                   ("completed" if checkpoint["complete"] else "partial"),
                   finishedAt=now(), reason=reason, latestCheckpoint=checkpoint["sequence"])
    except Exception as exc:
        log.status("failed", phase="Search failed", error=str(exc), finishedAt=now())
        traceback.print_exc()
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--scope", choices=DATASETS, default="city")
    parser.add_argument("--width", type=int, default=48)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--ready", type=int)
    parser.add_argument("--start", default="")
    parser.add_argument("--no-inferred", action="store_true")
    parser.add_argument("--pure-beam", action="store_true")
    args = parser.parse_args()
    if not (args.directory / "manifest.json").exists():
        opts = {"scope": args.scope, "width": args.width, "maxSeconds": args.seconds,
                "start": args.start, "inferred": not args.no_inferred, "seedIncumbent": not args.pure_beam}
        if args.ready is not None:
            opts["ready"] = args.ready
        prepare(args.directory, opts)
    elif read_json(args.directory / "manifest.json")["status"] != "queued":
        parser.error("Run already started; choose a new directory")
    execute(args.directory)
