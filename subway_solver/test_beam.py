import json
from pathlib import Path
import tempfile
import unittest

from beam import Config, search
from candidates import RideIndex
from checkpoints import RunLog, read_json, write_json
from solve import Leg, replay
from test_solver import fixture
from worker import validate_options


class BeamTests(unittest.TestCase):
    def test_branch_avoids_too_early_departure_and_replays(self):
        graph = fixture(
            [("AN", 0, 0, 0), ("BN", 60, 1, 0)],
            [("BS", 185, 0, 1), ("CS", 240, 1, 0)],
            [("BS", 220, 0, 1), ("CS", 280, 1, 0)],
            rules=[("B", "B", "2", 150)])
        result = search(graph, 0, ["AN"], Config(width=4, max_seconds=1, seed_incumbent=False))
        legs, start = result["complete"].itinerary()
        self.assertEqual(legs, [Leg("0", 0, 1), Leg("2", 0, 1)])
        self.assertEqual(replay(graph, legs, 0, [start])["visited"], 3)
        self.assertEqual(result["complete"].strategy, "beam")

    def test_through_trip_and_overnight(self):
        graph = fixture([("AS", 86380, 0, 0), ("BS", 86400, 1, 0), ("CS", 86480, 1, 0)])
        result = search(graph, 86300, ["AS"], Config(width=4, max_seconds=1, seed_incumbent=False))
        legs, start = result["complete"].itinerary()
        self.assertEqual(legs, [Leg("0", 0, 2)])
        self.assertEqual(replay(graph, legs, 86300, [start])["arrive"], 86480)

    def test_reposition_without_new_coverage(self):
        graph = fixture(
            [("AN", 0, 0, 0), ("BN", 60, 0, 0), ("CN", 120, 0, 0)],
            [("CS", 400, 0, 0), ("BS", 460, 0, 0)],
            [("BN", 700, 0, 0), ("DN", 760, 0, 0)])
        result = search(graph, 0, ["AN"], Config(width=8, max_seconds=1, seed_incumbent=False))
        legs, start = result["complete"].itinerary()
        report = replay(graph, legs, 0, [start])
        self.assertEqual(report["visited"], 4)
        self.assertEqual(report["legs"][1]["new"], [])

    def test_incomplete_prefix_is_a_valid_checkpoint(self):
        graph = fixture(
            [("AN", 0, 0, 0), ("BN", 60, 1, 0)],
            [("CS", 220, 0, 0), ("DS", 280, 1, 0)])
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_json(directory / "manifest.json", {"status": "queued"})
            log = RunLog(directory)
            result = search(graph, 0, ["AN"], Config(width=4, max_seconds=1, seed_incumbent=False),
                checkpoint=lambda metrics, partial, complete: log.snapshot(graph, 0, metrics, partial, complete))
            self.assertIsNone(result["complete"])
            self.assertEqual(log.last["partial"]["visited"], 2)
            self.assertEqual(log.last["partial"]["missing"], ["C", "D"])
            self.assertEqual(log.last["partial"]["legs"][0]["callTimes"], ((0, 0), (60, 60)))
            saved = read_json(directory / "checkpoints" / ("%06d.json" % log.sequence))
            self.assertEqual(saved["partial"]["visited"], 2)
            events = [json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()]
            self.assertEqual([e["sequence"] for e in events], list(range(1, log.sequence + 1)))

    def test_greedy_incumbent_remains_separate_from_partial(self):
        graph = fixture([("AS", 100, 0, 0), ("BS", 200, 0, 0), ("CS", 300, 0, 0)])
        result = search(graph, 0, ["AS"], Config(width=4, max_seconds=1))
        self.assertEqual(result["complete"].strategy, "greedy")
        self.assertLess(result["partial"].visited, RideIndex(graph).full)
        self.assertEqual(result["complete"].elapsed, 200)

    def test_cancel_and_launch_window(self):
        graph = fixture([("AS", 1000, 0, 0), ("BS", 1200, 0, 0)])
        result = search(graph, 0, ["AS"], Config(seed_incumbent=False, launch_window=100))
        self.assertIsNone(result["complete"])
        cancelled = search(graph, 0, ["AS"], Config(), cancelled=lambda: True)
        self.assertEqual(cancelled["reason"], "cancelled")

    def test_validate_run_options(self):
        self.assertEqual(validate_options({"scope": "L"})["ready"], 21600)
        for options in ({"width": 0}, {"maxSeconds": 901}, {"scope": "x"}, {"ready": -1}, {"width": True}):
            with self.assertRaises(ValueError):
                validate_options(options)


if __name__ == "__main__":
    unittest.main()
