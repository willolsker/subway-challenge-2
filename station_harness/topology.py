"""Compile reviewed topology and keep geometric joins as separate candidates."""
import json
from collections import defaultdict
from math import dist

from pyproj import Transformer
from shapely import from_wkt

from compile import normalize_mrn, read_csv
from harness import apply_packets, digest, read_packet, validate_answers
from pilots.grand_st import pilot
from routing import validate_cost

US_FOOT_M = 1200 / 3937


def pair_id(a, b):
    return "~".join(sorted((a, b)))


class Topology:
    def __init__(self, records, portal_records):
        self.records = records
        self.portal_records = portal_records
        self.nodes = {row[0]: row for record in records.values() for row in record["nodes"]}
        self.connectors = {}
        self.areas = {}
        self.boardings = {}
        self.edges = []
        self.claims = []
        self.layouts = {}
        self.reversal_review = {}
        self.connection_reviews = {}

    def node(self, record, key, kind, stop, evidence, area=None, level=None):
        row = [key, kind, stop, level, None, evidence]
        if key in self.nodes and row != self.nodes[key]:
            raise ValueError(f"Conflicting descriptions for {key}")
        if key not in self.nodes:
            record["nodes"].append(row)
            self.nodes[key] = row
        if area:
            previous = self.areas.setdefault(key, area)
            if previous != area:
                raise ValueError(f"Conflicting fare areas for {key}")
        return key

    def edge(self, record, a, b, mode, travel, fare, evidence, *, step_free=None,
             distance=None, time=None, status="observed"):
        validate_cost(distance)
        validate_cost(time)
        if a == b or a not in self.nodes or b not in self.nodes or travel not in ("both", "forward", "reverse"):
            raise ValueError(f"Invalid transition {a} → {b}")
        enter = fare == "enter_at_end"
        if fare not in ("none", "enter_at_end") or enter != (mode == "gate"):
            raise ValueError(f"Invalid gate definition {a} → {b}")
        if enter:
            if self.areas.get(a) or not self.areas.get(b) or self.nodes[b][1] != "paid_gate_landing":
                raise ValueError(f"Gate must point toward its paid landing: {a} → {b}")
        elif self.areas.get(a) and self.areas.get(b) and self.areas[a] != self.areas[b]:
            raise ValueError(f"Non-gate edge across distinct documented fare areas: {a} → {b}")
        elif (self.nodes[a][1] in ("portal", "public_concourse", "unpaid_landing") and self.areas.get(b)
              or self.nodes[b][1] in ("portal", "public_concourse", "unpaid_landing") and self.areas.get(a)):
            raise ValueError(f"Non-gate edge joins paid space to public space: {a} → {b}")

        for start, end, event in [(a, b, "enter" if enter else None), (b, a, "exit" if enter else None)]:
            if travel == "forward" and start != a or travel == "reverse" and start != b:
                continue
            if mode == "public_walk" and (not self.portal_records[start]["exit"]
                                          or not self.portal_records[end]["entry"]):
                continue
            key = "edge." + digest(json.dumps([record["id"], start, end, mode]))[:24]
            self.edges.append({
                "id": key, "record": record["id"], "from": start, "to": end, "mode": mode,
                "gateEvent": event, "fareArea": self.areas[b] if enter else None,
                "stepFree": step_free, "distanceM": distance, "timeS": time, "status": status,
                "evidence": evidence,
            })
            # V1 cannot encode an exit-only boundary while keeping the paid landing last.
            if status == "observed" and travel != "reverse" and mode != "public_walk":
                meters = distance["value"] if distance and distance["kind"] == "measured" else None
                row = [a, b, mode, travel, fare, meters, evidence]
                if row not in record["edges"]:
                    record["edges"].append(row)

    def board(self, record, stop, direction, platform, evidence, track=None):
        key = stop + ".face-" + direction
        self.node(record, key, "boarding_face", stop, evidence, self.areas.get(platform))
        self.edge(record, key, platform, "platform_access", "both", "none", evidence,
                  step_free=True)
        self.boardings[stop + direction] = {"id": key, "parent": stop, "physicalPlatform": platform,
                                            "fareArea": self.areas.get(platform), "track": track,
                                            "direction": direction, "evidence": evidence}
        record["faces"].append([platform, track["id"] if track else None, direction, evidence])

    def approach(self, record, stop, portal, destination, evidence, mode="stairs",
                 platform_elevator=False):
        p = self.portal_records[portal]
        if p["stop"] != stop or p["kind"] != {"stairs": "Stair", "elevator": "Elevator", "station_house": "Station House"}[mode]:
            raise ValueError(f"Portal inventory disagrees with reviewed approach at {portal}")
        if p["entry"] is not True and p["exit"] is not True:
            return
        travel = "both" if p["entry"] is True and p["exit"] is True else "forward" if p["entry"] is True else "reverse"
        unpaid = self.node(record, portal + ".unpaid", "unpaid_landing", stop, evidence)
        area = self.areas[destination]
        paid = self.node(record, portal + ".paid", "paid_gate_landing", stop, evidence, area)
        self.edge(record, portal, unpaid, "walk" if mode == "station_house" else mode, travel, "none",
                  evidence, step_free=mode != "stairs")
        self.edge(record, unpaid, paid, "gate", travel, "enter_at_end", evidence, step_free=True)
        access = "elevator" if platform_elevator else "walk"
        self.edge(record, paid, destination, access, travel, "none", evidence, step_free=True)

    def new_connector(self, a, b):
        key = pair_id(a, b)
        return self.connectors.setdefault(key, {
            "v": 1, "id": key, "kind": "station_public_walk" if a == b else "intercomplex",
            "nodes": [], "edges": [], "faces": [], "unknown": [],
        })


