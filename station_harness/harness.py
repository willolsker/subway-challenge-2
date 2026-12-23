import argparse
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from compile import compile_stations
from artifacts import compact, digest, write_text, jsonl

HERE = Path(__file__).resolve().parent
MODEL = "moonshot-ai/kimi-k2.7-code"


def read_packet(path, records):
    packet = json.loads(path.read_text(encoding="utf-8"))
    unique = {q["id"] for q in packet["questions"]}
    if len(unique) != len(packet["questions"]) or not unique:
        raise ValueError(f"{path.name}: expected unique question IDs")
    for line in packet["lines"].values():
        if line["source"] not in packet["sources"]:
            raise ValueError(f"{path.name}: invalid source reference")
    for q in packet["questions"]:
        if not q.get("connector") and q["record"] not in records:
            raise ValueError(f"{path.name}: invalid complex {q['record']}")
        if not set(q.get("requiredLines", [])) <= packet["lines"].keys():
            raise ValueError(f"{path.name}: invalid required evidence")
    return packet


def prompt_for(packet):
    return compact({
        "evidence": {key: line["text"] for key, line in packet["lines"].items()},
        "questions": [[q["id"], q["claim"]] for q in packet["questions"]],
    })


def validate_answers(answers, packet):
    expected = {q["id"] for q in packet["questions"]}
    if not isinstance(answers, dict) or set(answers) != expected:
        raise ValueError("Kimi returned a different set of question IDs")
    for refs in answers.values():
        if not isinstance(refs, list) or any(
            not isinstance(ref, str) or ref not in packet["lines"] for ref in refs
        ):
            raise ValueError("Kimi referenced a missing evidence line")
    for question in packet["questions"]:
        refs = answers[question["id"]]
        if refs and not set(question.get("requiredLines", [])) <= set(refs):
            raise ValueError(f"Kimi omitted required evidence for {question['id']}")
    return answers


def model_response(prompt, args):
    with tempfile.TemporaryDirectory(prefix="station-worker-") as directory:
        result = subprocess.run([
            args.kimi, "--print", "--output-format", "stream-json",
            "--model", args.model, "--thinking" if args.thinking else "--no-thinking",
            "--agent-file", str(getattr(args, "agent_file", HERE / "kimi-agent.yaml")),
            "--skills-dir", directory, "--work-dir", directory,
            "--max-steps-per-turn", "1", "--max-retries-per-step", "1",
            "--max-ralph-iterations", "0", "--prompt", prompt,
        ], cwd=directory, stdin=subprocess.DEVNULL, text=True, capture_output=True,
            timeout=args.timeout, check=False)
    if result.returncode:
        detail = result.stderr.strip().splitlines()[-3:] or ["no CLI error detail"]
        raise RuntimeError("Kimi exited unsuccessfully. " + " ".join(detail)[:450])
    messages, diagnostics = [], []
    for line in result.stdout.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            if line.strip() == "Connection error.":
                raise RuntimeError("The Kimi CLI could not reach its model endpoint") from None
            if line.startswith("Error code: "):
                raise RuntimeError(f"Kimi provider error: {line[:450]}") from None
            if line.strip():
                diagnostics.append(line.strip())
            continue
        if isinstance(message, dict) and message.get("role") == "assistant":
            if message.get("tool_calls"):
                raise ValueError("Kimi returned an unexpected tool call")
            messages.append(message.get("content"))
    if not messages:
        if "Connection error." in result.stderr:
            raise RuntimeError("The Kimi CLI could not reach its model endpoint")
        detail = diagnostics or result.stderr.strip().splitlines()
        if detail:
            raise RuntimeError(f"Kimi returned no assistant message. {detail[-1][:450]}")
        raise ValueError("Kimi returned no assistant message")
    raw = messages[-1]
    if isinstance(raw, list):
        raw = "".join(part.get("text", "") for part in raw if part.get("type") == "text")
    if not isinstance(raw, str):
        raise ValueError("Kimi returned a non-text assistant message")
    raw = raw.strip()
    if raw.startswith("```") and raw.endswith("```"):
        raw = raw.partition("\n")[2].removesuffix("```").strip()
    return json.loads(raw), len(result.stdout.encode())


