"""Adaptive search regression tests using tiny fully replayable schedules."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import adaptive
from beam import Config, search
from candidates import RideIndex
from checkpoints import RunLog, read_json
from solve import replay
from test_solver import fixture
from worker import validate_options


class AdaptiveTests(unittest.TestCase):
    def test_reuses_index_prefix_and_incumbent_across_launch_windows(self):
        graph = fixture(
            [("AN", 100, 0, 0), ("BN", 200, 0, 0), ("CN", 500, 0, 0)],
            [("CS", 7200, 0, 0), ("BS", 7250, 0, 0), ("AS", 7300, 0, 0)])
        index = RideIndex(graph)
        config = Config(seed_incumbent=False, width=4)
        first = search(graph, 0, ["AN"], config, index=index)
        second = search(graph, 7200, ["CS"], config, index=index, incumbent=first["complete"])
        self.assertEqual(second["complete"].elapsed, 100)
        self.assertEqual(second["complete"].ready, 7200)
        prefix = first["partial"]
        result = search(graph, 0, ["AN"], config, index=index, prefixes=(prefix,),
                        incumbent=second["complete"])
        self.assertIs(result["complete"], second["complete"])
        with TemporaryDirectory() as tmp:
            log = RunLog(Path(tmp))
            log.snapshot(graph, 0, {}, prefix, second["complete"], second["partial"])
            self.assertEqual(log.last["partial"]["ready"], 0)
            self.assertEqual(log.last["complete"]["ready"], 7200)
            self.assertEqual(read_json(Path(tmp) / "best.json")["elapsedS"], 100)
        with self.assertRaisesRegex(ValueError, "launch window"):
            search(graph, 7200, ["AN"], config, prefixes=(prefix,))

    def test_endless_portfolio_varies_station_time_and_preserves_incumbent(self):
        # Every hour has a slow ride from A and a faster ride from C.
        trips = []
        for hour in range(24):
            t = hour * 3600
            trips.extend([
                [("AN", t + 1, 0, 0), ("BN", t + 100, 0, 0), ("CN", t + 300, 0, 0)],
                [("CS", t + 1, 0, 0), ("BS", t + 40, 0, 0), ("AS", t + 80, 0, 0)]])
        graph = fixture(*trips)
        calls, saved = [], []

        def run_round(g, ready, starts, config, **kwargs):
            calls.append((ready, tuple(starts), kwargs["index"], kwargs["prefixes"]))
            return search(g, ready, starts, config, **kwargs)

        # No wall-clock limit: cancel cooperatively after a known number of rounds.
        with patch.object(adaptive, "search", side_effect=run_round):
            result = adaptive.optimize(graph, 0, ["AN"], Config(width=4, seed_incumbent=False),
                cancelled=lambda: len(calls) > 24,
                checkpoint=lambda metrics, partial, complete, current: saved.append((metrics, partial, complete)))
        self.assertEqual(result["reason"], "cancelled")
        self.assertGreater(len({ready for ready, _, _, _ in calls}), 1)
        self.assertIn(("CS",), [starts for _, starts, _, _ in calls])
        self.assertEqual(len({id(index) for _, _, index, _ in calls}), 1)
        self.assertTrue(any(prefix for _, _, _, prefix in calls))
        self.assertEqual(result["complete"].elapsed, 79)
        durations = [complete.elapsed for _, _, complete in saved if complete]
        self.assertEqual(durations, sorted(durations, reverse=True))
        for _, partial, complete in saved:
            for state in (partial, complete):
                if state:
                    legs, start = state.itinerary()
                    report = replay(graph, legs, state.ready, (start,))
                    self.assertEqual(report["visited"], bin(state.visited).count("1"))
        expanded = [metrics["expanded"] for metrics, _, _ in saved]
        self.assertEqual(expanded, sorted(expanded))

    def test_fixed_launch_constraints_and_budget_validation(self):
        graph = fixture([("AN", 100, 0, 0), ("BN", 300, 0, 0)],
                        [("BS", 400, 0, 0), ("AS", 500, 0, 0)])
        calls = []
        def run_round(g, ready, starts, config, **kwargs):
            calls.append((ready, tuple(starts)))
            return search(g, ready, starts, config, **kwargs)
        with patch.object(adaptive, "search", side_effect=run_round):
            adaptive.optimize(graph, 0, ["AN"], Config(width=2, seed_incumbent=False),
                explore_times=False, explore_starts=False, cancelled=lambda: len(calls) > 10)
        self.assertEqual(set(calls), {(0, ("AN",))})
        self.assertIsNone(validate_options({})["maxSeconds"])
        self.assertEqual(validate_options({"adaptive": False})["maxSeconds"], 60)
        with self.assertRaises(ValueError):
            validate_options({"adaptive": False, "maxSeconds": None})

    def test_already_cancelled_still_publishes_final_checkpoint(self):
        graph = fixture([("AN", 100, 0, 0), ("BN", 300, 0, 0)])
        saved = []
        result = adaptive.optimize(graph, 0, ["AN"], Config(), cancelled=lambda: True,
            checkpoint=lambda *args: saved.append(args))
        self.assertEqual(result["reason"], "cancelled")
        self.assertEqual(saved[-1][0]["round"], 0)
        self.assertIsNone(saved[-1][2])


if __name__ == "__main__":
    unittest.main()
