"""Synthetic tests of batch mechanics, not the correctness of station predictions."""
import argparse
import json
from pathlib import Path
import tempfile
import unittest
from collections import Counter

from codex_batch import (INPUT_FILES, catalog_incompatible, collect_one, continuation, digest,
                         infrastructure_failure, run, run_one, select, summarize, tier)
from unittest.mock import patch
from export import signature
from artifacts import compact


def bundle(cid, structure="Subway", n=1, routes=None):
    return {"complex": str(cid), "v": 1, "bundle": "digest", "date": "2025-10-15",
            "originEPSG2263Ft": [0, 0], "envelopes": {}, "portals": [],
            "equipment": [], "transfers": [], "sources": {"t1": "track", "t2": "track"},
            "parents": [{"id": str(i), "name": "test", "structure": structure,
                         "daytimeRoutes": routes or ["A"], "directions": {},
                         "tracks": [{"id": "t1", "segmentsM": [[[0, 0], [0, 100]]]},
                                    {"id": "t2", "segmentsM": [[[8, 0], [8, 100]]]}]}
                        for i in range(n)]}


class BatchTests(unittest.TestCase):
    def test_selection_and_exclusion(self):
        inputs = ([bundle(i, n=2) for i in range(1, 35)]
                  + [bundle(i) for i in range(100, 170)]
                  + [bundle(i, "Elevated") for i in range(200, 240)]
                  + [bundle(i, "Open Cut") for i in range(300, 320)])
        chosen, deferred = select(inputs, {"1"})
        self.assertEqual(len(chosen), 128)
        ids = {b["complex"] for b in chosen}
        self.assertNotIn("1", ids)
        self.assertEqual(len(ids), 128)
        self.assertEqual(len(deferred), len(inputs)-129)
        self.assertEqual(select(list(reversed(inputs)), {"1"}), (chosen, deferred))
        self.assertEqual(Counter(tier(b) for b in chosen)["high"], 33)

    def test_continuation_is_exact_and_checks_receipt(self):
        inputs = [bundle(1), bundle(2), bundle(3), bundle(4)]
        for b in inputs:
            b["bundle"] = signature(b)
        with tempfile.TemporaryDirectory() as root:
            previous = Path(root)
            manifest = {"jobs": [{"id": "2", "bundle": inputs[1]["bundle"]}],
                        "excluded": ["1"], "deferred": ["3", "4"]}
            (previous / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "not collected"):
                continuation(inputs, {"1"}, previous)
            folder = previous / "2"
            folder.mkdir()
            prediction = dict(v=1, complex="2", bundle=inputs[1]["bundle"], notes=[],
                              layouts=[], nodes=[], faces=[], links=[], separate=[])
            receipt = dict(id="2", bundle=inputs[1]["bundle"], status="unverified_hypothesis",
                           predictionSha256=digest(compact(prediction)))
            (folder / "prediction.json").write_text(json.dumps(prediction))
            (folder / "receipt.json").write_text(json.dumps(receipt))
            excluded = continuation(inputs, {"1"}, previous)
            chosen, deferred = select(inputs, excluded, all_remaining=True)
            self.assertEqual({b["complex"] for b in chosen}, {"3", "4"})
            self.assertEqual(deferred, [])
            with self.assertRaisesRegex(ValueError, "partition"):
                continuation(inputs[:-1], {"1"}, previous)
            prediction["notes"] = ["changed"]
            (folder / "prediction.json").write_text(json.dumps(prediction))
            with self.assertRaisesRegex(ValueError, "receipt mismatch"):
                continuation(inputs, {"1"}, previous)

    def test_all_remaining_has_no_quota(self):
        inputs = [bundle(i) for i in range(1, 101)]
        chosen, deferred = select(inputs, {"1"}, all_remaining=True)
        self.assertEqual(len(chosen), 99)
        self.assertEqual(deferred, [])
        self.assertEqual(select(list(reversed(inputs)), {"1"}, all_remaining=True),
                         (chosen, deferred))

    def test_max_calls_caps_launched_workers(self):
        with tempfile.TemporaryDirectory() as root:
            args = argparse.Namespace(batch=Path(root)/"batch", work=Path(root)/"work",
                                      retry=False, ids=[], max_calls=2, workers=8, timeout=10)
            jobs = [{"id": str(i)} for i in range(10)]
            with patch("codex_batch.selected_jobs", return_value=jobs), \
                 patch("codex_batch.run_one", return_value="collected") as worker:
                self.assertEqual(run(args), 0)
                self.assertEqual(worker.call_count, 2)

    def test_summary_is_deduplicated_and_not_topology(self):
        b = bundle(1, n=2)
        s = summarize(b)
        self.assertEqual(len(s["geometry"]), 2)
        self.assertEqual(s["parents"][0]["tracks"], s["parents"][1]["tracks"])
        self.assertEqual(s["parents"][0]["nearParallelPairs"][0]["sampledNearestM"], [8, 8, 8])
        self.assertEqual(s["sourceKeys"], ["t1", "t2"])
        self.assertNotIn("layouts", s)
        self.assertEqual(b["parents"][0]["tracks"][0]["segmentsM"], [[[0, 0], [0, 100]]])

    def test_fake_cli_receipt(self):
        # Exercise subprocess/file plumbing only; this worker does not reconstruct.
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            fake = root / "fake-codex"
            fake.write_text("""#!/usr/bin/env python3
import json
from pathlib import Path
b = json.loads(Path("evidence.json").read_text())
p = dict(v=1, complex=b["complex"], bundle=b["bundle"], notes=[],
         layouts=[], nodes=[], faces=[], links=[], separate=[])
Path("prediction.json").write_text(json.dumps(p))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100}}))
""")
            fake.chmod(0o700)
            args = argparse.Namespace(batch=root / "persist", work=root / "work",
                                      codex=str(fake), model=None, timeout=10)
            b = bundle(1)
            b["bundle"] = signature(b)
            files = dict.fromkeys(INPUT_FILES, "test")
            files["evidence.json"] = json.dumps(b)
            job = {"id": "1", "bundle": b["bundle"], "effort": "low",
                   "inputs": {k: digest(v) for k, v in files.items()}}
            folder = args.work / "1"
            folder.mkdir(parents=True)
            for name, value in files.items():
                (folder / name).write_text(value)
            self.assertEqual(run_one(args, job), "collected")
            receipt = json.loads((args.batch / "1" / "receipt.json").read_text())
            self.assertEqual(receipt["metrics"]["usage"]["input_tokens"], 100)

    def test_catalog_failure_blocks_new_jobs(self):
        error = "failed to refresh available models: failed to decode models response: unknown variant `max`"
        self.assertTrue(catalog_incompatible(error))
        self.assertTrue(infrastructure_failure("failed: " + error))
        self.assertFalse(infrastructure_failure("failed: bad prediction schema"))
        with tempfile.TemporaryDirectory() as root:
            args = argparse.Namespace(batch=Path(root)/"batch", work=Path(root)/"work",
                                      retry=True, ids=[], max_calls=20, workers=3, timeout=10)
            jobs = [{"id": str(i)} for i in range(20)]
            with patch("codex_batch.selected_jobs", return_value=jobs), \
                 patch("codex_batch.run_one", return_value="failed: " + error) as worker:
                self.assertEqual(run(args), 1)
                self.assertEqual(worker.call_count, 3)

    def test_collector_preserves_identity_and_existing_predictions(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            args = argparse.Namespace(batch=root / "persist", work=root / "work")
            b = bundle(1)
            b["bundle"] = signature(b)
            files = dict.fromkeys(INPUT_FILES, "test")
            files["evidence.json"] = json.dumps(b)
            job = {"id": "1", "bundle": b["bundle"],
                   "inputs": {k: digest(v) for k, v in files.items()}}
            folder = args.work / "1"
            folder.mkdir(parents=True)
            for name, value in files.items():
                (folder / name).write_text(value)
            prediction = dict(v=1, complex="1", bundle=b["bundle"], notes=[],
                              layouts=[], nodes=[], faces=[], links=[], separate=[])
            dest = folder / "prediction.json"
            dest.write_text(json.dumps(prediction))
            self.assertEqual(collect_one(args, job, dest)["status"], "unverified_hypothesis")
            prediction["notes"] = ["different submission"]
            dest.write_text(json.dumps(prediction))
            with self.assertRaisesRegex(ValueError, "Prediction conflict"):
                collect_one(args, job, dest)
            (folder / "summary.json").write_text("changed")
            with self.assertRaisesRegex(ValueError, "Input fingerprint mismatch"):
                collect_one(args, job, dest)


if __name__ == "__main__":
    unittest.main()
