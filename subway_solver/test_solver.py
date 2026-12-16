import unittest

from experiment import simulate
from graph import TemporalGraph
from solve import Leg, direct, replay, solve


def fixture(*trips, rules=(), graph=None, records=(), edges=()):
    # Stops are simple IDs. Each trip lists directional stop, time, pickup,
    # drop-off; the challenge uses the first letter as its station ID.
    directions = sorted({call[0] for trip in trips for call in trip})
    targets = sorted({stop[0] for stop in directions})
    service = {
        "status": "dated_schedule",
        "directions": [{"id": s, "parent": s[0], "complexId": s[0],
                        "canBoard": True, "canAlight": True} for s in directions],
        "required": [{"id": t, "directionIds": [s for s in directions if s[0] == t]}
                     for t in targets],
        "patterns": [{"id": str(i), "routeId": "T",
                      "calls": [[s, p, d, None] for s, _, p, d in trip]} for i, trip in enumerate(trips)],
        "trips": [{"id": str(i), "pattern": str(i), "times": [[t, t] for _, t, _, _ in trip]}
                  for i, trip in enumerate(trips)],
        "transfers": [{"from_stop_id": u, "to_stop_id": v,
                       "transfer_type": kind, "min_transfer_time": minimum}
                      for u, v, kind, minimum in rules],
    }
    return TemporalGraph(service, graph, records, edges)


class RoutingTests(unittest.TestCase):
    def test_through_ride_respects_public_call_and_overnight(self):
        graph = fixture(
            [("AS", 86380, 0, 0), ("BS", 86400, 1, 0), ("CS", 86480, 1, 0)],
            [("AS", 86000, 0, 0), ("BS", 86010, 1, 1), ("CS", 86020, 1, 0)])
        route = direct(graph, 0)
        self.assertEqual(route, [Leg("0", 0, 2)])
        result = replay(graph, route, 0, ["AS"])
        self.assertEqual(result["visited"], 3)
        self.assertEqual(result["elapsedS"], 100)

    def test_finds_branch_and_waits_for_transfer_floor(self):
        graph = fixture(
            [("AN", 0, 0, 0), ("BN", 60, 1, 0)],
            [("BS", 185, 0, 1), ("CS", 240, 1, 0)],
            [("BS", 220, 0, 1), ("CS", 280, 1, 0)],
            rules=[("B", "B", "2", 150)])
        route = solve(graph, 0, ["AN"])
        self.assertEqual(route, [Leg("0", 0, 1), Leg("2", 0, 1)])
        self.assertEqual(replay(graph, route, 0, ["AN"])["legs"][1]["transfer"]["marginS"], 10)
        with self.assertRaisesRegex(ValueError, "Missed deterministic connection"):
            replay(graph, [route[0], Leg("1", 0, 1)], 0, ["AN"])

    def test_prohibition_overrides_complex_and_cannot_teleport(self):
        graph = fixture(
            [("AN", 0, 0, 0), ("BN", 60, 1, 0)],
            [("BS", 500, 0, 0), ("CS", 600, 1, 0)],
            rules=[("B", "B", "0", 0), ("BN", "BS", "3", 0)])
        route = solve(graph, 0, ["AN"])
        self.assertEqual(replay(graph, route, 0, ["AN"])["missing"], ["C"])
        with self.assertRaisesRegex(ValueError, "No transfer"):
            replay(graph, [route[0], Leg("1", 0, 1)], 0, ["AN"])

    def test_transfer_replay_preserves_directed_fare_events(self):
        def edge(id_, a, b, mode, event):
            return {"id": id_, "from": a, "to": b, "mode": mode, "gateEvent": event,
                    "fareArea": "area", "stepFree": True, "status": "observed",
                    "distanceM": None, "timeS": {"kind": "measured", "value": 20},
                    "evidence": ["fixture"]}
        graph = fixture(
            [("AN", 0, 0, 0), ("BN", 60, 1, 0)],
            [("CS", 140, 0, 0), ("DS", 200, 1, 0)],
            graph={"serviceBindings": {"BN": "b", "CS": "c"}},
            records=[{"nodes": [[node, "fixture", None, None, None, "fixture"] for node in "bxc"]}],
            edges=[edge("out", "b", "x", "gate", "exit"), edge("in", "x", "c", "gate", "enter")])
        legs = solve(graph, 0, ["AN"])
        result = replay(graph, legs, 0, ["AN"])
        self.assertEqual(result["visited"], 4)
        self.assertEqual(result["legs"][1]["transfer"]["movement"]["gates"], ("exit", "enter"))
        self.assertNotIn("BN", graph.moves["CS"])
        self.assertEqual(simulate(graph, legs, result, trials=5, seed=2, delay_sd=0)["onPlan"], 5)

    def test_express_and_local_keep_consecutive_stop_indices(self):
        graph = fixture(
            [("AN", 0, 0, 0), ("CN", 30, 1, 0)],
            [("AN", 10, 0, 0), ("BN", 25, 0, 0), ("CN", 45, 1, 0)])
        route = solve(graph, 0, ["AN"], extend=False)
        self.assertEqual(route, [Leg("1", 0, 2)])
        with self.assertRaisesRegex(ValueError, "Invalid ride interval"):
            replay(graph, [Leg("0", 0, 2)], 0, ["AN"])


if __name__ == "__main__":
    unittest.main()
