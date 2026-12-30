"""Resume controller, crash recovery, and run-directory ownership."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import adaptive
from beam import Config, search
from checkpoints import RunLog, read_json, write_json
from resume import acquire, owned
from test_solver import fixture
from worker import prepare, prepare_resume


class ResumeTests(unittest.TestCase):
    def test_controller_restores_schedule_and_cumulative_metrics(self):
        trips = []
        for hour in range(24):
            t = hour * 3600
            trips.extend([[( "AN", t + 1, 0, 0), ("BN", t + 100, 0, 0), ("CN", t + 300, 0, 0)],
                          [("CS", t + 1, 0, 0), ("BS", t + 40, 0, 0), ("AS", t + 80, 0, 0)]])
        graph = fixture(*trips)
        cfg = Config(width=4, seed_incumbent=False)
        def run(rounds, restored=None):
            calls, saved, snapshots = [], [], []
            def record(g, ready, starts, config, **kwargs):
                result = search(g, ready, starts, config, **kwargs)
                calls.append((ready, tuple(starts), config.width, config.station_seconds))
                return result
            with patch.object(adaptive, "search", side_effect=record):
                adaptive.optimize(graph, 0, ["AN"], cfg, restored=restored,
                    cancelled=lambda: len(calls) >= rounds,
                    persist=lambda state: saved.append(json.loads(json.dumps(state))),
                    checkpoint=lambda metrics, *_: snapshots.append(metrics))
            return calls, saved[-1], snapshots
        continuous, _, _ = run(12)
        beginning, state, _ = run(6)
        resumed, end, snapshots = run(6, state)
        self.assertEqual(beginning + resumed, continuous)
        self.assertEqual(end["metrics"]["round"], 12)
        self.assertGreaterEqual(end["metrics"]["expanded"], state["metrics"]["expanded"])
        self.assertGreaterEqual(snapshots[0]["runtimeS"], state["metrics"]["runtimeS"])
        self.assertLessEqual(end["complete"]["elapsedS"], state["complete"]["elapsedS"])
        self.assertTrue(end["archive"])

    def test_orphan_checkpoint_and_torn_event_recovery(self):
        graph = fixture([("AN", 100, 0, 0), ("BN", 200, 0, 0), ("CN", 300, 0, 0)])
        result = search(graph, 0, ["AN"], Config(width=4, seed_incumbent=False))
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            log = RunLog(directory)
            first = log.snapshot(graph, 0, {"runtimeS": 1, "expanded": 4, "round": 1, "strategy": "initial"},
                                 result["partial"], result["complete"])
            write_json(directory / "checkpoints" / "000002.json", {**first, "sequence": 2, "runtimeS": 2})
            with (directory / "events.jsonl").open("ab") as stream:
                stream.write(b'{"type":"check')
            recovered = RunLog(directory, recover=True)
            self.assertEqual(recovered.sequence, 2)
            self.assertEqual(recovered.resume_state()["complete"]["elapsedS"], 200)
            self.assertEqual(recovered.resume_state()["metrics"]["runtimeS"], 2)
            recovered.snapshot(graph, 0, {"runtimeS": 3}, result["partial"], result["complete"])
            rows = [json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()]
            self.assertEqual([row["sequence"] for row in rows], [1, 2, 3])

    def test_ownership_and_resume_budget(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp) / "run"
            prepare(directory, {"scope": "L", "maxSeconds": 10})
            fd = acquire(directory)
            try:
                self.assertTrue(owned(directory))
                with self.assertRaises(RuntimeError):
                    acquire(directory)
                (directory / "cancel").touch()
                prepare_resume(directory, {"maxSeconds": None})
                manifest = read_json(directory / "manifest.json")
                self.assertEqual(manifest["attempt"], 2)
                self.assertEqual(manifest["options"]["maxSeconds"], 10)
                self.assertIsNone(manifest["sessionMaxSeconds"])
                self.assertFalse((directory / "cancel").exists())
                with self.assertRaises(ValueError):
                    prepare_resume(directory, {"width": 128})
            finally:
                os.close(fd)
            self.assertFalse(owned(directory))


if __name__ == "__main__":
    unittest.main()