def run_packets(packets, args):
    system = (HERE / "kimi-system.md").read_text(encoding="utf-8")
    spec = (HERE / "kimi-agent.yaml").read_text(encoding="utf-8")
    jobs, results, receipts = [], {}, []
    for packet in packets:
        prompt = prompt_for(packet)
        size = len(prompt.encode())
        cache_inputs = [args.model, system, spec, prompt]
        if getattr(args, "cache_context", None):
            cache_inputs.extend([args.cache_context, packet])
        if args.thinking:
            cache_inputs.append("--thinking")
        key = digest(compact(cache_inputs))
        cache = args.out / "cache" / f"{key}.json"
        cached = None
        if cache.exists():
            try:
                cached = validate_answers(json.loads(cache.read_text(encoding="utf-8")), packet)
            except (ValueError, TypeError):
                pass
        if cached is not None:
            results[packet["id"]] = cached
            receipts.append({"packet": packet["id"], "status": "cache", "promptBytes": 0})
        elif (not args.run or (args.packet and packet["id"] not in args.packet)
              or len(jobs) >= args.max_calls or size > args.max_prompt_bytes):
            status = "oversize" if size > args.max_prompt_bytes else "queued"
            receipts.append({"packet": packet["id"], "status": status, "promptBytes": size})
        else:
            jobs.append((packet, prompt, cache))

    def work(job):
        packet, prompt, cache = job
        receipt = {"packet": packet["id"], "promptBytes": len(prompt.encode())}
        print(f"{packet['id']}: waiting for Kimi ({args.model}, {args.timeout}s timeout)",
              file=sys.stderr, flush=True)
        try:
            raw, output_bytes = model_response(prompt, args)
            answers = validate_answers(raw, packet)
            write_text(cache, compact(answers) + "\n")
            return answers, dict(receipt, status="kimi", outputBytes=output_bytes)
        except subprocess.TimeoutExpired:
            return None, dict(receipt, status="error", error=f"Kimi timed out after {args.timeout}s")
        except (OSError, RuntimeError, ValueError) as exc:
            return None, dict(receipt, status="error", error=str(exc))

    completed = []
    if len(jobs) == 1:
        completed = [work(jobs[0])]
    elif jobs:
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            completed = list(executor.map(work, jobs))
    for answers, receipt in completed:
        receipts.append(receipt)
        if answers is not None:
            results[receipt["packet"]] = answers
    return results, receipts