def equipment_candidates(paths, local, portal_records):
    project = Transformer.from_crs(4326, 2263, always_xy=True).transform
    by_mrn = defaultdict(list)
    for candidates in local.values():
        for item in candidates:
            by_mrn[normalize_mrn(item["stationId"])].append(item["id"])
    portals = defaultdict(list)
    for p in portal_records.values():
        portals[(p["stop"], p["kind"])].append((p["id"], project(*p["lonLat"])))

    fields = [
        "Street Access", "ADA Compliant", "Elevator Direction Serviced", "Elevator Order",
        "Elevator Number of Landings", "Elevator Mezzanine 1 Access", "Elevator Mezzanine 2 Access",
        "Elevator Platform Access", "Redundant Elevator", "Redundant Elevator Street Access",
        "Redundant Elevator Mezzanine Access", "Redundant Elevator Access Between Mezzanines",
        "Redundant Elevator Platform Access", "Notes", "Alternative Route",
    ]
    assets = []
    for number, row in enumerate(read_csv(paths["equipment"]), start=2):
        mrn, code, kind = (row[key] for key in ("Station MRN", "Equipment Code", "Elevator or Escalator"))
        matches = sorted(set(by_mrn.get(normalize_mrn(mrn), []))) if normalize_mrn(mrn) else []
        stop = matches[0] if len(matches) == 1 else None
        source = f"equipment#{code}:row{number}"
        item = {"id": code, "stop": stop, "stationId": normalize_mrn(mrn), "stationIdRaw": mrn, "kind": kind, "evidence": source,
                "serviceStatus": row["Service Status Code"], "joinCandidates": matches,
                "flags": {key: row[key] or None for key in fields}}
        if row["Street Access"] == "YES" and row["Service Status Code"] == "IFIS":
            candidates = []
            if row["Georeference"] and stop:
                shape = from_wkt(row["Georeference"])
                if not shape.is_empty and shape.geom_type == "Point":
                    point = project(*shape.coords[0][:2])
                    candidates = sorted((dist(point, pt) * US_FOOT_M, key) for key, pt in portals[(stop, kind)])
            best = candidates[0][0] if candidates else None
            margin = candidates[1][0] - best if len(candidates) > 1 else None
            status = ("unmatched" if best is None or best > 15 else
                      "ambiguous" if margin is not None and margin < 5 else "candidate")
            item["portalMatch"] = {"status": status, "portal": candidates[0][1] if status == "candidate" else None,
                                   "candidates": [[key, round(meters, 2)] for meters, key in candidates[:3]],
                                   "marginM": round(margin, 2) if margin is not None else None}
        assets.append(item)
    return assets


