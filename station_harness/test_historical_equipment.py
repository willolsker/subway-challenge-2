"""The frozen equipment snapshot is inspection-only, never an inference worker."""
import json
import tempfile
import unittest
from pathlib import Path

from artifacts import compact
from historical_equipment import (equipment_job, status_record, load_historical_equipment,
                                  READY, NO_EQUIPMENT, PENDING)
from inventory import build_inventory

SNAPSHOT = Path(__file__).resolve().parent.parent / "data" / "inference" / "legacy"
PROPOSAL = {"source": "EL1", "from": "street", "to": "platform",
            "mode": "elevator", "claim": "street to platform"}


def record(key, notes=()):
    return {"id": key, "stops": [{"id": "S" + key, "name": "Station " + key, "stationId": key}],
            "equipment": [["S" + key, code, note, "source"] for code, note in notes]}


class HistoricalEquipmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.root.joinpath("station-results").mkdir()
        for name in ("equipment-cache-config.json", "station-system.md", "station-agent.yaml"):
            self.root.joinpath(name).write_bytes(SNAPSHOT.joinpath(name).read_bytes())
        self.config = json.loads(self.root.joinpath("equipment-cache-config.json").read_text())

    def snapshot(self, r, status, proposals=None):
        job = equipment_job(r, self.config["model"], self.config["thinking"],
                            self.root.joinpath("station-system.md").read_text(),
                            self.root.joinpath("station-agent.yaml").read_text())
        path = self.root / "station-results" / (r["id"] + ".json")
        path.write_text(compact(status_record(job, status, proposals=proposals)) + "\n")
        return path

    def test_compatible_results_are_read_only(self):
        r = record("2", [("EL1", "street to platform")])
        path = self.snapshot(r, READY, [PROPOSAL])
        before = {p.relative_to(self.root): p.read_bytes()
                  for p in self.root.rglob("*") if p.is_file()}
        results = load_historical_equipment(self.root, {"2": r})
        self.assertEqual(results["2"]["proposals"], [PROPOSAL])
        self.assertFalse(results["2"]["proposalsAreVerified"])
        self.assertEqual(before, {p.relative_to(self.root): p.read_bytes()
                                 for p in self.root.rglob("*") if p.is_file()})
        self.assertTrue(path.exists())

    def test_stale_and_invalid_results_are_not_reused(self):
        old = record("2")
        new = record("2", [("EL1", "street to platform")])
        stale = self.snapshot(old, NO_EQUIPMENT)
        self.snapshot(record("3", [("EL1", "street to platform")]),
                      READY, [dict(PROPOSAL, source="EL99")])
        before = stale.read_bytes()
        results = load_historical_equipment(self.root, {"2": new, "3": record("3", [("EL1", "street to platform")])})
        for result in results.values():
            self.assertEqual(result["status"], "historical_snapshot_mismatch")
            self.assertEqual(result["proposals"], [])
        self.assertEqual(stale.read_bytes(), before)

    def test_inventory_does_not_confuse_historical_results_with_topology(self):
        r = record("2", [("EL1", "street to platform")])
        self.snapshot(r, PENDING)
        reconstructed = {"id": "S2", "complexId": "2", "geometryMethod": "matched_envelope",
                         "tracks": [{}], "portals": [], "parallelTrackPairs": [],
                         "directionCandidates": {}, "reviewedLayout": None, "reviewedFare": None,
                         "unresolved": ["paid_connectivity"]}
        row, = build_inventory([r], [reconstructed], load_historical_equipment(self.root, {"2": r}))
        self.assertEqual(row["deterministic"]["status"], "all_parents_have_track_candidates")
        self.assertEqual(row["equipmentInference"]["status"], PENDING)
        self.assertEqual(row["topologyResolution"]["status"], "pending_topology_resolution")
