"""Unit tests for physical transfer floors, street walks, and Branch LNS."""
import sys
import unittest
from pathlib import Path
from random import Random

sys.path.insert(0, str(Path(__file__).resolve().parent))
from beam import Config
from graph import TemporalGraph
from lns import MacroGraph, PairIndex, optimize_lns, op_deadhead_bridge, smart_solve
from solve import replay
from worker import validate_options


def make_branch_service():
    """Two dead-end branches sharing a hub, with nearby branch terminals (street shortcut)."""
    return {
        "status": "dated_schedule",
        "date": "2025-10-15",
        "required": [
            {"id": "A", "directionIds": ["AN", "AS"]},
            {"id": "B", "directionIds": ["BN", "BS"]},
            {"id": "C", "directionIds": ["CN", "CS"]},
            {"id": "D", "directionIds": ["DN", "DS"]},
            {"id": "E", "directionIds": ["EN", "ES"]},
        ],
        "directions": [
            {"id": "AN", "parent": "A", "complexId": "cA", "canBoard": True, "canAlight": True, "services": [["1"]]},
            {"id": "AS", "parent": "A", "complexId": "cA", "canBoard": True, "canAlight": True, "services": [["1"]]},
            {"id": "BN", "parent": "B", "complexId": "cB", "canBoard": True, "canAlight": True, "services": [["1"]]},
            {"id": "BS", "parent": "B", "complexId": "cB", "canBoard": True, "canAlight": True, "services": [["1"]]},
            {"id": "CN", "parent": "C", "complexId": "cC", "canBoard": True, "canAlight": True, "services": [["1"]]},
            {"id": "CS", "parent": "C", "complexId": "cC", "canBoard": True, "canAlight": True, "services": [["1"]]},
            {"id": "DN", "parent": "D", "complexId": "cD", "canBoard": True, "canAlight": True, "services": [["2"]]},
            {"id": "DS", "parent": "D", "complexId": "cD", "canBoard": True, "canAlight": True, "services": [["2"]]},
            {"id": "EN", "parent": "E", "complexId": "cE", "canBoard": True, "canAlight": True, "services": [["2"]]},
            {"id": "ES", "parent": "E", "complexId": "cE", "canBoard": True, "canAlight": True, "services": [["2"]]},
        ],
        "patterns": [
            {"id": "p1u", "routeId": "1", "calls": [["AN", 0, 0, ""], ["BN", 0, 0, ""], ["CN", 0, 0, ""]]},
            {"id": "p1d", "routeId": "1", "calls": [["CS", 0, 0, ""], ["BS", 0, 0, ""], ["AS", 0, 0, ""]]},
            {"id": "p2u", "routeId": "2", "calls": [["AN", 0, 0, ""], ["DN", 0, 0, ""], ["EN", 0, 0, ""]]},
            {"id": "p2d", "routeId": "2", "calls": [["ES", 0, 0, ""], ["DS", 0, 0, ""], ["AS", 0, 0, ""]]},
        ],
        "trips": [
            # Repeated trips every 10 minutes
            *[
                {"id": f"1u-{k}", "pattern": "p1u", "times": [[t, t], [t + 300, t + 300], [t + 600, t + 600]]}
                for k, t in enumerate(range(0, 7200, 600))
            ],
            *[
                {"id": f"1d-{k}", "pattern": "p1d", "times": [[t, t], [t + 300, t + 300], [t + 600, t + 600]]}
                for k, t in enumerate(range(120, 7200, 600))
            ],
            *[
                {"id": f"2u-{k}", "pattern": "p2u", "times": [[t, t], [t + 300, t + 300], [t + 600, t + 600]]}
                for k, t in enumerate(range(60, 7200, 600))
            ],
            *[
                {"id": f"2d-{k}", "pattern": "p2d", "times": [[t, t], [t + 300, t + 300], [t + 600, t + 600]]}
                for k, t in enumerate(range(180, 7200, 600))
            ],
        ],
        "transfers": [
            {"from_stop_id": "A", "to_stop_id": "A", "transfer_type": "2", "min_transfer_time": "180"},
            {"from_stop_id": "BN", "to_stop_id": "BS", "transfer_type": "3", "min_transfer_time": ""},
        ],
        "frequencies": [],
    }