def import_grand(topology, data, record, source_index, assets):
    reference = pilot.HERE / "reference.json"
    try:
        result = pilot.run(data, None, json.loads(reference.read_text()), baseline=record)
    except (ValueError, StopIteration) as exc:
        topology.claims.append({"id": "L12:pilot-input", "status": "conflicting", "kind": "pilot_inputs",
                                "evidence": ["grandReview"], "reason": str(exc)})
        return {}
    graph = result["station"]
    record["unknown"] = graph["unknown"]
    source_index.update({f"grand:{name}": dict(value, version="Grand St reviewed reference snapshot")
                         for name, value in result["sources"].items()})
    groups = {p: "L12.fare-" + a["direction"] for p, a in result["approaches"].items()}
    refs = ["grand:" + key for key in result["evidence"]["grand-st#fare-approach"]]
    for face, track, direction, _ in graph["faces"]:
        fare = "L12.fare-" + direction
        topology.node(record, face, "platform", "L12", ["grand:layout"], fare)
        topology.board(record, "L12", direction, face, ["grand:gtfs-ids", "grand:mta-access"],
                       {"id": track, "status": "inferred", "evidence": ["grand:tracks", "grand:equipment"]})
    for portal, a in sorted(result["approaches"].items()):
        topology.approach(record, "L12", portal, "L12.platform-" + a["direction"], refs + ["portals#" + portal],
                          mode="elevator" if a["mode"] == "Elevator" else "stairs")
    topology.reversal_review["L12"] = {"fare": "separate", "evidence": refs}
    topology.claims.append({"id": "L12:separate", "status": "observed", "kind": "fare_topology",
                            "evidence": refs, "fareAreasByPortal": groups})
    topology.claims.append({"id": "L12:trackfit", "status": "inferred", "kind": "track_assignment",
                            "approaches": result["approaches"], "equipmentMatches": result["equipmentMatches"],
                            "evidence": ["grand:tracks", "grand:equipment", "grand:portals"]})
    # The pilot's walk is a regression stub. Publish a path only when the two
    # directional equipment guides independently name the opposite elevator.
    grand_assets = {asset["id"]: asset for asset in assets if asset["stop"] == "L12"
                    and asset["serviceStatus"] == "IFIS"}
    guides = [grand_assets[code] for code in ("EL785", "EL786")]
    if all("cross" in (asset["flags"]["Alternative Route"] or "").lower()
           and "bushwick" in (asset["flags"]["Alternative Route"] or "").lower()
           and other["id"] in (asset["flags"]["Alternative Route"] or "")
           for asset, other in (guides, guides[::-1])):
        a, b = (result["equipmentMatches"][asset["id"]]["portal"] for asset in guides)
        refs = ["grand:mta-access", "grand:mta-neighborhood-map", *(asset["evidence"] for asset in guides)]
        connector = topology.new_connector("L12", "L12")
        topology.edge(connector, a, b, "public_walk", "both", "none", refs)
        record["unknown"] = [item for item in record["unknown"] if item[1] != "opposite_direction_street_walk"]
        record["unknown"].append(["L12", "opposite_direction_street_walk_time", "unmeasured"])
        topology.claims.append({"id": "L12:public-crossing", "status": "observed", "kind": "public_walk",
                                "evidence": refs})
    return result["checks"]


def source_ref(refs, stop, prefix="mta-l"):
    return [*refs, f"{prefix}:{stop}"] if stop.startswith("L") else list(refs)


