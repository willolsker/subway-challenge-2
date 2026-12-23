"""Compile the offline NYC Subway Challenge station graph and coverage report."""
import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from compile import compile_stations, portal_fields, read_csv
from coverage import audit, nearby
from harness import compact, jsonl, positive, read_packet, run_packets, write_text, MODEL
from topology import Topology, add_reviewed_walks, compile_layouts, compile_penn, equipment_candidates
from service import dated_service, fallback
from reconstruction import annotate_reconstruction, reconstruction_metrics, transfer_reconstruction
from inventory import build_inventory, inventory_summary
from station_status import EquipmentCache
from resolution import build_packets
from resolve import refresh_resolution

HERE = Path(__file__).resolve().parent


def file_fingerprint(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(256 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def fingerprint(path):
    if not path.is_dir():
        return {"name": path.name, "sha256": file_fingerprint(path)}
    # FileGDB lock files depend on open readers and carry no track data.
    files = [[p.relative_to(path).as_posix(), file_fingerprint(p)]
             for p in sorted(path.rglob("*")) if p.is_file() and not p.name.endswith(".lock")]
    return {"name": path.name, "sha256": hashlib.sha256(compact(files).encode()).hexdigest(), "files": files}


def json_file(path, value):
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def station_and_portal_index(records, paths):
    mrns = defaultdict(list)
    for line, row in enumerate(read_csv(paths["stations"]), 2):
        mrns[row["Station ID"]].append((line, row))
    row_numbers = defaultdict(list)
    for number, row in enumerate(read_csv(paths["portals"]), 2):
        key, *_ = portal_fields(row["GTFS Stop ID"], row)
        row_numbers[key].append(number)
    local, portals = defaultdict(list), {}
    for complex_id, record in records.items():
        coords = {node[0]: node[4] for node in record["nodes"]}
        for stop in record["stops"]:
            line, row = next((line, row) for line, row in mrns[stop["stationId"]]
                             if row["GTFS Stop ID"] == stop["id"] and row["Complex ID"] == complex_id)
            stop.update(complexId=complex_id, division=row["Division"],
                        localDirectionLabels={"N": row["North Direction Label"], "S": row["South Direction Label"]},
                        evidence=f"stations#{stop['stationId']}:row{line}")
            local[stop["id"]].append(stop)
            for key, kind, entry, exit_ in stop.get("portals", []):
                portals[key] = {"id": key, "stop": stop["id"], "kind": kind, "entry": entry,
                                "exit": exit_, "lonLat": coords[key], "evidence": "portals#" + key, "rows": row_numbers[key]}
    return local, portals


def model_pass(args, records):
    # Legacy success cache uses model, prompt, thinking and agent settings. The
    # coverage path uses its own destination and never promotes worker answers.
    if not args.model_packets:
        return
    packets = [read_packet(path, records) for path in sorted(args.model_packets.glob("*.json"))]
    if not packets or len({item["id"] for item in packets}) != len(packets):
        raise ValueError("Model packet directory needs packets with unique IDs")
    if len(packets) > args.max_calls:
        print(f"Reviewing up to {args.max_calls} uncached items; {len(packets)} packets available.", file=sys.stderr)
    args.packet = None
    args.thinking = args.model == MODEL if args.thinking is None else args.thinking
    budget = args.max_calls
    receipts = []
    for packet in packets:
        attempt = 0
        args.cache_context = "coverage-model-v1"
        args.max_calls = min(1, budget)
        args.run = budget > 0
        while True:
            answers, result = run_packets([packet], args)
            receipt = result[0]
            if receipt["status"] in ("kimi", "error"):
                budget -= 1
            attempt += 1
            receipts.append(dict(receipt, attempt=attempt))
            if receipt["status"] != "error" or attempt > args.retries or budget <= 0:
                break
        if answers:
            json_file(args.out / "model-proposals" / (hashlib.sha256(packet["id"].encode()).hexdigest() + ".json"),
                      {"packet": packet["id"], "packetSha256": hashlib.sha256(compact(packet).encode()).hexdigest(),
                       "status": "requires_review", "answers": answers[packet["id"]]})
        print(f"Model review {len({item['packet'] for item in receipts})}/{len(packets)} "
              f"– {packet['id']}: {receipt['status']}", file=sys.stderr)
    jsonl(args.out / "model-runs.jsonl", receipts)


def run(args):
    print("Compiling local stations, entrances and track clips…", file=sys.stderr, flush=True)
    spatial = {}
    records, paths = compile_stations(args.data, spatial_candidates=spatial, progress=lambda count, total, stop: (
        print(f"Spatial inventory {count}/{total}", file=sys.stderr, flush=True)
        if count == total or count % 100 == 0 else None))
    baseline = {"complexes": len(records), "constituentStops": sum(len(r["stops"]) for r in records.values()),
                "complexesWithEquipmentNotes": sum(bool(r["equipment"]) for r in records.values())}
    local, portals = station_and_portal_index(records, paths)
    stops = {key: rows[0] for key, rows in local.items() if len(rows) == 1
             and (args.include_sir or rows[0]["division"] != "SIR")}
    pinned = {kind: fingerprint(path) for kind, path in paths.items()}
    if args.gtfs and args.gtfs.is_file():
        pinned["gtfs"] = fingerprint(args.gtfs)
        service = dated_service(args.gtfs, args.date, local, args.route, args.include_sir, args.feed_kind)
        if service["status"] != "dated_schedule":
            original = service
            service = fallback(local, args.date, args.route, args.include_sir, args.feed_kind,
                               {"kind": original["status"], "calendarSpan": original.get("calendarSpan")})
            service["issues"].extend(original["issues"])
        else:
            associated = {item["id"] for item in service["parents"]}
            service["localScopeWithoutPublicCalls"] = sorted(
                key for key, row in stops.items() if key not in associated and
                (args.route is None or args.route in row["daytimeRoutes"]))
    else:
        service = fallback(local, args.date, args.route, args.include_sir, args.feed_kind,
                           {"kind": "dated_GTFS_archive_missing",
                            "file": args.gtfs.name if args.gtfs else None,
                            "prevents": ["dated required-stop set", "scheduled boarding direction denominator",
                                         "trip patterns, stop times and ride visitability",
                                         "dated GTFS transfers and comparison to local station inventory"]})
    selected = {item["id"] for item in service["parents"] if item["id"] in stops and item["stationId"]}

    review_path = HERE / "reviews" / "layouts.json"
    review = json.loads(review_path.read_text())
    pinned["layouts"] = fingerprint(review_path)
    source_index = review["sources"]
    source_index["grandReview"] = {"path": "pilots/grand_st/reference.json", "version": "reviewed fixture",
                                   "locator": "Approach inventory, notices and references"}
    assets = equipment_candidates(paths, local, portals)
    topology = Topology(records, portals)
    grand_checks = compile_layouts(topology, review, local, assets, source_index, args.data)
    if selected.intersection(("A28", "128")):
        penn_path = HERE / "evidence" / "penn.json"
        compile_penn(topology, records, penn_path, source_index)
        pinned["pennPacket"] = fingerprint(penn_path)
    pinned["grandReview"] = fingerprint(HERE / "pilots" / "grand_st" / "reference.json")
    walk_items = []
    for path in args.walks:
        item = json.loads(path.read_text())
        if item["v"] != 1:
            raise ValueError(f"Unsupported reviewed walk schema: {path.name}")
        for key, source in item["sources"].items():
            if (key in source_index or not source.get("locator") or not source.get("version")
                    or not (source.get("url") or source.get("path"))):
                raise ValueError(f"Invalid or duplicate source: {key}")
            source_index[key] = source
        walk_items.extend(item["walks"])
    add_reviewed_walks(topology, walk_items, source_index, selected)
    pinned["reviewedWalks"] = [fingerprint(path) for path in args.walks]
    pinned["compiler"] = {path.name: fingerprint(path) for path in sorted(HERE.glob("*.py"))}
    pinned["compiler"]["grandPilot"] = fingerprint(HERE / "pilots" / "grand_st" / "pilot.py")

    near = nearby(portals, stops, selected, args.nearby_meters)
    metrics, gaps, reversals, relationships, checks, endpoint_status = audit(
        topology, service, stops, selected, near, review["publicReviews"])
    context = {stop for relation in relationships if relation["status"] == "observed"
               or "targeted_public_review" in relation["basis"] for stop in relation["stops"]}
    context.update(topology.nodes[edge[end]][2] for edge in topology.edges if edge["mode"] == "public_walk"
                   for end in ("from", "to"))
    if service["status"] == "dated_schedule":
        service["localScopeWithoutPublicCalls"] = [
            {"id": stop, "stationId": stops[stop]["stationId"], "reason": "No public call in selected dated feed; closure or rule exception unverified"}
            for stop in service["localScopeWithoutPublicCalls"]]
    elif args.route in (None, "L"):
        line = [stop for stop, _, _ in review["canarsie"]]
        service["normalServiceReference"] = {"route": "L", "stopOrderTowardCanarsie": line, "evidence": ["mta-l", "l-timetable"],
                                             "represented": len(selected.intersection(line)), "listed": len(line)}

    cluster_scope = {stops[key]["complexId"] for key in selected | context if key in stops}
    kept = [records[key] for key in sorted(cluster_scope)]
    connector_rows = [row for _, row in sorted(topology.connectors.items())]
    node_ids = {node[0] for record in kept + connector_rows for node in record["nodes"]}
    edges = [edge for edge in topology.edges if {edge["from"], edge["to"]} <= node_ids]
    if len({edge["id"] for edge in edges}) != len(edges):
        raise ValueError("Duplicate transition IDs; resolve overlapping reviews")
    kept_stops = {node[2] for record in kept for node in record["nodes"]}
    kept_stops.update(stop["id"] for record in kept for stop in record["stops"])
    relevant_assets = [a for a in assets if a["stop"] in kept_stops or not a["stop"] and not args.route]
    claims = [claim for claim in topology.claims if claim.get("stop") in kept_stops
              or claim["id"].partition(":")[0] in kept_stops
              or claim["id"].startswith("penn:") and "A28" in kept_stops
              or claim["kind"] in ("portal_join", "public_walk") and not args.route]
    candidates = []
    for key in sorted(kept_stops):
        if key not in stops:
            continue
        stop = stops[key]
        if stop.get("trackCandidatesFt"):
            candidates.append({"id": key + ":track-clips", "status": "inferred", "kind": "track_geometry",
                               "evidence": ["tracks#DOS_Track_Network", "envelopes#" + stop["envelope"]],
                               "clipLengthsFt": stop["trackCandidatesFt"]})
    candidates.extend(dict(item, id=key, kind="nearby_portals") for key, item in near.items())
    for stop, options in sorted(local.items()):
        if len(options) > 1:
            gaps.append({"priority": 5, "subject": stop, "kind": "local_station_join",
                         "reason": "Ambiguous local station ID", "evidence": [row["evidence"] for row in options]})
    gaps.sort(key=lambda item: (item["priority"], item.get("straightLineLowerBoundM", 0), item["kind"], item["subject"]))
    scope = {"route": args.route, "includeSIR": args.include_sir, "unit": "unique MTA station ID (unjoined GTFS parents remain separate unresolved targets)",
             "visitRule": "a normal public train must call; a through ride counts when the train stops",
             "closureRule": "pass-through exception requires separate service-date closure evidence",
             "serviceDate": args.date.isoformat(), "feedKind": args.feed_kind,
             "nearbyPortalRadiusM": args.nearby_meters,
             "provisionalLocalScope": service["status"] != "dated_schedule"}
    reconstructions = list(annotate_reconstruction(spatial, service, assets, topology, kept_stops))
    reconstructed_transfers = list(transfer_reconstruction(reconstructions, relationships))
    statuses = None
    if getattr(args, "station_cache", None) is not None:
        cache = EquipmentCache.configured(args.station_cache, MODEL)
        statuses, _ = cache.refresh_all(records)
        print(f"Equipment status refresh: {cache.stats['stale']} stale records archived; "
              f"{cache.stats['restored']} restored.", file=sys.stderr, flush=True)
    resolution_packets = list(build_packets(reconstructions, assets, reconstructed_transfers, edges))
    resolution_receipts = refresh_resolution(resolution_packets, args.out / "topology-resolution")
    inventory = list(build_inventory(kept, reconstructions, statuses, resolution_packets, resolution_receipts))
    evidence_counts = dict(Counter(item["status"] for item in claims + candidates + relationships))
    manifest = {
        "v": 2, "scope": scope, "serviceStatus": service["status"], "baseline": baseline, "metrics": metrics,
        "denominators": {
            "directions": "Unique public GTFS stop_time boarding/alighting IDs on the service date; fallback uses N/S slots per local candidate including terminals.",
            "interchanges": "Unique constituent-stop pairs from shared complexes, non-prohibited GTFS constraints, reviewed links, and straight-line portal proximity.",
            "reversals": "One within-stop fare/reversal question per joined in-scope parent; separate fare areas count as resolved even if the outside path is unavailable.",
            "costs": "Successful directed reversal and interchange route checks, measured or explicitly bounded per transition.",
        },
        "publishedGraph": {"complexes": len(kept), "nodes": len(node_ids), "observedTransitions": sum(e["status"] == "observed" for e in edges),
                           "exploratoryTransitions": sum(e["status"] == "inferred" for e in edges),
                           "connectorRecords": len(connector_rows)},
        "deterministicReconstruction": {**reconstruction_metrics(reconstructions, selected),
                                        "transferPairs": len(reconstructed_transfers),
                                        "transferPairsWithTrackCandidates": sum(
                                            r["minimumCandidateTrackPlanSeparation"] is not None
                                            for r in reconstructed_transfers),
                                        "transferPairsWithPortalCandidates": sum(bool(r["portalPairCandidates"])
                                                                                for r in reconstructed_transfers)},
        "stationInventory": inventory_summary(inventory),
        "resolutionWork": {"packets": len(resolution_packets),
                           "questions": sum(len(p["questions"]) for p in resolution_packets)},
        "claimCounts": {status: evidence_counts.get(status, 0) for status in ("observed", "inferred", "conflicting", "unknown")},
        "gapCounts": dict(sorted(Counter(gap["kind"] for gap in gaps).items())),
        "serviceIssues": service["issues"], "grandPilotChecks": grand_checks,
        "modelCallsRequested": bool(args.model_packets),
        "optimalTimeEstablished": False,
        "topGaps": gaps[:20],
    }
    binding_rows = service["directions"] if service["status"] == "dated_schedule" else []
    graph = {"v": 2, "scope": scope, "stationRecords": "stations.jsonl", "connectorRecords": "connectors.jsonl",
             "transitionRecords": "transitions.jsonl",
             "stationInventory": "station-inventory.jsonl",
             "resolutionPackets": "resolution-packets.jsonl",
             "resolutionStatus": "topology-resolution/resolution-status.jsonl",
             "reconstructionRecords": "reconstruction.jsonl",
             "reconstructionTransferRecords": "reconstruction-transfers.jsonl",
             "boardingFaces": {key: item for key, item in sorted(topology.boardings.items()) if item["id"] in node_ids},
             "serviceBindings": {item["id"]: endpoint_status[item["id"]]["face"] for item in binding_rows},
             "fareAreas": {key: value for key, value in sorted(topology.areas.items()) if key in node_ids},
             "scenarios": {"verified": {"transitionStatus": ["observed"]},
                           "exploratory": {"transitionStatus": ["observed", "inferred"]}},
             "reversalReviews": reversals}
    print(f"Writing {len(kept)} complexes and {len(gaps)} ranked gaps…", file=sys.stderr, flush=True)
    jsonl(args.out / "stations.jsonl", kept)
    jsonl(args.out / "connectors.jsonl", connector_rows)
    jsonl(args.out / "transitions.jsonl", sorted(edges, key=lambda edge: edge["id"]))
    jsonl(args.out / "claims.jsonl", claims + candidates)
    jsonl(args.out / "equipment.jsonl", relevant_assets)
    jsonl(args.out / "station-inventory.jsonl", inventory)
    jsonl(args.out / "resolution-packets.jsonl", resolution_packets)
    jsonl(args.out / "reconstruction.jsonl", reconstructions)
    jsonl(args.out / "reconstruction-transfers.jsonl", reconstructed_transfers)
    jsonl(args.out / "relationships.jsonl", relationships)
    jsonl(args.out / "gap-queue.jsonl", gaps)
    jsonl(args.out / "route-checks.jsonl", checks)
    json_file(args.out / "graph.json", graph)
    json_file(args.out / "service.json", service)
    json_file(args.out / "sources.json", {"local": pinned, "external": source_index, "localLocators": {
        p["evidence"]: {"source": "portals", "csvRows": p["rows"]}
        for key, p in sorted(portals.items()) if key in node_ids
    }})
    json_file(args.out / "coverage.json", manifest)
    model_pass(args, records)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=HERE.parent / "data" / "raw")
    parser.add_argument("--out", type=Path, required=True, help="Use a separate directory from the legacy harness.")
    parser.add_argument("--date", type=date.fromisoformat, required=True, help="New York local service date (YYYY-MM-DD).")
    parser.add_argument("--gtfs", type=Path, help="Local MTA static GTFS ZIP for the chosen date.")
    parser.add_argument("--feed-kind", choices=("regular", "supplemented"), default="regular")
    parser.add_argument("--include-sir", action="store_true")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--route")
    scope.add_argument("--citywide", action="store_true", help="All subway routes. This is the default.")
    parser.add_argument("--nearby-meters", type=positive, default=180)
    parser.add_argument("--walks", type=Path, action="append", default=[], help="Versioned reviewed walk inputs.")
    parser.add_argument("--station-cache", type=Path, help="Refresh legacy equipment status in this cache and join it into the inventory (offline).")
    parser.add_argument("--model-packets", type=Path, help="Opt in to bounded Kimi review of existing packet-format candidates.")
    parser.add_argument("--kimi", default="kimi")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--thinking", action=argparse.BooleanOptionalAction)
    parser.add_argument("--max-calls", type=positive, default=2)
    parser.add_argument("--max-prompt-bytes", type=positive, default=12000)
    parser.add_argument("--timeout", type=positive, default=60)
    parser.add_argument("--retries", type=int, choices=(0, 1, 2), default=1)
    args = parser.parse_args()
    if args.out.resolve() == (HERE.parent / "outputs" / "stations").resolve():
        parser.error("Use a different output path to preserve the legacy harness directory")
    manifest = run(args)
    metrics = manifest["metrics"]
    represented = metrics["stopsRepresented"]
    print(f"{manifest['serviceStatus']}: {represented['numerator']}/{represented['denominator']} stops represented; "
          f"{manifest['publishedGraph']['observedTransitions']} reviewed walking/boarding transitions.")


if __name__ == "__main__":
    main()
