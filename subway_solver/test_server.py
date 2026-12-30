import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from checkpoints import RunLog, write_json
from server import Handler


class HandlerTests(unittest.TestCase):
    def test_sse_replays_and_resumes_from_last_event_id(self):
        # Exercise the actual streaming handler without binding a port.
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_json(directory / "manifest.json", {"status": "running"})
            log = RunLog(directory)
            log.event("network")
            log.event("checkpoint", sequence=1, partialVisited=7)
            log.status("partial")
            handler = Handler.__new__(Handler)
            handler.headers = {"Last-Event-ID": "1"}
            handler.wfile = io.BytesIO()
            handler.send_response = lambda *_: None
            handler.send_header = lambda *_: None
            handler.end_headers = lambda: None
            handler.events(directory)
            data = handler.wfile.getvalue().decode()
            self.assertNotIn("id: 1\n", data)
            self.assertIn("id: 2\n", data)
            self.assertIn('"partialVisited":7', data)
            self.assertIn('"status":"partial"', data)

    def test_history_reads_summary_events_and_run_id_is_safe(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "demo-run"
            run.mkdir()
            write_json(run / "manifest.json", {"status": "running"})
            log = RunLog(run)
            log.event("network")
            log.event("checkpoint", sequence=1, partialVisited=3)
            handler = Handler.__new__(Handler)
            handler.server = SimpleNamespace(run_root=root)
            handler.path = "/api/runs/demo-run/checkpoints"
            responses = []
            handler.respond = lambda status, value: responses.append((status, value))
            handler.do_GET()
            self.assertEqual(responses, [(200, [{"sequence": 1, "partialVisited": 3}])])
            handler.path = "/api/runs/../checkpoints"
            self.assertEqual(handler.route(), (None, None))


if __name__ == "__main__":
    unittest.main()
