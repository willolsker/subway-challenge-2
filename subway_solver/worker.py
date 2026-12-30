"""Run one local beam search and persist replayable progress."""
import argparse
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
import traceback
import os

from beam import Config, search, seeds
from adaptive import optimize
from lns import optimize_lns
from checkpoints import RunLog, network, write_json, read_json
from run import load
from transfers import integrate
from resume import acquire, fingerprint
from schedules import load_multidate

ROOT = Path(__file__).resolve().parents[1]
DATASETS = {
    "L": (ROOT / "outputs/solver/L/compiled", []),
    "city": (ROOT / "outputs/solver/city/compiled", [ROOT / "outputs/solver/city/2025-10-16"]),
}


FEED = ROOT / "data/raw/gtfs/gtfs_subway-2025.zip"

ADAPTIVE_CITY = (ROOT / "outputs/solver/adaptive/city/compiled",
                 [ROOT / "outputs/solver/adaptive/city" / day for day in ("2025-10-16", "2025-10-17")])

def dataset(options):
    if options.get("exploreDates") and options["adaptive"]:
        return (ADAPTIVE_CITY[0] if options["scope"] == "city" else DATASETS["L"][0]), []
    return ADAPTIVE_CITY if options["scope"] == "city" and options["adaptive"] else DATASETS[options["scope"]]


def now():
    return datetime.now(timezone.utc).isoformat()


def validate_options(value):
    if not isinstance(value, dict):
        raise ValueError("Run configuration must be an object")
    allowed = {
        "scope", "ready", "start", "width", "maxSeconds", "inferred",
        "seedIncumbent", "adaptive", "exploreTimes", "exploreDates",
        "algorithm", "useGtfsFloors", "maxStreetWalkM", "walkSpeedMps",
        "optimizeMargin", "useSa",
    }
    if set(value) - allowed:
        raise ValueError("Unknown run configuration option")
    scope = value.get("scope", "city")
    if scope not in DATASETS:
        raise ValueError("Scope must be L or city")
    if "algorithm" in value:
        algorithm = value["algorithm"]
        if algorithm not in ("lns", "adaptive", "fixed"):
            raise ValueError("algorithm must be lns, adaptive, or fixed")
        adaptive = algorithm in ("lns", "adaptive")
    else:
        adaptive = value.get("adaptive", True)
        algorithm = "adaptive" if adaptive else "fixed"
    defaults = {
        "scope": scope,
        "ready": 6 * 3600 if scope == "L" else 3 * 3600,
        "start": "",
        "width": 48,
        "maxSeconds": None if adaptive else 60,
        "inferred": True,
        "seedIncumbent": True,
        "adaptive": adaptive,
        "algorithm": algorithm,
        "exploreTimes": adaptive,
        "exploreDates": False,
        "useGtfsFloors": True,
        "maxStreetWalkM": 0,
        "walkSpeedMps": 1.4,
        "optimizeMargin": algorithm != "lns",
        "useSa": True,
    }
    options = {**defaults, **value}
    options["algorithm"] = algorithm
    options["adaptive"] = adaptive
    for key, lower, upper in (("ready", 0, 86399), ("width", 1, 256), ("maxSeconds", 1, 900), ("maxStreetWalkM", 0, 2500)):
        if key == "maxSeconds" and options[key] is None and options["adaptive"]:
            continue
        if type(options[key]) is not int or not lower <= options[key] <= upper:
            raise ValueError(f"{key} must be an integer between {lower} and {upper}")
    if not isinstance(options["walkSpeedMps"], (int, float)) or isinstance(options["walkSpeedMps"], bool) or not 0.5 <= float(options["walkSpeedMps"]) <= 5.0:
        raise ValueError("walkSpeedMps must be a number between 0.5 and 5.0")
    options["walkSpeedMps"] = round(float(options["walkSpeedMps"]), 2)
    if any(type(options[k]) is not bool for k in ("adaptive", "exploreTimes", "exploreDates", "useGtfsFloors", "optimizeMargin", "useSa")):
        raise ValueError("Invalid boolean search setting")
    if options["exploreDates"] and not options["adaptive"]:
        raise ValueError("Date exploration requires adaptive or LNS mode")
    if not isinstance(options["start"], str) or len(options["start"]) > 32 or type(options["inferred"]) is not bool or type(options["seedIncumbent"]) is not bool:
        raise ValueError("Invalid start or inference setting")
    return options