def compile_layouts(topology, review, local, assets, source_index, data):
    def single(stop):
        options = local.get(stop, [])
        return options[0] if len(options) == 1 else None

    expected = {stop: (mrn, kind) for stop, mrn, kind in review["canarsie"]}
    expected.update({stop: (claim["stationId"], claim["layout"]) for stop, claim in review["reviewed"].items()
                     if stop not in expected})
    for stop, (mrn, kind) in expected.items():
        row = single(stop)
        if row is None or row["stationId"] != mrn:
            topology.claims.append({"id": stop + ":layout", "status": "conflicting",
                                    "kind": "local_station_join", "evidence": [f"stations#{mrn}"]})
            continue
        source_index[f"w32808:{mrn}"] = dict(source_index["w32808"], locator=f"Table 1, MR {mrn}")
        if stop.startswith("L"):
            source_index[f"mta-l:{stop}"] = dict(source_index["mta-l"], locator=f"Weekday station table, {row['name']}")
        approved = review["reviewed"].get(stop, {})
        refs = source_ref([f"w32808:{mrn}", *approved.get("evidence", [])], stop)
        topology.layouts[stop] = kind
        if stop in review["conflicts"]:
            conflict = review["conflicts"][stop]
            topology.claims.append(dict(conflict, id=stop + ":layout-conflict", status="conflicting",
                                        kind="platform_layout", resolved=kind is not None))
        if not kind:
            continue
        topology.claims.append({"id": stop + ":layout", "status": "observed", "kind": "platform_layout",
                                "value": kind, "evidence": refs})
        record = topology.records[row["complexId"]]
        if stop == "L12":
            continue
        fare = approved.get("fare", "island" if kind == "island" else None)
        fare_area = "629.fare-transfer" if stop in ("L10", "G29") else stop + ".fare"
        if fare == "island":
            platform = topology.node(record, stop + ".platform", "platform", stop, refs, fare_area)
        if fare == "crossover":
            mezz = topology.node(record, stop + ".paid-mezz", "paid_mezzanine", stop, refs, fare_area)
        for direction in ("N", "S"):
            if kind == "side":
                platform = topology.node(record, stop + ".platform-" + direction, "platform", stop, refs,
                                         fare_area + "-" + direction if fare == "separate" else fare_area if fare else None,
                                         level=({"N": 0, "S": 1}[direction] if stop == "L20" else None))
            topology.board(record, stop, direction, platform, refs)
            if fare == "crossover":
                mode = approved.get("modes", {}).get(direction, "stairs")
                step_free = (True if direction in approved.get("stepFree", []) else
                             False if mode == "stairs" or stop == "L10" else None)
                topology.edge(record, platform, mezz, mode, "both", "none", refs, step_free=step_free)
        resolved = ("platform_faces", "paid_connectivity") if fare else ("platform_faces",)
        record["unknown"] = [item for item in record["unknown"] if item[0] != stop or item[1] not in resolved]
        if fare:
            topology.reversal_review[stop] = {"fare": fare, "evidence": refs}
            topology.claims.append({"id": stop + ":fare", "status": "observed", "kind": "fare_topology",
                                    "value": fare, "evidence": refs})

    checks = {}
    grand = single("L12")
    if grand and topology.layouts.get("L12"):
        checks = import_grand(topology, data, topology.records[grand["complexId"]], source_index, assets)

    for stop, modes in review["approaches"].items():
        if stop not in topology.reversal_review:
            continue
        record = topology.records[single(stop)["complexId"]]
        for mode, portal_ids in modes.items():
            for portal in portal_ids:
                if portal not in topology.portal_records:
                    topology.claims.append({"id": portal + ":missing", "stop": stop,
                                            "status": "conflicting", "kind": "portal_join",
                                            "evidence": topology.reversal_review[stop]["evidence"]})
                    continue
                refs = [*topology.reversal_review[stop]["evidence"], "portals#" + portal]
                topology.approach(record, stop, portal, stop + ".paid-mezz", refs, mode=mode)

    bedford = single("L08")
    chain = {a["id"]: a for a in assets if a["stop"] == "L08" and a["serviceStatus"] == "IFIS"}
    street, inside = chain.get("EL359", {}), chain.get("EL358", {})
    if bedford and "L08" in topology.reversal_review:
        refs = topology.reversal_review["L08"]["evidence"]
        if (street.get("portalMatch", {}).get("portal") == "L08.p5f9b237546fa"
                and street["flags"]["Elevator Mezzanine 1 Access"] == "+"
                and inside.get("flags", {}).get("Elevator Platform Access") == "+"
                and inside["flags"]["Elevator Mezzanine 1 Access"] == "+"
                and all(a["flags"]["Elevator Direction Serviced"] == "Both" for a in (street, inside))):
            record = topology.records[bedford["complexId"]]
            topology.approach(record, "L08", "L08.p5f9b237546fa", "L08.platform",
                              [*refs, street["evidence"], inside["evidence"], "portals#L08.p5f9b237546fa"],
                              mode="elevator", platform_elevator=True)
        else:
            topology.claims.append({"id": "L08:elevator-chain", "status": "conflicting",
                                    "kind": "portal_join", "evidence": refs})
    if {"L10", "G29"} <= topology.reversal_review.keys():
        record = topology.records[single("L10")["complexId"]]
        if record["id"] == single("G29")["complexId"]:
            refs = ["metro-layout", "metro-open", "w32808:285"]
            topology.edge(record, "L10.paid-mezz", "G29.platform", "stairs", "both", "none", refs, step_free=False)
            topology.connection_reviews[pair_id("L10", "G29")] = {"fare": "in_fare", "evidence": refs,
                                                                "nodes": ["L10.paid-mezz", "G29.platform"]}
    return checks


