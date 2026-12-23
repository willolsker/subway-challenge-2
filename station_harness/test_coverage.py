"""Acceptance tests for the station compiler and its offline routing contract."""
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from zipfile import ZipFile

from compile import normalize_mrn
from reconstruction import parallel_spacing, transfer_reconstruction
from shapely.geometry import LineString
from routing import StationRouter
from service import dated_service
from topology import Topology, add_reviewed_walks

HERE = Path(__file__).resolve().parent


def load_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def feed_fixture(path):
    with ZipFile(path, "w") as feed:
        tables = {
            "calendar": """service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date
keep,0,1,0,0,0,0,0,20261201,20261231
remove,0,1,0,0,0,0,0,20261201,20261231
""",
            "calendar_dates": """service_id,date,exception_type
remove,20261208,2
add,20261208,1
""",
            "routes": """route_id,route_short_name,route_type
L,L,1
A,A,1
SI,SIR,2
""",
            "trips": """route_id,service_id,trip_id,direction_id,trip_headsign
L,keep,north,0,8 Av
L,add,south,1,Canarsie
L,remove,removed,0,8 Av
A,keep,other,1,Far Rockaway
SI,keep,sir,0,St George
""",
            "stops": """stop_id,location_type,parent_station
L08,1,
L12,1,
L08N,0,L08
L08S,0,L08
L12N,0,L12
L12S,0,L12
WA,1,
WB,1,
WAN,0,WA
WBN,0,WB
unknown,1,
unknownS,0,unknown
Amb,1,
AmbN,0,Amb
SI1,1,
SI1N,0,SI1
""",
            "stop_times": """trip_id,arrival_time,departure_time,stop_id,stop_sequence,pickup_type,drop_off_type
north,08:00:00,08:00:00,L12N,1,0,1
north,08:05:00,08:05:00,L08N,2,1,0
south,25:00:00,25:00:00,L08S,1,0,1
south,25:05:00,25:05:00,L12S,2,0,0
south,25:10:00,25:10:00,unknownS,3,1,0
removed,09:00:00,09:00:00,L08N,1,0,0
other,10:00:00,10:00:00,WAN,1,0,1
other,10:04:00,10:04:00,WBN,2,1,0
other,10:07:00,10:07:00,AmbN,3,1,0
sir,11:00:00,11:00:00,SI1N,1,0,0
""",
            "transfers": """from_stop_id,to_stop_id,transfer_type,min_transfer_time
L08,L12,2,300
L12,L08,3,
""",
        }
        for table, content in tables.items():
            feed.writestr(table + ".txt", content)


class ReconstructionTests(unittest.TestCase):
    def test_normalization(self):
        self.assertEqual(normalize_mrn("021"), "21")
        self.assertEqual(normalize_mrn("000"), "0")
        self.assertEqual(normalize_mrn(""), "")
        self.assertEqual(normalize_mrn("A01"), "A01")

    def test_parallel_tracks_not_crossings_or_coincident(self):
        first = LineString([(0, 0), (300, 0)])
        parallel = LineString([(0, 25), (300, 25)])
        crossing = LineString([(150, -150), (150, 150)])
        self.assertEqual(parallel_spacing(first, parallel), [7.62, 7.62])
        self.assertIsNone(parallel_spacing(first, crossing))
        self.assertIsNone(parallel_spacing(first, first))
        self.assertIsNone(parallel_spacing(first, LineString([(0, 200), (300, 200)])))

    def test_transfer_projection_respects_portal_permissions(self):
        def row(key, origin, portals):
            return {"id": key, "originStatePlaneFt": origin, "portals": portals,
                    "tracks": [{"id": key, "segmentsM": [[[0, 0], [100, 0]]]}],
                    "geometryMethod": "matched_envelope", "evidence": [key]}
        a = row("a", [0, 0], [{"id": "out", "positionM": [0, 0], "entry": False, "exit": True}])
        b = row("b", [0, 100], [{"id": "in", "positionM": [0, 0], "entry": True, "exit": False}])
        relation = {"id": "a~b", "stops": ["a", "b"], "status": "unknown", "fare": None,
                    "basis": ["shared_complex"], "evidence": []}
        result, = transfer_reconstruction([a, b], [relation])
        self.assertEqual(result["portalPairCandidates"], [{"exitPortal": "out", "entryPortal": "in",
                                                           "planSeparationM": 30.48}])
        self.assertFalse(result["routable"])
        self.assertIsNone(result["walkingTimeS"])
        missing, = transfer_reconstruction([a], [relation])
        self.assertEqual(missing["status"], "unknown")
        self.assertEqual(missing["missingParents"], ["b"])


