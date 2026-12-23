"""Test the opt-in topology worker without contacting any provider."""
import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artifacts import jsonl, write_text
from resolution import validate_hypotheses
from resolve import run, refresh_resolution
from inventory import topology_status

PACKET = {"v": 1, "id": "parent:S1", "complexIds": ["1"], "parentIds": ["S1"], "name": "Station",
          "evidence": {"e0": {"kind": "track_geometry", "status": "inferred"}},
          "questions": [{"id": "layout:S1", "kind": "platform_layout", "subject": "S1",
                         "options": ["side", "island"], "evidence": ["e0"]}]}
ANSWER = {"layout:S1": [{"option": "side", "evidence": ["e0"], "reason": "Plausible in plan view only."}]}


class ResolutionTests(unittest.TestCase):
    def test_hypothesis_contract(self):
        self.assertEqual(validate_hypotheses(ANSWER, PACKET), ANSWER)
        self.assertEqual(validate_hypotheses({"layout:S1": []}, PACKET), {"layout:S1": []})
        for answer in ({}, {"layout:S1": [dict(ANSWER["layout:S1"][0], option="invented")]},
                       {"layout:S1": [dict(ANSWER["layout:S1"][0], evidence=["e99"])]},
                       {"layout:S1": [dict(ANSWER["layout:S1"][0], evidence=[])]}):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                validate_hypotheses(answer, PACKET)

    def test_offline_refresh_model_opt_in_and_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            compiled = Path(tmp)
            output = compiled / "topology-resolution"
            jsonl(compiled / "resolution-packets.jsonl", [PACKET])
            jsonl(compiled / "station-inventory.jsonl", [{
                "id": "1", "deterministic": {"status": "all_parents_have_track_candidates"},
                "equipmentInference": {"status": "no_equipment_evidence"},
                "topologyResolution": topology_status([{"id": PACKET["id"], "questions": 1}], {}),
            }])
            write_text(compiled / "coverage.json", "{}")
            args = argparse.Namespace(compiled=compiled, out=output, model=None, thinking=None,
                                      max_prompt_bytes=None, packet=None, run=False, max_calls=1, timeout=1)
            with patch("resolve.model_response", side_effect=AssertionError("unexpected model call")):
                self.assertEqual(run(args), 0)
            args.run = True
            with patch("resolve.model_response", return_value=(ANSWER, 100)) as mocked:
                self.assertEqual(run(args), 0)
                mocked.assert_called_once()
            row = json.loads((compiled / "station-inventory.jsonl").read_text())
            self.assertEqual(row["topologyResolution"]["status"], "hypotheses_require_review")
            self.assertFalse(row["topologyResolution"]["publishedByTopologyWorker"])
            self.assertEqual(row["equipmentInference"]["status"], "no_equipment_evidence")
            with patch("resolve.model_response", side_effect=AssertionError("unexpected model call")):
                self.assertEqual(refresh_resolution([PACKET], output)[0]["status"],
                                 "hypotheses_require_review")
                changed = dict(PACKET, name="Updated station")
                self.assertEqual(refresh_resolution([changed], output)[0]["status"],
                                 "pending_topology_resolution")
            self.assertEqual(len(list((output / "cache").glob("*.json"))), 1)

    def test_persistent_cache_survives_fresh_compilation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compiled = root / "first-compile"
            output = compiled / "topology-resolution"
            persistent = root / "persistent"
            jsonl(compiled / "resolution-packets.jsonl", [PACKET])
            args = argparse.Namespace(compiled=compiled, out=output, cache_dir=persistent,
                                      model=None, thinking=None, max_prompt_bytes=None,
                                      packet=None, run=True, max_calls=1, timeout=1)
            with patch("resolve.model_response", return_value=(ANSWER, 100)):
                self.assertEqual(run(args), 0)
            self.assertFalse((output / "cache").exists())
            self.assertEqual(len(list((persistent / "cache").glob("*.json"))), 1)
            regenerated = root / "fresh-compile" / "topology-resolution"
            with patch("resolve.model_response", side_effect=AssertionError("unexpected model call")):
                self.assertEqual(refresh_resolution([PACKET], regenerated, cache_dir=persistent)[0]["status"],
                                 "hypotheses_require_review")
            self.assertTrue((regenerated / "resolution-status.jsonl").exists())

    def test_failure_remains_visible_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            compiled = Path(tmp)
            output = compiled / "topology-resolution"
            jsonl(compiled / "resolution-packets.jsonl", [PACKET])
            args = argparse.Namespace(compiled=compiled, out=output, model=None, thinking=None,
                                      max_prompt_bytes=None, packet=None, run=True, max_calls=1, timeout=1)
            with patch("resolve.model_response", side_effect=ValueError("invalid answer")):
                self.assertEqual(run(args), 1)
            with patch("resolve.model_response", side_effect=AssertionError("unexpected model call")):
                self.assertEqual(refresh_resolution([PACKET], output)[0]["status"], "inference_failed")