def apply_packets(records, packets, results):
    connectors, source_index = {}, {}
    for packet in packets:
        prefix = packet["id"]
        answer = results.get(prefix, {})
        for label, line in packet["lines"].items():
            source_index[f"{prefix}:{label}"] = {
                "url": packet["sources"][line["source"]],
                "locator": line["locator"],
                "excerptSha256": digest(line["text"]),
            }
        for q in packet["questions"]:
            refs = answer.get(q["id"], [])
            if not refs:
                continue
            if q.get("connector"):
                record = connectors.setdefault(q["record"], {
                    "v": 1, "id": q["record"], "nodes": [], "edges": [], "faces": [], "unknown": [],
                })
            else:
                record = records[q["record"]]
            evidence = ["documented", [f"{prefix}:{ref}" for ref in refs]]
            for field in ("nodes", "edges", "faces"):
                for row in q.get(field, []):
                    item = [*row, evidence]
                    if item not in record[field]:
                        record[field].append(item)
            for ref, field in q.get("resolves", []):
                record["unknown"] = [row for row in record["unknown"] if row[:2] != [ref, field]]
            record["unknown"].extend(row for row in q.get("unknown", []) if row not in record["unknown"])

    nodes = {}
    stops = {stop["id"] for record in records.values() for stop in record["stops"]}
    network = [*records.values(), *connectors.values()]
    for record in network:
        for node in record["nodes"]:
            node_id, kind, stop, level, coord, evidence = node
            if node_id in nodes or (stop is not None and stop not in stops):
                raise ValueError(f"Duplicate node or unknown station {node_id}")
            nodes[node_id] = kind
    for record in network:
        for face, track, direction, evidence in record["faces"]:
            if nodes.get(face) != "platform" or direction not in ("N", "S"):
                raise ValueError(f"Malformed platform face {face}")
        for start, end, mode, travel, fare, meters, evidence in record["edges"]:
            if start not in nodes or end not in nodes or start == end:
                raise ValueError(f"Invalid edge {start} → {end}")
            if travel not in ("both", "forward") or fare not in ("none", "enter_at_end"):
                raise ValueError(f"Invalid edge directions or fare {start} → {end}")
            if (mode == "gate") != (fare == "enter_at_end"):
                raise ValueError(f"Invalid fare boundary {start} → {end}")
            if mode == "gate" and (nodes[end] != "paid_gate_landing" or nodes[start].startswith("paid")):
                raise ValueError(f"Gate must point toward its paid landing {start} → {end}")
            if meters is not None and (not isinstance(meters, (int, float)) or meters < 0):
                raise ValueError(f"Invalid distance {start} → {end}")
    return connectors, source_index


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def refresh_equipment(records, args):
    from station_status import EquipmentCache
    cache = EquipmentCache.configured(args.out, MODEL,
        model=args.model if args.equipment_only else None,
        thinking=args.thinking if args.equipment_only else None,
        max_prompt_bytes=args.max_prompt_bytes if args.equipment_only else None)
    statuses, jobs = cache.refresh_all(records)
    print(f"Equipment cache refresh: {len(statuses)} complexes; "
          f"{cache.stats['stale']} stale entries archived; {cache.stats['restored']} restored.",
          file=sys.stderr, flush=True)
    return cache, statuses, jobs


def run_equipment_only(cache, statuses, jobs, args):
    """Explicit opt-in to the legacy equipment extractor; never a topology resolver."""
    from collections import Counter
    from station_status import status_record, validate_proposals, READY, EMPTY, FAILED, BLOCKED

    total_jobs = len(jobs)
    limit = args.max_calls if args.max_calls is not None else total_jobs
    scheduled = list(jobs.values())[:limit] if args.run else []
    finished = 0

    def report():
        counts = Counter(item["status"] for item in statuses.values())
        print(f"Equipment worker: {finished}/{len(scheduled)} scheduled calls completed | "
              + " | ".join(f"{k}: {v}" for k, v in sorted(counts.items())),
              file=sys.stderr, flush=True)

    report()
    if not args.run:
        return 0
    args.agent_file = HERE / "station-agent.yaml"
    args.model, args.thinking = cache.model, cache.thinking

    def work(job):
        try:
            raw, _ = model_response(job["payload"], args)
            proposals = validate_proposals(raw, job["notes"])
            result = status_record(job, READY if proposals else EMPTY, proposals=proposals)
        except subprocess.TimeoutExpired:
            result = status_record(job, FAILED, error=f"Kimi timed out after {args.timeout}s")
        except (OSError, RuntimeError, ValueError) as exc:
            result = status_record(job, FAILED, error=str(exc))
        return job, result

    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = [executor.submit(work, job) for job in scheduled]
        for future in as_completed(futures):
            job, result = future.result()
            # Keep the failed receipt if retrying; pending is just a placeholder.
            cache.save(job, result, archive_previous=statuses[job["id"]]["status"] == FAILED)
            statuses[job["id"]] = result
            finished += 1
            cache.write_index(statuses)
            report()
    return int(any(s["status"] in (FAILED, BLOCKED) for s in statuses.values()))

