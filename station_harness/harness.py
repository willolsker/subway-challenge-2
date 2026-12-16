import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from compile import compile_stations

HERE = Path(__file__).resolve().parent
MODEL = "moonshot-ai/kimi-k2.7-code"


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False
    ) as handle:
        temp = Path(handle.name)
        try:
            handle.write(text)
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def jsonl(path, rows):
    write_text(path, "".join(compact(row) + "\n" for row in rows))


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


def run_all_stations(records, args):
    """Extract auditable proposals from local equipment notes, checkpointing each stop."""
    args.agent_file = HERE / "station-agent.yaml"
    system = (HERE / "station-system.md").read_text(encoding="utf-8")
    agent = args.agent_file.read_text(encoding="utf-8")
    directory = args.out / "station-results"
    directory.mkdir(parents=True, exist_ok=True)
    jobs, counts = [], {"cached": 0, "completed": 0, "failed": 0, "no_evidence": 0, "queued": 0}
    for record in records.values():
        notes = [[row[1], row[2]] for row in record["equipment"]]
        payload = compact({"complex": record["id"], "stops": [s["name"] for s in record["stops"]], "equipment": notes})
        key = digest(compact([args.model, args.thinking, system, agent, payload]))
        path = directory / (record["id"] + ".json")
        if path.exists():
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
                if previous.get("key") == key and previous.get("status") in ("completed", "no_evidence"):
                    counts["cached"] += 1
                    continue
            except (ValueError, OSError, AttributeError):
                pass
        if not notes:
            write_text(path, compact({"id": record["id"], "key": key, "status": "no_evidence", "proposals": []}) + "\n")
            counts["no_evidence"] += 1
        elif len(payload.encode()) > args.max_prompt_bytes:
            write_text(path, compact({"id": record["id"], "key": key, "status": "error", "error": "prompt exceeds --max-prompt-bytes"}) + "\n")
            counts["failed"] += 1
        else:
            jobs.append((record["id"], notes, payload, key, path))
    limit = args.max_calls if args.max_calls is not None else len(jobs)
    counts["queued"] = max(0, len(jobs) - limit)
    jobs = jobs[:limit]
    total = len(records)
    def report():
        print(f"Stations: {sum(counts.values()) - counts['queued']}/{total} accounted for | " +
              " | ".join(f"{k}: {v}" for k, v in counts.items()), file=sys.stderr, flush=True)
    report()
    def work(job):
        station, notes, payload, key, path = job
        try:
            result, _ = model_response(payload, args)
            codes = {row[0] for row in notes}
            if not isinstance(result, list):
                raise ValueError("expected a JSON array")
            for item in result:
                if not isinstance(item, dict) or set(item) != {"source", "from", "to", "mode", "claim"} or any(not isinstance(v, str) or not v.strip() for v in item.values()):
                    raise ValueError("invalid proposal fields")
                if item["source"] not in codes or item["mode"] != ("elevator" if item["source"].startswith("EL") else "escalator" if item["source"].startswith("ES") else None):
                    raise ValueError("invalid equipment reference or mode")
            output = {"id": station, "key": key, "status": "completed", "proposals": result}
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            output = {"id": station, "key": key, "status": "error", "error": str(exc)}
        write_text(path, compact(output) + "\n")
        return output["status"]
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = [executor.submit(work, job) for job in jobs]
        for future in as_completed(futures):
            status = future.result()
            counts["completed" if status == "completed" else "failed"] += 1
            report()
    return 1 if counts["failed"] else 0


def main():
    ap = argparse.ArgumentParser(description="Compile station evidence and optionally run local Kimi workers.")
    ap.add_argument("--data", type=Path, default=HERE.parent / "data" / "raw")
    ap.add_argument("--out", type=Path, default=HERE.parent / "outputs" / "stations")
    ap.add_argument("--evidence", type=Path, default=HERE / "evidence")
    ap.add_argument("--packet", action="append", help="run only these packet IDs; apply any cached packets")
    ap.add_argument("--kimi", default=os.environ.get("KIMI_BIN", "kimi"))
    ap.add_argument("--model", default=os.environ.get("KIMI_STATION_MODEL", MODEL))
    ap.add_argument("--thinking", action=argparse.BooleanOptionalAction,
                    help="override thinking mode (enabled by default for K2.7 Code)")
    ap.add_argument("--run", action="store_true", help="submit uncached source packets to Kimi")
    ap.add_argument("--max-calls", type=positive, default=None, help="maximum model calls (default: 2 for packets, unlimited for --all-stations)")
    ap.add_argument("--all-stations", action="store_true", help="extract proposals from local equipment notes for every complex")
    ap.add_argument("--workers", type=positive, default=2)
    ap.add_argument("--timeout", type=positive, default=60)
    ap.add_argument("--max-prompt-bytes", type=positive, default=12000)
    args = ap.parse_args()
    if args.thinking is None:
        args.thinking = args.model == MODEL

    print("Loading station and track data...", file=sys.stderr, flush=True)
    def progress(count, total, stop):
        if count == 1 or count == total or count % 10 == 0:
            print(f"Compiling stations: {count}/{total} ({count * 100 // total}%) — {stop}",
                  file=sys.stderr, flush=True)

    records, paths = compile_stations(args.data, progress=progress)
    if args.all_stations:
        return run_all_stations(records, args)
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
