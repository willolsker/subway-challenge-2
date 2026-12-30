"""Prepare and run blind, resumable Codex reconstruction batches (no reference scoring)."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from hashlib import sha256
from itertools import combinations
import json
from math import atan2, degrees
from pathlib import Path
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time

from shapely.geometry import LineString, MultiLineString

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "station_harness"))
from artifacts import compact, write_text
from export import bundle_files, load_bundles, signature
from model import validate

DEFAULT_BATCH = ROOT / "data/inference/benchmark/codex-batch-001"
DEFAULT_WORK = ROOT / "outputs/benchmark/codex-batch-001"
PROMPT = """Reconstruct the station complex in your assigned directory. Read task.md and
summary.json first. Consult evidence.json and plan.svg only as needed; these
are single-line files, use Python to read specific JSON sections. The summary
describes geometry, not topology. Use local computation where helpful.
Produce prediction.json following task.md, with exact IDs and the bundle digest.
Infer supported topology and abstain where evidence is insufficient. Do not
access other stations, prior predictions, external sources, or repository files.
Leave input files unchanged. Return only a brief completion status."""
TASK_ADDENDUM = """

For this batch, summary.json is an additional permitted input: a deterministic,
lossy view of evidence.json, not a reconstruction. The full evidence.json is
authoritative and unchanged. Distances between track clips are planar and do
not establish adjacency or grade. Bearings are undirected degrees clockwise
from north. Missing summary details may be read from the raw evidence.
"""
ASSET_DROP = {"Original Installation Date", "Latest Installation Date", "Installer",
              "Service Life", "Maintained By", "NYCT Owned", "Asset Class",
              "Station Complex Description", "Station Name", "Station Description",
              "Station Complex MRN", "Georeference", "Borough", "Service Status Code"}
INPUT_FILES = ("task.md", "summary.json", "evidence.json", "plan.svg")


def save(path, obj):
    write_text(path, json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def load(path):
    return json.loads(path.read_text())


def digest(text):
    return sha256(text.encode()).hexdigest()


def geometry_summary(segments):
    """Preserve exact geometry in evidence.json; compact only the on-demand view."""
    lines = [LineString(s) for s in segments if len(s) >= 2 and len(set(map(tuple, s))) >= 2]
    if not lines:
        return {"endpoints": [[s[0], s[-1]] for s in segments if s]}, None, None
    geometry = MultiLineString(lines)
    longest = max(lines, key=lambda x: x.length)
    a, b = longest.coords[0], longest.coords[-1]
    bearing = degrees(atan2(b[0]-a[0], b[1]-a[1])) % 180
    return {"endpoints": [[list(l.coords[0]), list(l.coords[-1])] for l in lines],
            "bounds": [round(x, 2) for x in geometry.bounds],
            "lengthM": round(geometry.length, 2), "bearingDeg": round(bearing, 1)}, geometry, bearing


def summarize(bundle):
    # Deduplicate exact track geometries by serialized coordinate arrays only.
    # Never merge differently clipped records, and retain each parent/track ID.
    geometries, geometry_ids, geometry_objects = {}, {}, {}
    parents = []
    for p in bundle["parents"]:
        parent = {k: v for k, v in p.items() if k != "tracks"}
        parent["tracks"] = []
        for t in p["tracks"]:
            key = compact(t["segmentsM"])
            if key not in geometry_ids:
                gid = f"g{len(geometries)+1}"
                geometry_ids[key] = gid
                geometries[gid], *geometry_objects[gid] = geometry_summary(t["segmentsM"])
            parent["tracks"].append({"id": t["id"], "geometry": geometry_ids[key]})
        pairs = []
        for t, u in combinations(parent["tracks"], 2):
            ga, ba = geometry_objects[t["geometry"]]
            gb, bb = geometry_objects[u["geometry"]]
            if ga is None or gb is None or min(abs(ba-bb), 180-abs(ba-bb)) > 15:
                continue
            # Directed samples in both directions, not a platform-spacing classifier.
            distances = [a.interpolate(f, normalized=True).distance(b)
                         for a, b in ((ga, gb), (gb, ga)) for f in (.2, .5, .8)]
            pairs.append({"tracks": [t["id"], u["id"]],
                          "sampledNearestM": [round(min(distances), 1),
                                               round(statistics.median(distances), 1),
                                               round(max(distances), 1)]})
        # Avoid quadratic summary inflation on yards/overlapping interchanges.
        parent["nearParallelPairs"] = sorted(pairs, key=lambda p: p["sampledNearestM"][1])[:12]
        if len(pairs) > 12:
            parent["otherParallelPairsOmitted"] = len(pairs)-12
        parents.append(parent)
    envelopes = {}
    for key, rings in bundle["envelopes"].items():
        points = [p for ring in rings for p in ring]
        if points:
            xs, ys = zip(*points)
            envelopes[key] = {"boundsM": [min(xs), min(ys), max(xs), max(ys)],
                              "ringCount": len(rings), "vertices": len(points)}
    return {"v": bundle["v"], "complex": bundle["complex"], "bundle": bundle["bundle"],
            "date": bundle["date"], "originEPSG2263Ft": bundle["originEPSG2263Ft"],
            "parents": parents, "geometry": geometries, "envelopes": envelopes,
            "portals": bundle["portals"],
            "equipment": [{k: v for k, v in e.items() if k not in ASSET_DROP}
                          for e in bundle["equipment"]],
            "transfers": bundle["transfers"], "sourceKeys": list(bundle["sources"])}


def station_category(bundle):
    if len(bundle["parents"]) > 1:
        return "interchange"
    structure = bundle["parents"][0]["structure"]
    return {"Subway": "underground", "Elevated": "elevated"}.get(structure, "other")


def tier(bundle):
    if len(bundle["parents"]) > 1:
        return "high"
    if (len(bundle["parents"][0]["tracks"]) > 2 or len(bundle["equipment"]) > 2
            or len(bundle["portals"]) > 6 or len(bundle["parents"][0]["directions"]) > 2):
        return "medium"
    return "low"


def ordered_sample(bundles):
    """Round-robin across route/structure strata, deterministic hash within each."""
    strata = defaultdict(list)
    for b in bundles:
        p = b["parents"][0]
        strata[(tuple(sorted(p["daytimeRoutes"])), p["structure"])].append(b)
    for values in strata.values():
        values.sort(key=lambda b: digest("codex-batch-001:" + b["complex"]))
    result = []
    while strata:
        for key in sorted(strata, key=str):
            result.append(strata[key].pop(0))
        strata = {k: v for k, v in strata.items() if v}
    return result


def select(bundles, excluded, all_remaining=False):
    remaining = [b for b in bundles if b["complex"] not in excluded]
    cats = defaultdict(list)
    for b in remaining:
        cats[station_category(b)].append(b)
    selections = {cat: ordered_sample(cats[cat]) if all_remaining else ordered_sample(cats[cat])[:quota]
                  for cat, quota in
                  [("interchange", len(cats["interchange"])), ("underground", 50),
                   ("elevated", 30), ("other", 15)]}
    # Operational first wave: three from each category, then round-robin.
    result = []
    for cat in selections:
        result.extend(selections[cat][:3])
        selections[cat] = selections[cat][3:]
    while any(selections.values()):
        for values in selections.values():
            if values:
                result.append(values.pop(0))
    return result, sorted(set(b["complex"] for b in remaining) - {b["complex"] for b in result}, key=int)


def continuation(bundles, pilot, previous):
    """Freeze the next batch to the prior manifest's deferred IDs.

    Refuse a changed inventory or a missing/corrupt preceding prediction.
    """
    manifest = load(previous / "manifest.json")
    jobs = {j["id"]: j for j in manifest["jobs"]}
    deferred = set(manifest["deferred"])
    excluded = set(manifest["excluded"])
    inventory = {b["complex"]: b for b in bundles}
    if (len(jobs) != len(manifest["jobs"]) or len(deferred) != len(manifest["deferred"])
            or set(jobs) & deferred or excluded & (set(jobs) | deferred)
            or excluded != pilot or set(inventory) != excluded | set(jobs) | deferred):
        raise ValueError("Previous manifest does not partition the current inventory and pilot")
    for cid, job in jobs.items():
        pred_path = previous / cid / "prediction.json"
        receipt_path = previous / cid / "receipt.json"
        if not pred_path.is_file() or not receipt_path.is_file():
            raise ValueError(f"Previous batch not collected: {cid}")
        prediction, receipt = load(pred_path), load(receipt_path)
        if (job["bundle"] != inventory[cid]["bundle"]
                or receipt["id"] != cid or receipt["bundle"] != job["bundle"]
                or receipt["status"] != "unverified_hypothesis"
                or digest(compact(prediction)) != receipt["predictionSha256"]):
            raise ValueError(f"Previous batch evidence or receipt mismatch: {cid}")
        validate(inventory[cid], prediction)
    return excluded | set(jobs)


def prepare(args):
    excluded = {p.parent.name for p in args.exclude.glob("*/prediction.json")}
    bundles = list(load_bundles(args.compiled, ROOT / "data/raw"))
    previous = args.remaining_from
    if previous is not None:
        previous = previous.resolve()
        if args.batch == previous or args.work == DEFAULT_WORK or args.batch == DEFAULT_BATCH:
            raise ValueError("A continuation requires distinct --batch and --work paths")
        excluded = continuation(bundles, excluded, previous)
    chosen, deferred = select(bundles, excluded, all_remaining=previous is not None)
    jobs, pending_inputs = [], []
    for b in chosen:
        files = bundle_files(b)
        files["task.md"] += TASK_ADDENDUM
        files["summary.json"] = compact(summarize(b)) + "\n"
        dest = args.work / b["complex"]
        hashes = {k: digest(v) for k, v in files.items()}
        for name, content in files.items():
            path = dest / name
            if path.exists() and digest(path.read_text()) != hashes[name]:
                raise ValueError(f"Input conflict: {path}; choose a fresh work directory")
            if not path.exists():
                pending_inputs.append((path, content))
        jobs.append({"id": b["complex"], "names": [p["name"] for p in b["parents"]],
                     "category": station_category(b), "effort": tier(b), "bundle": b["bundle"],
                     "inputs": hashes, "evidenceBytes": len(files["evidence.json"].encode()),
                     "summaryBytes": len(files["summary.json"].encode())})
    manifest = {"v": 1, "arm": "codex-blind", "promptSha256": digest(PROMPT),
                "jobs": jobs, "excluded": sorted(excluded, key=int), "deferred": deferred}
    if previous is not None:
        manifest["previousManifestSha256"] = digest((previous / "manifest.json").read_text())
    path = args.batch / "manifest.json"
    if path.exists() and load(path) != manifest:
        raise ValueError(f"Manifest conflict: {path}; choose a fresh batch directory")
    for path_to_write, content in pending_inputs:
        write_text(path_to_write, content)
    save(path, manifest)
    print(f"Prepared {len(jobs)} jobs; {len(deferred)} deferred; "
          f"{dict(Counter(j['category'] for j in jobs))}")
    print(f"Summary {sum(j['summaryBytes'] for j in jobs):,} bytes; "
          f"raw evidence {sum(j['evidenceBytes'] for j in jobs):,} bytes")


def checked_inputs(args, job):
    folder = args.work / job["id"]
    files = {name: (folder / name).read_text() for name in INPUT_FILES}
    if {name: digest(value) for name, value in files.items()} != job["inputs"]:
        raise ValueError(f"Input fingerprint mismatch for {job['id']}")
    return files


def collect_one(args, job, prediction_path, metrics=None):
    files = checked_inputs(args, job)
    bundle = json.loads(files["evidence.json"])
    if signature(bundle) != job["bundle"]:
        raise ValueError("Evidence digest mismatch")
    if prediction_path.is_symlink() or not prediction_path.is_file() or prediction_path.stat().st_size > 8_000_000:
        raise ValueError("Expected a regular prediction.json under 8 MB")
    prediction = load(prediction_path)
    # Validate only the output contract; deliberately do NOT call Proposal,
    # compare, reference evaluation, or validate factual assertions.
    validate(bundle, prediction)
    serialized = compact(prediction)
    dest = args.batch / job["id"] / "prediction.json"
    if dest.exists() and compact(load(dest)) != serialized:
        raise ValueError(f"Prediction conflict: {dest} (preserving existing prediction)")
    write_text(dest, serialized + "\n")
    receipt = {"id": job["id"], "bundle": job["bundle"], "status": "unverified_hypothesis",
               "predictionSha256": digest(serialized)}
    if metrics:
        receipt["metrics"] = metrics
    save(args.batch / job["id"] / "receipt.json", receipt)
    return receipt


def status(args):
    manifest = load(args.batch / "manifest.json")
    for job in manifest["jobs"]:
        cid = job["id"]
        if (args.batch / cid / "prediction.json").exists():
            job["status"] = "collected"
        elif (args.work / cid / "prediction.json").exists():
            job["status"] = "ready_to_collect"
        elif (args.work / cid / "failure.json").exists():
            job["status"] = "failed"
        else:
            job["status"] = "pending"
    print(dict(Counter(j["status"] for j in manifest["jobs"])))
    if args.next:
        for j in [j for j in manifest["jobs"] if j["status"] == "pending"][:args.next]:
            print(j["id"], j["effort"], "/".join(j["names"]))


def selected_jobs(args):
    jobs = load(args.batch / "manifest.json")["jobs"]
    ids = set(args.ids)
    if ids - {j["id"] for j in jobs}:
        raise ValueError(f"Unknown batch IDs: {ids - {j['id'] for j in jobs}}")
    return [j for j in jobs if not ids or j["id"] in ids]


def collect(args):
    failures = 0
    for job in selected_jobs(args):
        cid = job["id"]
        p = args.work / cid / "prediction.json"
        if p.exists() and not (args.batch / cid / "prediction.json").exists():
            try:
                collect_one(args, job, p, {"backend": "native-agent"})
                (args.work / cid / "failure.json").unlink(missing_ok=True)
                print(f"{cid}: collected unverified hypothesis")
            except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                failures += 1
                save(args.work / cid / "failure.json", {"id": cid, "status": "contract_failure",
                                                         "error": str(exc)[:700]})
                print(f"{cid}: contract failure: {exc}", file=sys.stderr)
    return int(bool(failures))


def cli_path(requested):
    if requested:
        return requested
    return shutil.which("codex") or "/Applications/Codex.app/Contents/Resources/codex"


def catalog_incompatible(detail):
    return "failed to decode models response" in detail.lower()


def infrastructure_failure(result):
    return any(reason in result.lower() for reason in
               ("failed to initialize", "not logged in", "authentication failed",
                "unauthorized", "no such file or directory",
                "incompatible codex model catalog", "failed to decode models response"))


def run_one(args, job):
    cid = job["id"]
    folder = args.work / cid
    start = time.monotonic()
    try:
        files = checked_inputs(args, job)
        with tempfile.TemporaryDirectory(prefix="codex-station-") as root:
            work = Path(root).resolve()
            for name, content in files.items():
                (work / name).write_text(content)
            cmd = [cli_path(args.codex), "-a", "never", "exec", "--json", "--ephemeral",
                   "--ignore-user-config", "--skip-git-repo-check", "-s", "workspace-write",
                   "-C", str(work), "-c", f'model_reasoning_effort="{job["effort"]}"']
            if args.model:
                cmd.extend(["--model", args.model])
            cmd.append(PROMPT)
            with subprocess.Popen(cmd, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, start_new_session=True) as proc:
                try:
                    stream, errors = proc.communicate(timeout=args.timeout)
                except BaseException:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.communicate()
                    raise
            raw = work / "prediction.json"
            if raw.is_file() and not raw.is_symlink():
                # Preserve raw failed outputs in the ignored execution directory.
                write_text(folder / "prediction.json", raw.read_text())
            if proc.returncode or not raw.is_file():
                detail = errors.decode(errors="replace").strip().splitlines()
                # CLI errors sometimes arrive as JSON events rather than stderr.
                for line in stream.decode(errors="replace").splitlines():
                    try:
                        event = json.loads(line)
                        if event.get("type") in ("error", "turn.failed"):
                            detail.append(str(event.get("message", event.get("error", ""))))
                    except ValueError:
                        pass
                if catalog_incompatible("\n".join(detail)):
                    # Avoid printing/truncating an entire server model catalog
                    # and classify it as a batch-wide startup failure.
                    error = next(line for line in detail if catalog_incompatible(line))
                    error = error.split("; body:", 1)[0]
                    raise RuntimeError("Incompatible Codex model catalog: " + error[:300]
                                       + ". Update Codex CLI before retrying.")
                raise RuntimeError(f"Codex exit {proc.returncode}: " + " | ".join(detail[-3:])[:500])
            if any((work / k).read_text() != v for k, v in files.items()):
                raise ValueError("Worker modified an input")
            metrics = {"backend": "codex-cli", "elapsedS": round(time.monotonic()-start, 2),
                       "effort": job["effort"], "model": args.model}
            for line in stream.decode(errors="replace").splitlines():
                try:
                    event = json.loads(line)
                    if event.get("type") == "turn.completed":
                        metrics["usage"] = event.get("usage", {})
                except ValueError:
                    pass
            collect_one(args, job, raw, metrics)
        (folder / "failure.json").unlink(missing_ok=True)
        return "collected"
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError,
            subprocess.TimeoutExpired) as exc:
        save(folder / "failure.json", {"id": cid, "status": "failed", "error": str(exc)[:700]})
        return f"failed: {exc}"


def run(args):
    jobs = []
    skipped = Counter()
    for job in selected_jobs(args):
        cid = job["id"]
        folder = args.work / cid
        if (args.batch / cid / "prediction.json").exists():
            skipped["collected"] += 1
        elif args.retry and (args.ids or (folder / "failure.json").exists()):
            # Explicit retries may replace uncollected work predictions even
            # when a previous attempt did not leave a failure marker.
            jobs.append(job)
        elif (folder / "failure.json").exists():
            skipped["failed (use --retry)"] += 1
        elif (folder / "prediction.json").exists():
            skipped["ready to collect"] += 1
        else:
            jobs.append(job)
    if args.workers < 1 or args.max_calls < 1 or args.timeout < 1:
        raise ValueError("workers, max-calls and timeout must be positive")
    eligible = len(jobs)
    jobs = jobs[:args.max_calls]
    print(f"Running {len(jobs)} independent Codex sessions", flush=True)
    if eligible > len(jobs):
        print(f"Queued for later: {eligible - len(jobs)} (--max-calls)", flush=True)
    if skipped:
        print(f"Skipped: {dict(skipped)}", flush=True)
    # Do not enqueue every subprocess up front: stop launching new jobs if
    # the environment cannot initialize the CLI or authenticate.
    iterator = iter(jobs)
    failures = completed = 0
    blocked = False
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        pending = {}
        def submit():
            job = next(iterator, None)
            if job is not None:
                pending[pool.submit(run_one, args, job)] = job
        for _ in range(min(args.workers, len(jobs))):
            submit()
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                job = pending.pop(future)
                result = future.result()
                completed += 1
                failures += int(result != "collected")
                blocked |= infrastructure_failure(result)
                print(f"[{completed}/{len(jobs)}] {job['id']} {result}", flush=True)
            if not blocked:
                while len(pending) < min(args.workers, len(jobs)-completed):
                    before = len(pending)
                    submit()
                    if len(pending) == before:
                        break
    if blocked:
        print("Stopped launching jobs after CLI infrastructure failure; unstarted jobs remain queued.",
              file=sys.stderr)
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, default=DEFAULT_BATCH)
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("compiled", type=Path)
    p.add_argument("--exclude", type=Path, default=ROOT / "data/inference/benchmark/pilot")
    p.add_argument("--remaining-from", type=Path, metavar="PREVIOUS_BATCH",
                   help="Prepare exactly the deferred inventory from a fully collected previous batch")
    p.set_defaults(func=prepare)
    p = sub.add_parser("status")
    p.add_argument("--next", type=int, default=0)
    p.set_defaults(func=status)
    p = sub.add_parser("collect")
    p.add_argument("--ids", nargs="*", default=[])
    p.set_defaults(func=collect)
    p = sub.add_parser("run")
    p.add_argument("--ids", nargs="*", default=[])
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--max-calls", type=int, default=12)
    p.add_argument("--timeout", type=int, default=900)
    p.add_argument("--model")
    p.add_argument("--codex")
    p.add_argument("--retry", action="store_true")
    p.set_defaults(func=run)
    args = parser.parse_args()
    args.batch, args.work = args.batch.resolve(), args.work.resolve()
    try:
        return args.func(args) or 0
    except (ValueError, OSError, TypeError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