def main():
    ap = argparse.ArgumentParser(description="Compile station evidence and optionally run local Kimi workers.")
    ap.add_argument("--data", type=Path, default=HERE.parent / "data" / "raw")
    ap.add_argument("--out", type=Path, default=HERE.parent / "outputs" / "stations")
    ap.add_argument("--evidence", type=Path, default=HERE / "evidence")
    ap.add_argument("--packet", action="append", help="run only these packet IDs; apply any cached packets")
    ap.add_argument("--kimi", default=os.environ.get("KIMI_BIN", "kimi"))
    ap.add_argument("--model", default=os.environ.get("KIMI_STATION_MODEL"))
    ap.add_argument("--thinking", action=argparse.BooleanOptionalAction,
                    help="override thinking mode (enabled by default for K2.7 Code)")
    ap.add_argument("--run", action="store_true", help="explicitly submit uncached packets or equipment jobs to Kimi")
    ap.add_argument("--max-calls", type=positive, default=None, help="maximum model calls (default: 2 for packets, unlimited for explicit --run --equipment-only)")
    ap.add_argument("--equipment-only", "--all-stations", "--refresh-status", dest="equipment_only",
                    action="store_true", help="refresh the legacy equipment cache offline; add --run to call Kimi")
    ap.add_argument("--workers", type=positive, default=2)
    ap.add_argument("--timeout", type=positive, default=60)
    ap.add_argument("--max-prompt-bytes", type=positive)
    args = ap.parse_args()
    if args.equipment_only and args.packet:
        ap.error("--packet is for curated evidence review, not equipment extraction")
    print("Loading station and track data...", file=sys.stderr, flush=True)
    def progress(count, total, stop):
        if count == 1 or count == total or count % 10 == 0:
            print(f"Compiling stations: {count}/{total} ({count * 100 // total}%) — {stop}",
                  file=sys.stderr, flush=True)

    records, paths = compile_stations(args.data, progress=progress)
    cache, statuses, jobs = refresh_equipment(records, args)
    if args.equipment_only:
        return run_equipment_only(cache, statuses, jobs, args)
    args.model = args.model or MODEL
    args.thinking = args.model == MODEL if args.thinking is None else args.thinking
    args.max_prompt_bytes = args.max_prompt_bytes or 12000
    if args.max_calls is None:
        args.max_calls = 2
    packets = [read_packet(path, records) for path in sorted(args.evidence.glob("*.json"))]
    if len({packet["id"] for packet in packets}) != len(packets):
        raise ValueError("Source packet IDs must be unique")
    if args.packet and not set(args.packet) <= {packet["id"] for packet in packets}:
        ap.error("unknown packet ID")
    results, receipts = run_packets(packets, args)
    connectors, source_index = apply_packets(records, packets, results)
    write_text(args.out / "sources.json", compact({
        "local": {key: path.name for key, path in paths.items()}, "external": source_index,
    }) + "\n")
    jsonl(args.out / "stations.jsonl", (records[key] for key in sorted(records)))
    jsonl(args.out / "connectors.jsonl", (connectors[key] for key in sorted(connectors)))
    jsonl(args.out / "gap-queue.jsonl", (
        {"record": record["id"], "subject": row[0], "field": row[1], "reason": row[2]}
        for record in records.values() for row in record["unknown"]
    ))
    jsonl(args.out / "evidence-queue.jsonl", (
        {"packet": packet["id"], "record": q["record"], "id": q["id"], "claim": q["claim"]}
        for packet in packets for q in packet["questions"] if not results.get(packet["id"], {}).get(q["id"])
    ))
    jsonl(args.out / "runs.jsonl", receipts)
    errors = sum(r["status"] == "error" for r in receipts)
    print(f"{len(records)} complexes, {sum(len(r['stops']) for r in records.values())} stops, "
          f"{len(connectors)} enriched connectors, {len(results)} validated source packets, {errors} worker errors")
    for receipt in receipts:
        if receipt["status"] == "error":
            print(f"{receipt['packet']}: {receipt['error']}")
    return 1 if errors else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Station harness cancelled.", file=sys.stderr)
        raise SystemExit(130) from None
