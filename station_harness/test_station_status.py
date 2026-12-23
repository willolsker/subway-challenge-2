"""Offline cache migration, retry, and independent stage status regressions."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artifacts import compact
from harness import MODEL, main
from inventory import build_inventory
from station_status import EquipmentCache, READY, EMPTY, NO_EQUIPMENT, PENDING, FAILED, BLOCKED


def record(key, notes=()):
    return {"id": key, "stops": [{"id": "S" + key, "name": "Station " + key, "stationId": key}],
            "equipment": [["S" + key, code, note, "source"] for code, note in notes]}


PROPOSAL = {"source": "EL1", "from": "street", "to": "platform",
            "mode": "elevator", "claim": "street to platform"}


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache = EquipmentCache(self.root, MODEL, True, 12000)

    def legacy(self, r, status, **fields):
        job = self.cache.job(r)
        path = self.cache.path(job)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = (compact({"id": r["id"], "key": job["key"], "status": status, **fields}) + "\n").encode()
        path.write_bytes(data)
        return data

    def test_stale_no_evidence_and_valid_results(self):
        old = record("2")
        new = record("2", [("EL1", "street to platform")])
        good = record("3", [("EL1", "street to platform")])
        empty = record("4")
        stale = self.legacy(old, "no_evidence", proposals=[])
        self.legacy(good, "completed", proposals=[PROPOSAL])
        self.legacy(empty, "no_evidence", proposals=[])
        records = {r["id"]: r for r in (new, good, empty)}
        states, jobs = self.cache.refresh_all(records)
        self.assertEqual([states[k]["status"] for k in ("2", "3", "4")], [PENDING, READY, NO_EQUIPMENT])
        self.assertEqual(set(jobs), {"2"})
        self.assertEqual(states["3"]["proposals"], [PROPOSAL])
        archived, = (self.root / "station-results-archive" / "2").glob("*.json")
        self.assertEqual(archived.read_bytes(), stale)
        before = (self.root / "equipment-status.jsonl").read_bytes()
        states, _ = self.cache.refresh_all(records)
        self.assertEqual((self.root / "equipment-status.jsonl").read_bytes(), before)
        self.assertEqual(self.cache.stats["archived"], 1)

    def test_configuration_change_restores_compatible_proposals(self):
        r = record("2", [("EL1", "street to platform")])
        original = self.legacy(r, "completed", proposals=[PROPOSAL])
        da = EquipmentCache(self.root, "another-model", False, 12000)
        self.assertEqual(da.refresh(da.job(r))["status"], PENDING)
        self.assertEqual(self.cache.refresh(self.cache.job(r))["status"], READY)
        self.assertEqual(self.cache.stats["restored"], 1)
        self.assertIn(original, [p.read_bytes() for p in (self.root / "station-results-archive" / "2").glob("*.json")])

    def test_failed_empty_blocked_and_invalid_records(self):
        r = record("1", [("EL1", "street to platform")])
        self.legacy(r, "error", error="timeout")
        states, jobs = self.cache.refresh_all({"1": r})
        self.assertEqual(states["1"]["status"], FAILED)
        self.assertIn("1", jobs)
        self.legacy(r, "completed", proposals=[])
        self.assertEqual(self.cache.refresh(self.cache.job(r))["status"], EMPTY)
        self.legacy(r, "completed", proposals=[dict(PROPOSAL, source="EL2")])
        self.assertEqual(self.cache.refresh(self.cache.job(r))["status"], PENDING)
        limited = EquipmentCache(self.root, MODEL, True, 1)
        self.assertEqual(limited.refresh(limited.job(r))["status"], BLOCKED)
        self.assertEqual(self.cache.refresh(self.cache.job(r))["status"], PENDING)

    def test_offline_equipment_mode_never_calls_model(self):
        r = record("2", [("EL1", "street to platform")])
        with patch("harness.compile_stations", return_value=({"2": r}, {})), \
             patch("harness.model_response", side_effect=AssertionError("unexpected model call")), \
             patch("sys.argv", ["harness.py", "--out", str(self.root), "--all-stations"]):
            self.assertEqual(main(), 0)
        self.assertEqual(json.loads((self.root / "station-results/2.json").read_text())["status"], PENDING)

    def test_inventory_keeps_geometry_and_equipment_independent(self):
        r = record("2")
        reconstructed = {"id": "S2", "complexId": "2", "geometryMethod": "matched_envelope",
                         "tracks": [{}], "portals": [], "parallelTrackPairs": [],
                         "directionCandidates": {}, "reviewedLayout": None, "reviewedFare": None,
                         "unresolved": ["paid_connectivity"]}
        statuses, _ = self.cache.refresh_all({"2": r})
        row, = build_inventory([r], [reconstructed], statuses)
        self.assertEqual(row["deterministic"]["status"], "all_parents_have_track_candidates")
        self.assertEqual(row["equipmentInference"]["status"], NO_EQUIPMENT)
        self.assertEqual(row["topologyResolution"]["status"], "pending_topology_resolution")
