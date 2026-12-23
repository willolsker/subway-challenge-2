"""Offline Kimi integration tests. No account or provider required."""
from argparse import Namespace
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from artifacts import jsonl, write_text
from inventory import topology_status
from resolve import MODEL, check_complexes, refresh_resolution, run
from export import signature


def bundle(cid):
    row = {"complex": cid, "v": 1, "parents": [{"id": "S1", "directions": {}, "tracks": []}],
           "portals": [], "envelopes": {}, "equipment": [], "sources": {"S1": "Station"}}
    row["bundle"] = signature(row)
    return row


def answer(b):
    return dict(v=1, complex=b["complex"], bundle=b["bundle"], nodes=[], links=[], faces=[],
                separate=[], notes=[], layouts=[dict(parent="S1", kind="side", status="inferred", evidence=["S1"])])


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "topology-resolution"
        self.cache = self.root / "cache-dir"
        self.bundles = [bundle("120"), bundle("621")]
        self.args = Namespace(compiled=self.root, out=self.out, cache_dir=self.cache, data=self.root,
                              model=None, thinking=None, max_steps=None, ids=[], packet=None,
                              run=True, max_calls=2, timeout=5, workers=2, kimi=str(self.root / "fake-kimi"))

    def test_tool_worker_and_blind_inputs(self):
        worker = Path(self.args.kimi)
        worker.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv
def value(option):
    return args[args.index(option) + 1]
assert value('--model') == 'moonshot-ai/kimi-k3.1-pro' and '--thinking' in args
assert int(value('--max-steps-per-turn')) == 32
assert Path(value('--work-dir')).resolve() == Path.cwd()
assert {p.name for p in Path.cwd().iterdir()} == {'task.md', 'plan.svg', 'evidence.json'}
assert json.loads(Path(value('--mcp-config-file')).read_text()) == {'mcpServers': {}}
agent = Path(value('--agent-file')).read_text()
assert all(name in agent for name in (':ReadFile', ':Shell', ':WriteFile'))
assert 'web:' not in agent and 'subagents: {}' in agent
b = json.load(open('evidence.json'))
print(json.dumps(dict(role='assistant', tool_calls=[{'id':'one'}])))
print(json.dumps(dict(role='tool', content='ignored')))
p = dict(v=1, complex=b['complex'], bundle=b['bundle'], nodes=[], links=[], faces=[],
         separate=[], notes=[], layouts=[dict(parent='S1', kind='side', status='inferred', evidence=['S1'])])
Path('prediction.json').write_text(json.dumps(p))
print(json.dumps(dict(role='assistant', content='Complete.')))
""")
        worker.chmod(0o700)
        self.bundles[1]["sources"]["S1"] = "a" * 50000
        self.bundles[1]["bundle"] = signature(self.bundles[1])
        statuses, calls = check_complexes(self.args, self.bundles)
        self.assertEqual(calls, 2)
        for r, b in zip(statuses, self.bundles):
            self.assertEqual(r["status"], "hypotheses_require_review", r)
            self.assertEqual(r["metrics"]["toolCalls"], 1)
            self.assertEqual(r["metrics"]["assistantMessages"], 2)
            result = self.out / "predictions" / b["complex"] / "prediction.json"
            self.assertEqual(json.loads(result.read_text()), answer(b))
        self.assertEqual(check_complexes(self.args, self.bundles)[1], 0)

    def test_cache_refresh_and_invalidation(self):
        write_text(self.cache / "config.json", '{"v":1,"model":"old","thinking":false}')
        with patch("resolve.model_response", side_effect=AssertionError("unexpected model call")):
            rows = refresh_resolution(self.bundles, self.out, cache_dir=self.cache)
        self.assertEqual(rows[0]["model"], MODEL)
        self.assertTrue(rows[0]["thinking"])
        self.args.max_calls = 1
        with patch("resolve.model_response", return_value=(answer(self.bundles[0]), {})) as mocked:
            self.assertEqual(check_complexes(self.args, self.bundles)[1], 1)
            files = mocked.call_args.args[0]
            self.assertEqual(files["task.md"], (Path(__file__).resolve().parents[1] / "station_benchmark/task.md").read_text())
        fresh = self.root / "fresh"
        rows = refresh_resolution(self.bundles, fresh, cache_dir=self.cache)
        self.assertEqual(rows[0]["status"], "hypotheses_require_review")
        self.assertEqual(rows[1]["status"], "pending_topology_resolution")
        self.assertTrue((fresh / "predictions/120/prediction.json").exists())
        self.args.run = False
        self.args.thinking = False
        changed = check_complexes(self.args, self.bundles)[0]
        self.assertNotEqual(changed[0]["key"], rows[0]["key"])
        self.assertFalse((self.out / "predictions/120/prediction.json").exists())
        self.assertEqual(len(list((self.cache / "cache").glob("*.json"))), 1)

    def test_invalid_graph_and_timeout_retry(self):
        for error in (subprocess.TimeoutExpired("kimi", 1), (dict(answer(self.bundles[0]), bundle="wrong"), {})):
            with patch("resolve.model_response", side_effect=[error]):
                statuses, calls = check_complexes(self.args, self.bundles, ["120"])
            self.assertEqual(calls, 1)
            self.assertEqual(statuses[0]["status"], "inference_failed")
            self.assertFalse((self.out / "predictions/120/prediction.json").exists())
            self.assertEqual(refresh_resolution(self.bundles, self.out, cache_dir=self.cache)[0]["status"],
                             "inference_failed")
        with patch("resolve.model_response", return_value=(answer(self.bundles[0]), {})):
            status = check_complexes(self.args, self.bundles, ["120"])[0][0]
        self.assertEqual(status["status"], "hypotheses_require_review")
        self.assertNotIn("error", status)

    def test_packet_selector_and_inventory(self):
        jsonl(self.root / "resolution-packets.jsonl", [{"id": "parent:A51", "complexIds": ["621"]}])
        jsonl(self.root / "station-inventory.jsonl", [
            {"id": "621", "topologyResolution": topology_status([], None),
             "equipmentInference": {"status": "not_checked"}, "deterministic": {"status": "ok"}}])
        write_text(self.root / "coverage.json", "{}")
        self.args.packet = ["parent:A51"]
        with patch("resolve.load_bundles", return_value=self.bundles), patch(
                "resolve.model_response", return_value=(answer(self.bundles[1]), {})) as mocked:
            self.assertEqual(run(self.args), 0)
            mocked.assert_called_once()
            self.args.ids = ["999"]
            with self.assertRaises(ValueError):
                run(self.args)
            mocked.assert_called_once()
        row = json.loads((self.root / "station-inventory.jsonl").read_text())
        self.assertEqual(row["topologyResolution"]["status"], "hypotheses_require_review")
        self.assertFalse(row["topologyResolution"]["publishedByTopologyWorker"])
        self.assertEqual(row["equipmentInference"]["status"], "not_checked")