def prepare(directory, options):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    write_json(directory / "manifest.json", {"version": 1, "id": directory.name,
               "status": "queued", "createdAt": now(), "attempt": 1, "options": validate_options(options)})


def prepare_resume(directory, overrides):
    """Called with exclusive worker ownership, before launching a new session."""
    directory = Path(directory)
    manifest = read_json(directory / "manifest.json")
    if not manifest["options"].get("adaptive"):
        raise ValueError("Only adaptive runs support resuming")
    if set(overrides) - {"maxSeconds"}:
        raise ValueError("Only the additional runtime budget may change on resume")
    options = validate_options({**manifest["options"], **overrides})
    log = RunLog(directory, recover=True)
    (directory / "cancel").unlink(missing_ok=True)
    log.status("queued", attempt=manifest.get("attempt", 1) + 1, resumedAt=now(),
               sessionMaxSeconds=options["maxSeconds"], finishedAt=None, error=None, reason=None,
               phase="Resuming saved search")


def execute(directory):
    directory = Path(directory)
    manifest = read_json(directory / "manifest.json")
    resuming = manifest.get("attempt", 1) > 1
    log = RunLog(directory, recover=resuming)
    saved_options = manifest["options"]
    # Older queued manifests were created before adaptive mode existed.
    options = validate_options({"adaptive": False, **saved_options})
    budget = manifest.get("sessionMaxSeconds", options["maxSeconds"])
    cancelled = lambda: (directory / "cancel").exists()
    try:
        log.status("loading", phase="Loading historical timetable")
        compiled, extra = dataset(options)
        model_kwargs = {
            "use_gtfs_floors": options["useGtfsFloors"],
            "max_street_walk_m": options["maxStreetWalkM"],
            "walk_speed_mps": options["walkSpeedMps"],
        }
        graph, metadata = (load_multidate(compiled, FEED, options["scope"], **model_kwargs) if options["exploreDates"]
                           else load(compiled, extra, 0, **model_kwargs))
        if cancelled():
            log.status("cancelled", finishedAt=now(), reason="cancelled")
            return
        log.status("loading", phase="Compiling inferred transfer estimates")
        transfer_info = integrate(graph) if options["inferred"] else {"counts": {}, "versions": {}}
        starts = [options["start"]] if options["start"] else seeds(graph)
        if not starts or any(s not in graph.directions or not graph.directions[s]["canBoard"] for s in starts):
            raise ValueError("Unknown or non-boardable starting platform")
        config = Config(
            width=options["width"],
            max_seconds=options["maxSeconds"] or 60,
            seed_incumbent=options["seedIncumbent"],
            target_margin=45 if options["optimizeMargin"] else 0,
            margin_weight=2 if options["optimizeMargin"] else 0,
        )
        input_path = directory / "inputs.json"
        inputs = {"metadata": metadata, "transfers": transfer_info,
                  "search": asdict(config), "starts": starts, "adaptive": options["adaptive"],
                  "algorithm": options["algorithm"],
                  "model": model_kwargs,
                  "optimizeMargin": options["optimizeMargin"],
                  "useSa": options["useSa"],
                  "exploreTimes": options["exploreTimes"], "exploreDates": options["exploreDates"], "seed": 42,
                  "roundSeconds": 15 if options["algorithm"] == "adaptive" else None,
                  "fingerprints": fingerprint(compiled, extra)}
        if resuming and input_path.exists():
            previous = read_json(input_path)
            for key in ("metadata", "transfers", "starts", "adaptive", "algorithm", "model", "exploreTimes", "exploreDates", "seed", "search", "fingerprints"):
                if key in previous and previous[key] != inputs[key]:
                    raise ValueError(f"Cannot resume: saved {key} differs from current inputs. Start a new run.")
        write_json(input_path, inputs)
        write_json(directory / "network.json", network(graph))
        log.event("network")
        restored = log.resume_state() if resuming else None
        log.status("running", phase="Expanding candidate itineraries", dates=metadata["days"],
                   required=len(graph.required), transferCounts=transfer_info["counts"],
                   streetLinks=graph.street_links,
                   scenarios=metadata.get("scenarios"), timelineBase=metadata.get("timelineBase"))
        if options["algorithm"] == "lns":
            result = optimize_lns(graph, options["ready"], starts, config,
                                  max_seconds=budget, explore_times=options["exploreTimes"],
                                  explore_starts=not bool(options["start"]),
                                  use_sa=options["useSa"],
                                  checkpoint=lambda metrics, partial, complete, current:
                                  log.snapshot(graph, options["ready"], metrics, partial, complete, current),
                                  progress=lambda metrics: log.event("progress", **metrics),
                                  restored=restored, scenarios=metadata.get("scenarios"),
                                  persist=lambda state: write_json(directory / "resume.json", state),
                                  cancelled=cancelled)
        elif options["adaptive"]:
            result = optimize(graph, options["ready"], starts, config,
                              max_seconds=budget, explore_times=options["exploreTimes"],
                              explore_starts=not bool(options["start"]),
                              checkpoint=lambda metrics, partial, complete, current:
                              log.snapshot(graph, options["ready"], metrics, partial, complete, current),
                              progress=lambda metrics: log.event("progress", **metrics),
                              restored=restored, scenarios=metadata.get("scenarios"), persist=lambda state: write_json(directory / "resume.json", state),
                              cancelled=cancelled)
        else:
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
    parser.add_argument("--seconds", type=int, help="Optional runtime limit; adaptive runs default to endless")
    parser.add_argument("--resume", action="store_true", help="Continue an existing adaptive run")
    parser.add_argument("--endless", action="store_true", help="Resume with no runtime limit")
    parser.add_argument("--lock-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--fixed", action="store_true", help="Use a single bounded beam search")
    parser.add_argument("--algorithm", choices=("lns", "adaptive", "fixed"), help="Search algorithm")
    parser.add_argument("--no-gtfs-floors", action="store_true", help="Use physical walk times instead of GTFS min_transfer_time floors")
    parser.add_argument("--street-walk", type=int, default=0, help="Max straight-line street walk distance in meters (0 to disable)")
    parser.add_argument("--walk-speed", type=float, default=1.4, help="Street transfer pace in m/s")
    parser.add_argument("--optimize-margin", action="store_true", help="Penalize transfers tighter than 45s")
    parser.add_argument("--no-sa", action="store_true", help="Disable Simulated Annealing acceptance in LNS")
    parser.add_argument("--explore-dates", action="store_true", help="Explore distinct GTFS calendar horizons")
    parser.add_argument("--fixed-time", action="store_true", help="Do not explore other starting times")
    parser.add_argument("--ready", type=int)
    parser.add_argument("--start", default="")
    parser.add_argument("--no-inferred", action="store_true")
    parser.add_argument("--pure-beam", action="store_true")
    args = parser.parse_args()
    if args.resume and not (args.directory / "manifest.json").exists():
        parser.error("No existing run to resume")
    if args.endless and (not args.resume or args.seconds is not None):
        parser.error("--endless requires --resume and cannot be combined with --seconds")
    if not (args.directory / "manifest.json").exists():
        algo = args.algorithm or ("fixed" if args.fixed else "lns")
        opts = {"scope": args.scope, "width": args.width,
                "maxSeconds": args.seconds if args.seconds is not None else (60 if algo == "fixed" else None),
                "algorithm": algo, "adaptive": algo != "fixed",
                "exploreDates": args.explore_dates,
                "exploreTimes": not (algo == "fixed" or args.fixed_time),
                "start": args.start, "inferred": not args.no_inferred,
                "seedIncumbent": not args.pure_beam,
                "useGtfsFloors": not args.no_gtfs_floors,
                "maxStreetWalkM": args.street_walk,
                "walkSpeedMps": args.walk_speed,
                "optimizeMargin": args.optimize_margin,
                "useSa": not args.no_sa}
        if args.ready is not None:
            opts["ready"] = args.ready
        prepare(args.directory, opts)
    fd = args.lock_fd if args.lock_fd is not None else acquire(args.directory)
    try:
        if args.resume:
            overrides = {"maxSeconds": None} if args.endless else ({"maxSeconds": args.seconds} if args.seconds is not None else {})
            prepare_resume(args.directory, overrides)
        elif read_json(args.directory / "manifest.json")["status"] != "queued":
            parser.error("Run already started; use --resume or choose a new directory")
        execute(args.directory)
    finally:
        os.close(fd)
