"""Prepare or explicitly execute topology-hypothesis packets; no graph promotion."""
import argparse
import json
import os
import subprocess
from collections import Counter
from hashlib import sha256
from pathlib import Path

from artifacts import compact, jsonl, write_bytes, write_text
from model_client import MODEL, model_response, positive
from resolution import resolution_key, validate_hypotheses
from inventory import refresh_resolution_inventory

HERE = Path(__file__).resolve().parent
MAX_PROMPT_BYTES = 32000


def configure(args):
    """Load the topology worker configuration from its persistent cache."""
    path = args.cache_dir / "config.json"
    saved = json.loads(path.read_text()) if path.exists() else {}
    args.model = args.model or saved.get("model", MODEL)
    if args.thinking is None:
        args.thinking = (saved.get("thinking", args.model == MODEL)
                         if args.model == saved.get("model") else args.model == MODEL)
    args.max_prompt_bytes = args.max_prompt_bytes or saved.get("maxPromptBytes", MAX_PROMPT_BYTES)
    write_text(path, compact({"v": 1, "model": args.model, "thinking": args.thinking,
                              "maxPromptBytes": args.max_prompt_bytes}) + "\n")


def archive(out, path):
    raw = path.read_bytes()
    target = out / "archive" / (sha256(raw).hexdigest() + ".json")
    if not target.exists():
        write_bytes(target, raw)
    elif target.read_bytes() != raw:
        raise ValueError("archive checksum collision")


def check_packets(args, packets):
    args.cache_dir = getattr(args, "cache_dir", None) or args.out
    configure(args)
    system = (HERE / "resolution-system.md").read_text()
    args.agent_file = HERE / "resolution-agent.yaml"
    agent = args.agent_file.read_text()
    ids = {p["id"] for p in packets}
    if len(ids) != len(packets):
        raise ValueError("duplicate resolution packet IDs")
    if args.packet and not set(args.packet) <= ids:
        raise ValueError("unknown resolution packet ID")
    statuses, calls = [], 0
    for packet in packets:
        key = resolution_key(packet, args.model, args.thinking, system, agent)
        path = args.cache_dir / "cache" / (key + ".json")
        failure = args.cache_dir / "failures" / (key + ".json")
        prompt = compact(packet)
        receipt = {"id": packet["id"], "key": key, "promptBytes": len(prompt.encode()),
                   "questions": len(packet["questions"]), "status": "pending_topology_resolution"}
        answers = None
        if path.exists():
            try:
                raw = json.loads(path.read_text())
                if raw.get("key") != key or raw.get("packet") != packet["id"]:
                    raise ValueError("cache fingerprint mismatch")
                answers = validate_hypotheses(raw["answers"], packet)
            except (ValueError, TypeError, KeyError, AttributeError):
                archive(args.cache_dir, path)
                path.unlink()
        if answers is None and receipt["promptBytes"] > args.max_prompt_bytes:
            receipt["status"] = "prompt_too_large"
        elif answers is None:
            if failure.exists():
                previous = json.loads(failure.read_text())
                if previous.get("key") == key and isinstance(previous.get("error"), str):
                    receipt.update(status="inference_failed", error=previous["error"])
            if args.run and calls < args.max_calls and (not args.packet or packet["id"] in args.packet):
                calls += 1
                if failure.exists():
                    archive(args.cache_dir, failure)
                    failure.unlink()
                try:
                    raw, _ = model_response(prompt, args)
                    answers = validate_hypotheses(raw, packet)
                    write_text(path, compact({"packet": packet["id"], "key": key,
                                              "status": "requires_review", "answers": answers}) + "\n")
                except subprocess.TimeoutExpired:
                    receipt.update(status="inference_failed", error=f"Kimi timed out after {args.timeout}s")
                except (OSError, RuntimeError, ValueError) as exc:
                    receipt.update(status="inference_failed", error=str(exc))
                if answers is None:
                    write_text(failure, compact(receipt) + "\n")
        if answers is not None:
            count = sum(len(items) for items in answers.values())
            receipt.pop("error", None)
            receipt.update(status="hypotheses_require_review" if count else "abstained", hypotheses=count)
        statuses.append(receipt)
    jsonl(args.out / "resolution-status.jsonl", statuses)
    return statuses, calls


def refresh_resolution(packets, out, *, cache_dir=None):
    """Refresh against the emitted packet fingerprints without invoking a model."""
    args = argparse.Namespace(out=out, cache_dir=cache_dir, model=None, thinking=None, max_prompt_bytes=None,
                              packet=None, run=False, max_calls=0)
    statuses, calls = check_packets(args, packets)
    assert calls == 0
    return statuses


def run(args):
    packets = [json.loads(line) for line in (args.compiled / "resolution-packets.jsonl").read_text().splitlines()]
    statuses, calls = check_packets(args, packets)
    if args.out.resolve() == (args.compiled / "topology-resolution").resolve():
        refresh_resolution_inventory(args.compiled, statuses)
    print(f"{len(packets)} topology packets; {calls} model calls; "
          + " | ".join(f"{k}: {v}" for k, v in sorted(Counter(r["status"] for r in statuses).items())))
    return int(args.run and any(r["status"] == "inference_failed" for r in statuses))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiled", type=Path)
    parser.add_argument("--out", type=Path, help="Destination for generated status.")
    parser.add_argument("--resolution-cache", dest="cache_dir", type=Path,
                        help="Persistent topology cache directory; defaults to the generated status directory.")
    parser.add_argument("--run", action="store_true", help="explicitly call Kimi; otherwise only refresh status")
    parser.add_argument("--packet", action="append", help="restrict model calls to these packet IDs")
    parser.add_argument("--model")
    parser.add_argument("--thinking", action=argparse.BooleanOptionalAction)
    parser.add_argument("--kimi", default=os.environ.get("KIMI_BIN", "kimi"))
    parser.add_argument("--timeout", type=positive, default=120)
    parser.add_argument("--max-calls", type=positive, default=2)
    parser.add_argument("--max-prompt-bytes", type=positive)
    args = parser.parse_args()
    args.out = args.out or args.compiled / "topology-resolution"
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
