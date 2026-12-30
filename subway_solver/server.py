"""Local-only solver run API and resumable Server-Sent Event stream."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4

from checkpoints import RunLog, read_json
from worker import ROOT, prepare, validate_options, dataset, now, prepare_resume

from resume import acquire, owned

TERMINAL = {"completed", "partial", "cancelled", "failed"}
ACTIVE = {"queued", "loading", "running"}


class RunServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, run_root):
        super().__init__(address, Handler)
        self.run_root = Path(run_root)
        self.run_root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.active_runs()

    def runs(self):
        rows = []
        for path in self.run_root.glob("*/manifest.json"):
            try:
                rows.append(read_json(path))
            except (OSError, ValueError):
                continue
        return sorted(rows, key=lambda row: row.get("createdAt", ""), reverse=True)

    def active_runs(self):
        active = []
        for row in self.runs():
            if row["status"] not in ACTIVE:
                continue
            directory = self.run_root / row["id"]
            if owned(directory):
                active.append(row)
            else:
                # After a server/process crash the manifest may be stale.
                try:
                    fd = acquire(directory)
                except RuntimeError:
                    active.append(row)
                    continue
                try:
                    if read_json(directory / "manifest.json")["status"] in ACTIVE:
                        RunLog(directory, recover=True).status("failed", error="Worker interrupted; resume to continue",
                                                               finishedAt=now(), reason="interrupted")
                finally:
                    os.close(fd)
        return active

    def check_dataset(self, options):
        compiled, extra = dataset(options)
        if any(not (p / "service.json").is_file() for p in [compiled, *extra]):
            raise ValueError("Timetable artifacts missing; see subway_solver/README.md")

    def spawn(self, run, fd):
        attempt = read_json(run / "manifest.json").get("attempt", 1)
        try:
            with (run / "worker.log").open("ab") as output:
                process = subprocess.Popen([sys.executable, "-B", str(ROOT / "subway_solver/worker.py"), str(run),
                                            "--lock-fd", str(fd)], pass_fds=(fd,),
                                           cwd=ROOT, stdout=output, stderr=subprocess.STDOUT,
                                           start_new_session=True)
        except OSError as exc:
            RunLog(run, recover=True).status("failed", error=str(exc), finishedAt=now())
            raise

        def monitor():
            code = process.wait()
            with self.lock:
                manifest = read_json(run / "manifest.json")
                if manifest.get("attempt", 1) == attempt and manifest["status"] not in TERMINAL:
                    try:
                        lock_fd = acquire(run)
                    except RuntimeError:
                        return
                    try:
                        RunLog(run, recover=True).status("failed", error=f"Worker exited with status {code}", finishedAt=now())
                    finally:
                        os.close(lock_fd)
        threading.Thread(target=monitor, daemon=True).start()
        return read_json(run / "manifest.json")

    def launch(self, options):
        with self.lock:
            if self.active_runs():
                raise RuntimeError("A search is already active; cancel it or wait for completion")
            self.check_dataset(options)
            run = self.run_root / uuid4().hex
            prepare(run, options)
            fd = acquire(run)
            try:
                return self.spawn(run, fd)
            finally:
                os.close(fd)

    def resume(self, run, overrides):
        with self.lock:
            if self.active_runs():
                raise RuntimeError("A search is already active; cancel it or wait for completion")
            manifest = read_json(run / "manifest.json")
            self.check_dataset(validate_options({"adaptive": False, **manifest["options"]}))
            fd = acquire(run)
            try:
                prepare_resume(run, overrides)
                return self.spawn(run, fd)
            finally:
                os.close(fd)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def respond(self, status, value):
        payload = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def route(self):
        parts = urlsplit(self.path).path.strip("/").split("/")
        if parts[:2] != ["api", "runs"]:
            return None, None
        if len(parts) == 2:
            return self.server.run_root, []
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", parts[2]):
            return None, None
        run = self.server.run_root / parts[2]
        return (run, parts[3:]) if (run / "manifest.json").is_file() else (None, None)

    def do_GET(self):
        directory, rest = self.route()
        if directory is None:
            return self.respond(404, {"error": "Unknown run"})
        if directory == self.server.run_root:
            return self.respond(200, self.server.runs())
        if rest == ["events"]:
            return self.events(directory)
        if not rest:
            return self.respond(200, read_json(directory / "manifest.json"))
        if rest == ["checkpoints"]:
            rows = []
            events_path = directory / "events.jsonl"
            if events_path.is_file():
                with events_path.open(encoding="utf-8") as stream:
                    for line in stream:
                        if not line.endswith("\n"):
                            break
                        event = json.loads(line)
                        if event.pop("type") == "checkpoint":
                            rows.append(event)
            return self.respond(200, rows)
        if len(rest) == 2 and rest[0] == "checkpoints" and re.fullmatch(r"[0-9]{1,12}", rest[1]):
            path = directory / "checkpoints" / ("%06d.json" % int(rest[1]))
        elif rest in (["network"], ["result"], ["inputs"], ["best"]):
            path = directory / (rest[0] + ".json")
        else:
            return self.respond(404, {"error": "Unknown endpoint"})
        if not path.is_file():
            return self.respond(404, {"error": "Not available yet"})
        return self.respond(200, read_json(path))

    def do_POST(self):
        # The API binds only to loopback and does not allow cross-origin requests.
        # Require JSON on mutations to prevent simple cross-origin form posts.
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.respond(415, {"error": "Expected application/json"})
        directory, rest = self.route()
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 4096:
                return self.respond(413, {"error": "Request too large"})
            body = json.loads(self.rfile.read(length) or b"{}")
            if directory == self.server.run_root:
                return self.respond(202, self.server.launch(validate_options(body)))
            if directory is not None and rest == ["resume"]:
                return self.respond(202, self.server.resume(directory, body))
            if directory is not None and rest == ["cancel"]:
                if read_json(directory / "manifest.json")["status"] in ACTIVE:
                    (directory / "cancel").touch()
                return self.respond(202, {"requested": True})
            return self.respond(404, {"error": "Unknown endpoint"})
        except RuntimeError as exc:
            return self.respond(409, {"error": str(exc)})
        except (ValueError, TypeError, OSError) as exc:
            return self.respond(400, {"error": str(exc)})

    def events(self, directory):
        try:
            seen = max(0, int(self.headers.get("Last-Event-ID", "0")))
        except ValueError:
            seen = 0
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        path = directory / "events.jsonl"
        sent = 0
        file = None
        last_heartbeat = time.monotonic()
        try:
            while True:
                if file is None and path.is_file():
                    file = path.open("r", encoding="utf-8")
                if file is not None:
                    while True:
                        position = file.tell()
                        line = file.readline()
                        if not line.endswith("\n"):
                            file.seek(position)
                            break
                        sent += 1
                        if sent > seen:
                            self.wfile.write(f"id: {sent}\ndata: {line.strip()}\n\n".encode())
                            self.wfile.flush()
                if read_json(directory / "manifest.json")["status"] in TERMINAL:
                    # A status update can precede appending its event; the
                    # frontend also refreshes the manifest on stream closure.
                    break
                if time.monotonic() - last_heartbeat > 10:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    last_heartbeat = time.monotonic()
                time.sleep(.25)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if file is not None:
                file.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runs", type=Path, default=ROOT / "outputs/solver/runs")
    args = parser.parse_args()
    with RunServer(("127.0.0.1", args.port), args.runs) as server:
        print(f"Solver API on http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