def make_records():
    # Place branch terminals C and E only ~300m apart!
    return [{
        "stops": [
            {"id": "A", "name": "Hub A", "lonLat": [-73.990, 40.750]},
            {"id": "B", "name": "Mid B", "lonLat": [-73.980, 40.760]},
            {"id": "C", "name": "Term C", "lonLat": [-73.970, 40.770]},
            {"id": "D", "name": "Mid D", "lonLat": [-73.980, 40.762]},
            {"id": "E", "name": "Term E", "lonLat": [-73.970, 40.7725]},
        ],
        "nodes": [],
    }]


class LnsAndModelTests(unittest.TestCase):
    def test_gtfs_floors_toggle_preserves_prohibitions(self):
        svc = make_branch_service()
        strict = TemporalGraph(svc, records=make_records(), use_gtfs_floors=True)
        physical = TemporalGraph(svc, records=make_records(), use_gtfs_floors=False)
        self.assertEqual(strict.moves["AN"]["AS"].floor, 180)
        self.assertEqual(physical.moves["AN"]["AS"].floor, 1)
        # Forbidden transfer stays blocked in both modes.
        self.assertNotIn("BS", strict.moves["BN"])
        self.assertNotIn("BS", physical.moves["BN"])

    def test_street_walk_creates_symmetric_shortcut_and_replays(self):
        svc = make_branch_service()
        graph = TemporalGraph(svc, records=make_records(), use_gtfs_floors=False,
                              max_street_walk_m=500, walk_speed_mps=2.0)
        self.assertGreaterEqual(graph.street_links, 1)
        # Term C -> Term E shortcut should exist (~278m).
        self.assertIn("ES", graph.moves["CN"])
        self.assertEqual(graph.moves["CN"]["ES"].source, "street_walk")
        legs = smart_solve(graph, 0, "AN", terminals=MacroGraph(graph).terminals)
        report = replay(graph, legs, 0, ("AN",))
        self.assertEqual(report["missing"], [])
        self.assertLessEqual(report["elapsedS"], 1800)

    def test_optimize_lns_completes_and_replays(self):
        svc = make_branch_service()
        graph = TemporalGraph(svc, records=make_records(), use_gtfs_floors=False,
                              max_street_walk_m=500, walk_speed_mps=1.4)
        cfg = Config(width=16, max_seconds=1, target_margin=0, margin_weight=0)
        res = optimize_lns(graph, 0, ["AN", "CN", "EN"], cfg, max_seconds=0.8)
        self.assertIsNotNone(res["complete"])
        legs, start = res["complete"].itinerary()
        report = replay(graph, legs, res["complete"].ready, (start,))
        self.assertEqual(report["missing"], [])
        self.assertEqual(report["visited"], 5)

    def test_validate_options_supports_lns_and_legacy(self):
        lns = validate_options({
            "scope": "city", "algorithm": "lns", "useGtfsFloors": False,
            "maxStreetWalkM": 1000, "walkSpeedMps": 1.9, "optimizeMargin": False,
        })
        self.assertEqual(lns["algorithm"], "lns")
        self.assertTrue(lns["adaptive"])
        self.assertFalse(lns["useGtfsFloors"])
        self.assertEqual(lns["maxStreetWalkM"], 1000)
        legacy = validate_options({"scope": "city", "adaptive": False})
        self.assertEqual(legacy["algorithm"], "fixed")
        self.assertTrue(legacy["useGtfsFloors"])
        with self.assertRaises(ValueError):
            validate_options({"algorithm": "lns", "maxStreetWalkM": 9999})
        with self.assertRaises(ValueError):
            validate_options({"algorithm": "lns", "walkSpeedMps": 0.1})


if __name__ == "__main__":
    unittest.main()