class DatedInventoryTests(unittest.TestCase):
    def test_calendar_joins_and_constituent_targets(self):
        day = date(2026, 12, 8)

        def row(mrn, division="BMT"):
            return {"stationId": mrn, "complexId": mrn, "division": division}

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture.zip"
            feed_fixture(path)
            local = {"L08": [row("120")], "L12": [row("123")], "WA": [row("167")], "WB": [row("167")],
                     "Amb": [row("a"), row("b")], "SI1": [row("501", "SIR")]}
            result = dated_service(path, day, local, None, False, "regular")
            self.assertEqual(result["status"], "dated_schedule")
            self.assertEqual(result["activeServiceIds"], ["add", "keep"])
            self.assertEqual({t["id"] for t in result["trips"]}, {"north", "south", "other"})
            self.assertEqual(result["trips"][-1]["times"][0], [90000, 90000])
            self.assertEqual(next(r for r in result["required"] if r["id"] == "167")["parentIds"], ["WA", "WB"])
            self.assertEqual({i["kind"] for i in result["issues"]}, {"unmatched_parent", "ambiguous_parent"})
            self.assertEqual(next(d for d in result["directions"] if d["id"] == "L08N")["canBoard"], False)
            self.assertEqual(len(result["transfers"]), 2)
            self.assertEqual(dated_service(path, date(2027, 1, 3), local, "L", False, "regular")["status"],
                             "date_outside_feed_calendar")


class TransitionTests(unittest.TestCase):
    def setUp(self):
        a = ["P1", "portal", "s1", None, None, ["map"]]
        b = ["P2", "portal", "s2", None, None, ["map"]]
        records = {"1": {"id": "1", "nodes": [a], "edges": []}, "2": {"id": "2", "nodes": [b], "edges": []}}
        self.topology = Topology(records, {
            "P1": {"kind": "Elevator", "stop": "s1", "entry": False, "exit": True},
            "P2": {"kind": "Elevator", "stop": "s2", "entry": True, "exit": False},
        })
        self.item = {"from": "P1", "to": "P2", "status": "observed", "travel": "both", "evidence": ["map"],
                     "stepFree": True, "distanceM": {"kind": "measured", "value": 73},
                     "timeS": {"kind": "bounded", "min": 60, "max": 120}}

    def test_directed_walk_and_cost_ranges(self):
        add_reviewed_walks(self.topology, [self.item], {"map": {}}, {"s1"})
        router = StationRouter(self.topology.nodes, self.topology.edges, step_free=True)
        self.assertEqual(router.route("P2", "P1")["status"], "no_path")
        self.assertEqual(router.route("P1", "P2", time=True)["status"], "missing_time_or_bound")
        result = router.route("P1", "P2", time=True, bound="max")
        self.assertEqual(result["timeS"], 120)
        self.assertEqual(result["distanceM"], {"min": 73, "max": 73})

    def test_contradiction_abstains_and_inference_is_opt_in(self):
        add_reviewed_walks(self.topology, [self.item, dict(self.item, status="conflicting")], {"map": {}}, {"s1"})
        self.assertEqual(self.topology.edges, [])
        self.assertEqual([item["status"] for item in self.topology.claims], ["observed", "conflicting"])
        add_reviewed_walks(self.topology, [dict(self.item, status="inferred")], {"map": {}}, {"s1"})
        self.assertEqual(StationRouter(self.topology.nodes, self.topology.edges).route("P1", "P2")["status"], "no_path")
        self.assertEqual(StationRouter(self.topology.nodes, self.topology.edges, exploratory=True).route("P1", "P2")["status"], "ok")


class PublishedGraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.directory = Path(cls.temp.name)
        cls.results = {}
        feed = cls.directory / "fixture.zip"
        feed_fixture(feed)
        for name, options in [("L", ["--route", "L"]), ("citywide", ["--citywide"]),
                              ("dated", ["--route", "L", "--gtfs", str(feed)])]:
            destination = cls.directory / name
            completed = subprocess.run([sys.executable, "-B", str(HERE / "coverage_pipeline.py"),
                                        "--date", "2026-12-08", "--out", str(destination), *options],
                                       text=True, capture_output=True)
            if completed.returncode:
                raise RuntimeError(completed.stderr)
            rows = load_rows(destination / "stations.jsonl") + load_rows(destination / "connectors.jsonl")
            nodes = {node[0]: node for row in rows for node in row["nodes"]}
            edges = load_rows(destination / "transitions.jsonl")
            cls.results[name] = (nodes, edges, json.loads((destination / "coverage.json").read_text()))

    def test_citywide_reconstruction_is_separate_and_recovers_padded_ids(self):
        destination = self.directory / "citywide"
        rows = load_rows(destination / "reconstruction.jsonl")
        report = self.results["citywide"][2]
        self.assertEqual(len(rows), 475)
        self.assertEqual(report["baseline"]["complexesWithEquipmentNotes"], 156)
        self.assertEqual(report["deterministicReconstruction"]["withTrackGeometry"], 475)
        self.assertEqual(report["deterministicReconstruction"]["matchedEnvelopeGeometry"], 399)
        self.assertTrue(all(not row["routable"] for row in rows))
        self.assertTrue(all(p["selectedLayout"] is None for row in rows for p in row["parallelTrackPairs"]))
        self.assertEqual(report["publishedGraph"]["exploratoryTransitions"], 0)
        self.assertEqual(report["publishedGraph"]["observedTransitions"], 270)
        equipment = {r["id"]: r for r in load_rows(destination / "equipment.jsonl")}
        self.assertEqual(equipment["EL17X"]["stationIdRaw"], "021")
        self.assertEqual(equipment["EL17X"]["stationId"], "21")
        self.assertIsNotNone(equipment["EL17X"]["stop"])
        self.assertIsNone(equipment["ES116"]["stop"])
        self.assertEqual(set(equipment["ES116"]["joinCandidates"]), {"A12", "D13"})
        grand = next(row for row in rows if row["id"] == "L12")
        self.assertEqual({a["asset"] for a in grand["equipmentAccessCandidates"]}, {"EL785", "EL786"})
        self.assertEqual(len(grand["parallelTrackPairs"]), 1)
        self.assertEqual(grand["reviewedFare"]["fare"], "separate")
        self.assertTrue(all(not row["routable"] for row in load_rows(destination / "reconstruction-transfers.jsonl")))
        inventory = load_rows(destination / "station-inventory.jsonl")
        self.assertEqual(len(inventory), 424)
        self.assertTrue(all(r["deterministic"]["status"] == "all_parents_have_track_candidates"
                            for r in inventory))
        packets = load_rows(destination / "resolution-packets.jsonl")
        grand_packet = next(p for p in packets if p["id"] == "parent:L12") if any(
            p["id"] == "parent:L12" for p in packets) else None
        if grand_packet:
            self.assertFalse(any(q["kind"] in ("platform_layout", "reversal_fare", "entrance_direction_access")
                                 for q in grand_packet["questions"]))
        receipts = load_rows(destination / "topology-resolution/resolution-status.jsonl")
        self.assertEqual([r["id"] for r in inventory], [r["id"] for r in receipts])
        self.assertTrue(all(r["status"] == "requires_dated_schedule" for r in receipts))

    def test_grand_st_approaches_and_reversals(self):
        nodes, edges, report = self.results["L"]
        router = StationRouter(nodes, edges)
        step_free = StationRouter(nodes, edges, step_free=True)
        self.assertEqual(sum(report["grandPilotChecks"].values()), 28)
        reference = json.loads((HERE / "reviews" / "grand_st.json").read_text())
        for portal, (_, direction, lift) in reference["portals"].items():
            face = "L12.face-" + direction
            own = router.route(portal, face)
            self.assertEqual([e["event"] for e in own["gateEvents"]], ["enter"])
            self.assertEqual([e["event"] for e in router.route(face, portal)["gateEvents"]], ["exit"])
            self.assertEqual(step_free.route(portal, face)["status"], "ok" if lift else "no_path")
        for a, b in (("L12.face-N", "L12.face-S"), ("L12.face-S", "L12.face-N")):
            self.assertEqual(router.route(a, b, paid_only=True)["status"], "no_path")
            self.assertEqual([e["event"] for e in router.route(a, b)["gateEvents"]], ["exit", "enter"])
        injected = dict(edges[0], id="regression-injected-shortcut", status="observed", gateEvent=None,
                        **{"from": "L12.platform-N", "to": "L12.platform-S"})
        poisoned = StationRouter(nodes, [*edges, injected])
        self.assertNotEqual(poisoned.route("L12.face-N", "L12.face-S", paid_only=True)["status"], "no_path")
        crossing = [e for e in edges if e["mode"] == "public_walk" and e["record"] == "L12~L12"]
        self.assertEqual(len(crossing), 2)
        self.assertTrue(all(any("EL785" in ref for ref in edge["evidence"]) for edge in crossing))

    def test_island_crossover_and_in_fare_interchange(self):
        nodes, edges, report = self.results["L"]
        router = StationRouter(nodes, edges)
        for a, b in (("L08.face-N", "L08.face-S"), ("L16.face-N", "L16.face-S"),
                     ("L10.face-N", "G29.face-S")):
            for start, end in ((a, b), (b, a)):
                result = router.route(start, end, paid_only=True)
                self.assertEqual((result["status"], result["gateEvents"]), ("ok", []))
        self.assertEqual(StationRouter(nodes, edges, step_free=True).route("L10.face-N", "G29.face-S")["status"], "no_path")
        self.assertEqual(router.route("L08.face-N", "L08.face-S", time=True)["status"], "missing_time_or_bound")
        self.assertEqual(report["metrics"]["stopsRepresented"], {"numerator": 24, "denominator": 24})
        gaps = load_rows(self.directory / "L" / "gap-queue.jsonl")
        self.assertTrue(any(item["subject"] == "L22:layout-conflict" for item in gaps))
        self.assertNotIn("L22.face-S", nodes)
        self.assertEqual(router.route("L20.face-N", "L20.face-S", paid_only=True)["status"], "ok")
        wilson = StationRouter(nodes, edges, step_free=True)
        self.assertEqual(wilson.route("L20.p5088dd41a806", "L20.face-N")["status"], "ok")
        self.assertEqual(wilson.route("L20.p5088dd41a806", "L20.face-S")["status"], "no_path")

    def test_penn_gate_events_independent_of_policy(self):
        nodes, edges, report = self.results["citywide"]
        router = StationRouter(nodes, edges)
        for a, b in (("A28.SL", "128.X"), ("128.X", "A28.SL")):
            paid = router.route(a, b, fare_policy=lambda events: {"entries": len(events), "price": 3})
            waived = router.route(a, b, fare_policy=lambda events: {"price": 0})
            self.assertEqual(paid["gateEvents"], waived["gateEvents"])
            self.assertEqual([event["event"] for event in waived["gateEvents"]], ["exit", "enter"])
            self.assertEqual(router.route(a, b, paid_only=True)["status"], "no_path")
            result = router.route(a, b, time=True, bound="max",
                                  unknown_time={"kind": "bounded", "min": 10, "max": 50, "label": "synthetic test"})
            self.assertEqual(result["timeS"], len(result["transitions"]) * 50)
        self.assertEqual(report["metrics"]["stopsRepresented"], {"numerator": 472, "denominator": 472})
        self.assertEqual(report["metrics"]["gtfsParentsRepresented"], {"numerator": 475, "denominator": 475})

    def test_dated_service_does_not_publish_gtfs_transfer_as_walk(self):
        nodes, edges, report = self.results["dated"]
        self.assertEqual(report["serviceStatus"], "dated_schedule")
        self.assertEqual(report["metrics"]["stopsRepresented"], {"numerator": 2, "denominator": 3})
        self.assertEqual(report["metrics"]["scheduledDirectionsWithUsableEndpoints"], {"numerator": 4, "denominator": 5})
        self.assertEqual(report["metrics"]["rideVisitableStops"], {"numerator": 2, "denominator": 3})
        self.assertEqual(StationRouter(nodes, edges).route("L08.face-N", "L12.face-N")["status"], "no_path")


if __name__ == "__main__":
    unittest.main()