def compile_penn(topology, records, path, source_index):
    packet = read_packet(path, records)
    selected = {"A28p": ["a"], "128p": ["c"], "w33": ["b", "d", "e"], "paid": [], "meters": []}
    validate_answers(selected, packet)
    raw_records = {key: dict(records[key], edges=[], faces=[], nodes=[], unknown=[]) for key in ("164", "318")}
    raw_connectors, index = apply_packets(raw_records, [packet], {packet["id"]: selected})
    source_index.update({ref: dict(item, version="2021 Empire Station DEIS" if ref != "penn:e" else "September 6, 2022")
                         for ref, item in index.items()})
    connector = topology.new_connector("A28", "128")
    by_id = {item[0]: item for raw in (*raw_records.values(), *raw_connectors.values())
             for item in raw["nodes"]}
    for raw, target in [(raw_records["164"], records["164"]), (raw_records["318"], records["318"]),
                        (raw_connectors["A28~128"], connector)]:
        for node, kind, stop, _, _, (_, refs) in raw["nodes"]:
            topology.node(target, node, kind, stop, refs, stop + ".fare" if stop else None)
        for a, b, mode, travel, fare, _, (_, refs) in raw["edges"]:
            topology.edge(target, a, b, mode, travel, fare, refs,
                          step_free=False if mode == "stairs" else None)
    for stop, gate, refs in (("A28", "N067", ["penn:b", "penn-eis"]), ("128", "R138", ["penn:d", "penn-eis"])):
        assert stop + ".mezz" in by_id and stop + "." + gate in by_id
        topology.edge(connector, stop + "." + gate, stop + ".mezz", "walk", "both", "none", refs)
    refs = ["penn:b", "penn:d", "penn:e", "penn-eis"]
    topology.connection_reviews[pair_id("A28", "128")] = {"fare": "out_of_fare", "evidence": refs,
                                                         "nodes": ["A28.SL", "128.X"]}
    topology.claims.extend(
        {"id": "penn:" + kind, "status": status, "kind": kind, "evidence": refs}
        for kind, status in (("public_concourse", "observed"), ("walk_time_and_distance", "unknown"),
                             ("reentry_eligibility_and_price", "unknown"), ("scheduled_platform_assignment", "unknown"))
    )


def add_reviewed_walks(topology, walks, source_index, scope):
    contradictions = {pair_id(item["from"], item["to"]) for item in walks if item["status"] == "conflicting"}
    for item in walks:
        a, b = item["from"], item["to"]
        if a not in topology.portal_records or b not in topology.portal_records:
            raise ValueError(f"Reviewed walk uses unknown portal: {a} → {b}")
        start, end = topology.portal_records[a]["stop"], topology.portal_records[b]["stop"]
        if not scope.intersection((start, end)):
            continue
        evidence = item["evidence"]
        status = item["status"]
        if status not in ("observed", "inferred", "unknown", "conflicting"):
            raise ValueError(f"Invalid evidence status {status}")
        if not evidence or not all(ref in source_index for ref in evidence):
            raise ValueError("A reviewed walk needs traceable evidence")
        if status in ("unknown", "conflicting") or pair_id(a, b) in contradictions:
            topology.claims.append(dict(item, id=pair_id(a, b) + ":" + status, stop=start, kind="public_walk"))
            continue
        if item.get("stepFree") is not None and type(item["stepFree"]) is not bool:
            raise ValueError("stepFree must be true, false or null")
        connector = topology.new_connector(start, end)
        topology.edge(connector, a, b, "public_walk", item["travel"], "none", evidence,
                      step_free=item.get("stepFree"), distance=item.get("distanceM"),
                      time=item.get("timeS"), status=status)
