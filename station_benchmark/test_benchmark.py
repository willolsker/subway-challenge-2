"""Offline regression using the pinned city compilation and frozen submissions."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from run import ROOT, load
from baseline import predict
from evaluate import Reference, evaluate, summarize
from export import export
from model import Proposal
from routing import StationRouter

PILOT = ROOT / "data/inference/benchmark/pilot"
IDS = ["120", "123", "124", "129", "621", "629"]


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.compiled = cls.root / "compiled"
        cls.data = ROOT / "data/raw"
        subprocess.run([sys.executable, "-B", str(ROOT / "station_harness/coverage_pipeline.py"),
                        "--date", "2025-10-15", "--gtfs", str(cls.data / "gtfs/gtfs_subway-2025.zip"),
                        "--citywide", "--out", str(cls.compiled)], check=True, stdout=subprocess.DEVNULL)
        export(cls.compiled, cls.data, cls.root / "blind", IDS)
        cls.ref = Reference(cls.compiled)

    def inputs(self, cid):
        return load(self.root / "blind" / cid / "evidence.json"), load(PILOT / cid / "prediction.json")

    def test_blind_export(self):
        for cid in IDS:
            bundle, _ = self.inputs(cid)
            for field in ("reviewed", "selectedTrack", "equipmentAccessCandidates", "parallelTrackPairs",
                          "serviceBindings", "layoutHypotheses", "paid-mezz", "reversalReviews"):
                self.assertNotIn(field, json.dumps(bundle))
            self.assertEqual({p.name for p in (self.root / "blind" / cid).iterdir()},
                             {"task.md", "evidence.json", "plan.svg"})
        b, _ = self.inputs("621")
        self.assertEqual({p["id"] for p in b["parents"]}, {"A51", "J27", "L22"})
        self.assertEqual(next(r["Escalator Rise"] for r in b["equipment"] if r["Equipment Code"] == "ES330"), "44'")
        self.assertFalse(list(self.ref.queries(b)))
        with self.assertRaises(ValueError):
            export(self.compiled, self.data, self.root / "blind", ["120"])

    def test_compared_arms(self):
        bundles, agents = zip(*(self.inputs(i) for i in IDS))
        agent, graphs = evaluate(self.ref, bundles, agents)
        baseline, _ = evaluate(self.ref, bundles, [predict(b) for b in bundles])
        self.assertEqual(agent["metrics"]["paid"]["correct"], 20)
        self.assertEqual(agent["metrics"]["portal"]["correct"], 24)
        self.assertEqual(baseline["metrics"]["paid"]["abstained"], 18)
        self.assertEqual(baseline["metrics"]["layout"]["correct"], 5)
        self.assertTrue(all(e["status"] == "inferred" for g in graphs.values() for e in g["transitions"]))
        graph = graphs["621"]
        self.assertEqual(agent["inventory"]["621"]["assetsUsed"], ["ES330", "ES331", "ES347"])
        self.assertEqual(len(agent["inventory"]["621"]["unscoredPaidPaths"]), 30)
        self.assertEqual(sum(len(s["unscoredPortalPaths"]) for s in agent["inventory"].values()), 144)
        self.assertEqual(StationRouter({}, graph["transitions"]).reachable("van"), {"van"})
        self.assertEqual(sum(e["from"] == "van" and e["to"] == "upper" for e in graph["transitions"]), 2)

    def test_no_credit_from_unknowns_or_one_way_paths(self):
        b, p = self.inputs("124")
        link = next(e for e in p["links"] if e["to"] == "east")
        link["travel"] = "forward"
        proposal = Proposal(b, p)
        self.assertTrue(proposal.answer("paid", "L13S", "L13N"))
        self.assertIsNone(proposal.answer("paid", "L13N", "L13S"))
        link["fare"] = "unknown"
        self.assertIsNone(Proposal(b, p).answer("paid", "L13S", "L13N"))

    def test_separate_is_explicit_and_not_equal_to_reentry(self):
        b, p = self.inputs("123")
        proposal = Proposal(b, p)
        self.assertFalse(proposal.answer("paid", "L12N", "L12S"))
        self.assertTrue(proposal.answer("reentry", "L12N", "L12S"))
        p["separate"].clear()
        self.assertIsNone(Proposal(b, p).answer("paid", "L12N", "L12S"))
        p["links"] = [e for e in p["links"] if e["mode"] != "public_walk"]
        self.assertIsNone(Proposal(b, p).answer("reentry", "L12N", "L12S"))

    def test_bad_inputs(self):
        for change in (lambda p: p.update(bundle="outdated"),
                       lambda p: p["links"][0].update(evidence=["unrelated"]),
                       lambda p: p["links"][0].update(timeS={"kind": "bounded", "min": 5, "max": 2}),
                       lambda p: p["faces"][0].update(platform="missing"),
                       lambda p: p["links"][0].update(asset="ES330"),
                       lambda p: p["nodes"].append(p["nodes"][0]),
                       lambda p: p["separate"].append(dict(a="L08N", b="L08S", status="inferred", evidence=["L08"]))):
            b, p = self.inputs("120")
            change(p)
            with self.assertRaises(ValueError):
                Proposal(b, p)
        b, p = self.inputs("123")
        b["date"] = "2025-10-16"
        with self.assertRaises(ValueError):
            Proposal(b, p)

    def test_false_shortcut_penalized(self):
        b, p = self.inputs("123")
        p["separate"].clear()
        p["links"].append({"from": "platformN", "to": "platformS", "fare": "paid", "mode": "walk",
                           "travel": "both", "status": "inferred", "evidence": ["L12"]})
        report, _ = evaluate(self.ref, [b], [p])
        self.assertEqual(summarize(report["queries"])["paid"]["falsePositive"], 2)


if __name__ == "__main__":
    unittest.main()
