"""Bounded, tool-free local Kimi CLI adapter for topology inference."""
import argparse
import json
import subprocess
import tempfile

MODEL = "moonshot-ai/kimi-k2.7-code"


def model_response(prompt, args):
    with tempfile.TemporaryDirectory(prefix="station-worker-") as directory:
        result = subprocess.run([
            args.kimi, "--print", "--output-format", "stream-json",
            "--model", args.model, "--thinking" if args.thinking else "--no-thinking",
            "--agent-file", str(args.agent_file),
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


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number
