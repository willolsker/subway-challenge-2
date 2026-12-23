"""Multi-step Kimi CLI worker. A fresh working directory per complex."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

MODEL = "moonshot-ai/kimi-k3.1-pro"
AGENT = Path(__file__).resolve().with_name("resolution-agent.yaml")
PROMPT = ("Perform one independent, blind station reconstruction. Work only in your current directory. "
          "Read task.md there and follow it exactly. No other directories, web, hints or assistance. "
          "Write prediction.json in that directory. Report completion briefly. No other files.")


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def metrics(stream):
    steps = tools = 0
    for line in stream.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("role") == "assistant":
            steps += 1
            tools += len(message.get("tool_calls") or [])
    return {"assistantMessages": steps, "toolCalls": tools, "streamBytes": len(stream)}


def model_response(files, args):
    # No repo, prior answers, global MCP servers or user skills in the task directory.
    with tempfile.TemporaryDirectory(prefix="station-worker-") as directory:
        root = Path(directory).resolve()
        work = root / "station"
        work.mkdir()
        for name, content in files.items():
            (work / name).write_text(content, encoding="utf-8")
        skills = root / "skills"
        skills.mkdir()
        mcp = root / "mcp.json"
        mcp.write_text('{"mcpServers":{}}')
        cmd = [
            args.kimi, "--print", "--output-format", "stream-json",
            "--model", args.model, "--thinking" if args.thinking else "--no-thinking",
            "--agent-file", str(AGENT), "--mcp-config-file", str(mcp),
            "--skills-dir", str(skills), "--work-dir", str(work),
            "--max-steps-per-turn", str(args.max_steps), "--max-retries-per-step", "1",
            "--max-ralph-iterations", "0", "--prompt", PROMPT,
        ]
        start = time.monotonic()
        with subprocess.Popen(cmd, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, start_new_session=True) as proc:
            try:
                stream, errors = proc.communicate(timeout=args.timeout)
            except BaseException:
                # Stop shell children too on timeout or cancellation.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.communicate()
                raise
        if proc.returncode or not (work / "prediction.json").exists():
            if b"Connection error." in errors + stream:
                raise RuntimeError("Kimi could not reach the model endpoint")
            if proc.returncode:
                detail = errors.decode(errors="replace").strip().splitlines()
                raise RuntimeError(f"Kimi exited {proc.returncode}: " + " ".join(detail[-2:])[:350])
            raise ValueError("Kimi did not write prediction.json")
        for name, content in files.items():
            path = work / name
            if path.is_symlink() or not path.is_file() or path.read_bytes() != content.encode():
                raise ValueError(f"Worker changed {name}")
        output = work / "prediction.json"
        if output.is_symlink() or not output.is_file() or output.stat().st_size > 8_000_000:
            raise ValueError("Expected a regular prediction.json under 8 MB")
        return json.loads(output.read_bytes()), dict(metrics(stream), elapsedS=round(time.monotonic() - start, 2))
