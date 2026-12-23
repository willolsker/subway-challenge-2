"""Resolve one blind station graph per complex. Live Kimi sessions require --run."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from hashlib import sha256
from pathlib import Path
import subprocess
import sys

from artifacts import compact, digest, jsonl, write_text
from inventory import refresh_resolution_inventory
from model_client import AGENT, MODEL, PROMPT, model_response, positive

HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE.parent / "station_benchmark"))
from export import build_bundles, bundle_files, load_bundles
from model import Proposal


def configure(args):
    path = args.cache_dir / "config.json"
    saved = json.loads(path.read_text()) if path.exists() else {}
    # Packet-era defaults must not pin an upgraded worker to K2.7.
    if saved.get("v") != 2:
        saved = {}
    args.model = args.model or saved.get("model", MODEL)
    if args.thinking is None:
        args.thinking = saved.get("thinking", True) if args.model == saved.get("model") else True
    args.max_steps = args.max_steps or saved.get("maxSteps", 32)
    if (not isinstance(args.model, str) or not args.model.strip() or type(args.thinking) is not bool
            or type(args.max_steps) is not int or args.max_steps < 1):
        raise ValueError(f"Invalid model, thinking or maxSteps in {path}")
    config = {"v": 2, "model": args.model, "thinking": args.thinking, "maxSteps": args.max_steps}
    if config != saved:
        write_text(path, compact(config) + "\n")
    return digest(compact(["station-graph-v1", config, PROMPT, AGENT.read_text(),
                           (HERE / "resolution-system.md").read_text()]))


def validated(bundle, prediction):
    try:
        Proposal(bundle, prediction)
        compact(prediction)  # reject non-finite numbers
    except (TypeError, KeyError, AttributeError, ValueError) as exc:
        raise ValueError(f"Invalid prediction for {bundle['complex']}: {exc}") from exc
    return prediction


def publish(args, receipt, prediction):
    count = sum(len(prediction[k]) for k in ("layouts", "faces", "nodes", "links", "separate"))
    receipt.pop("error", None)
    receipt.update(status="hypotheses_require_review" if count else "abstained", hypotheses=count)
    write_text(args.out / "predictions" / receipt["id"] / "prediction.json", compact(prediction) + "\n")


def execute(args, bundle, files, receipt):
    cid, key = receipt["id"], receipt["key"]
    failure = args.cache_dir / "failures" / (key + ".json")
    try:
        prediction, metrics = model_response(files, args)
        validated(bundle, prediction)
        cache = {"key": key, "complex": cid, "status": "requires_review",
                 "metrics": metrics, "prediction": prediction}
        write_text(args.cache_dir / "cache" / (key + ".json"), compact(cache) + "\n")
        publish(args, receipt, prediction)
        receipt["metrics"] = metrics
        failure.unlink(missing_ok=True)
        return
    except subprocess.TimeoutExpired:
        error = f"Kimi timed out after {args.timeout}s"
    except (OSError, RuntimeError, ValueError) as exc:
        error = str(exc)
    receipt.update(status="inference_failed", error=error)
    write_text(failure, compact(receipt) + "\n")


def check_complexes(args, bundles, selected=()):
    fingerprint = configure(args)
    statuses, jobs, ids = [], [], set()
    for bundle in bundles:
        cid = bundle["complex"]
        if not cid.isdecimal() or cid in ids:
            raise ValueError(f"Invalid or duplicate complex ID {cid}")
        ids.add(cid)
        files = bundle_files(bundle)
        key = digest(compact([fingerprint, files]))
        receipt = {"id": cid, "key": key, "bundle": bundle["bundle"], "model": args.model,
                   "thinking": args.thinking, "maxSteps": args.max_steps,
                   "evidenceBytes": len(files["evidence.json"].encode()), "status": "pending_topology_resolution"}
        statuses.append(receipt)
        path = args.cache_dir / "cache" / (key + ".json")
        if path.exists():
            try:
                raw = json.loads(path.read_text())
                if raw["key"] != key or raw["complex"] != cid:
                    raise ValueError("Cache identity mismatch")
                prediction = validated(bundle, raw["prediction"])
            except (KeyError, TypeError, ValueError):
                # Preserve bad submissions before a retry can replace them.
                archive = args.cache_dir / "archive" / (sha256(path.read_bytes()).hexdigest() + ".json")
                archive.parent.mkdir(parents=True, exist_ok=True)
                path.replace(archive)
            else:
                publish(args, receipt, prediction)
                receipt["metrics"] = raw.get("metrics", {})
                continue
        # Do not let a previous model or older evidence leave a scoreable stale file.
        (args.out / "predictions" / cid / "prediction.json").unlink(missing_ok=True)
        failure = args.cache_dir / "failures" / (key + ".json")
        if failure.exists():
            prior = json.loads(failure.read_text())
            if prior.get("key") == key:
                receipt.update(status="inference_failed", error=prior["error"])
        if args.run and (not selected or cid in selected) and len(jobs) < args.max_calls:
            jobs.append((bundle, files, receipt))
    if set(selected) - ids:
        raise ValueError(f"Unknown complex IDs: {sorted(set(selected) - ids)}")
    if jobs:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending = {pool.submit(execute, args, *job): job[2] for job in jobs}
            for done, future in enumerate(as_completed(pending), 1):
                future.result()
                r = pending[future]
                print(f"[{done}/{len(jobs)}] {r['id']} {r['status']} {r.get('error', '')}", flush=True)
    jsonl(args.out / "resolution-status.jsonl", statuses)
    return statuses, len(jobs)


def refresh_resolution(bundles, out, *, cache_dir=None):
    """Refresh current predictions offline, including during compilation."""
    args = argparse.Namespace(out=out, cache_dir=cache_dir or out, model=None, thinking=None,
                              max_steps=None, run=False)
    return check_complexes(args, bundles)[0]


def run(args):
    selected = set(args.ids)
    if args.packet:
        packets = {row["id"]: row for row in map(json.loads, (args.compiled / "resolution-packets.jsonl")
                                                   .read_text().splitlines())}
        for key in args.packet:
            if key not in packets or not packets[key]["complexIds"]:
                raise ValueError(f"Unknown or unscoped packet {key}")
            selected.update(packets[key]["complexIds"])
    bundles = load_bundles(args.compiled, args.data)
    statuses, calls = check_complexes(args, bundles, selected)
    if args.out.resolve() == (args.compiled / "topology-resolution").resolve():
        refresh_resolution_inventory(args.compiled, statuses)
    print(f"{len(statuses)} complexes; {calls} Kimi sessions; "
          + " | ".join(f"{k}: {v}" for k, v in sorted(Counter(r["status"] for r in statuses).items())))
    return int(args.run and any(r["status"] == "inference_failed" and (not selected or r["id"] in selected)
                                for r in statuses))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiled", type=Path, help="Dated coverage compilation")
    parser.add_argument("--data", type=Path, default=HERE.parent / "data/raw")
    parser.add_argument("--out", type=Path, help="Destination for status and benchmark-compatible predictions")
    parser.add_argument("--resolution-cache", dest="cache_dir", type=Path)
    parser.add_argument("--run", action="store_true", help="Start Kimi sessions with file and shell tools")
    parser.add_argument("--ids", nargs="+", default=[], help="Restrict sessions to these complex IDs")
    parser.add_argument("--packet", action="append", help="Select the member complexes of an old question packet")
    parser.add_argument("--model")
    parser.add_argument("--thinking", action=argparse.BooleanOptionalAction)
    parser.add_argument("--kimi", default=os.environ.get("KIMI_BIN", "kimi"))
    parser.add_argument("--timeout", type=positive, default=900, help="Seconds per complex")
    parser.add_argument("--max-calls", type=positive, default=2, help="Maximum new complex sessions")
    parser.add_argument("--workers", type=positive, default=3, help="Concurrent Kimi sessions")
    parser.add_argument("--max-steps", type=positive, help="Model steps per session (default 32)")
    args = parser.parse_args()
    args.out = args.out or args.compiled / "topology-resolution"
    args.cache_dir = args.cache_dir or args.out
    if os.path.dirname(args.kimi):
        args.kimi = str(Path(args.kimi).resolve())
    try:
        return run(args)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
