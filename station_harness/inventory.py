"""Station-level inventory combining independent reconstruction and inference stages."""
from collections import Counter, defaultdict
import json
from artifacts import jsonl, write_text

from historical_equipment import summarize, unchecked_equipment


def build_inventory(records, reconstructed, statuses=None, resolution_packets=None, resolution_receipts=None):
    """Return one row per complex, including distinct geometry/review/worker states."""
    by_complex = defaultdict(dict)
    for row in reconstructed:
        by_complex[row["complexId"]][row["id"]] = row
    packets = defaultdict(list)
    receipts = {r["id"]: r for r in resolution_receipts or []}
    for packet in resolution_packets or []:
        for complex_id in packet["complexIds"]:
            packets[complex_id].append({"id": packet["id"], "questions": len(packet["questions"])})
    for record in sorted(records, key=lambda r: r["id"]):
        candidates = by_complex[record["id"]]
        parents = []
        for stop in record["stops"]:
            row = candidates.get(stop["id"])
            directions = row["directionCandidates"] if row else {}
            parents.append({
                "id": stop["id"], "name": stop["name"], "stationId": stop["stationId"],
                "geometryMethod": row["geometryMethod"] if row else None,
                "trackCandidates": len(row["tracks"]) if row else 0,
                "portals": len(row["portals"]) if row else 0,
                "parallelTrackPairs": len(row["parallelTrackPairs"]) if row else 0,
                "reviewedDirections": sum(bool(d["reviewedFace"]) for d in directions.values()),
                "directionCandidates": len(directions),
                "reviewedLayout": row["reviewedLayout"] if row else None,
                "reviewedFare": row["reviewedFare"]["fare"] if row and row["reviewedFare"] else None,
                "unresolved": row["unresolved"] if row else [],
            })
        mapped = sum(bool(row["trackCandidates"]) for row in parents)
        geometry_status = ("all_parents_have_track_candidates" if mapped == len(parents) and parents else
                           "partial_track_candidates" if mapped else
                           "no_track_candidates" if candidates else "not_compiled")
        model = (summarize(statuses[record["id"]])
                 if statuses is not None and record["id"] in statuses else unchecked_equipment(record))
        model["cacheChecked"] = statuses is not None and record["id"] in statuses
        yield {
            "v": 1, "id": record["id"], "parents": parents,
            "deterministic": {"status": geometry_status, "parents": len(parents),
                              "parentsWithTrackCandidates": mapped,
                              "parentsWithEnvelope": sum(p["geometryMethod"] == "matched_envelope" for p in parents),
                              "reviewedDirections": sum(p["reviewedDirections"] for p in parents),
                              "directionCandidates": sum(p["directionCandidates"] for p in parents)},
            "equipmentInference": model,
            # Rich geometry-based inference is deliberately a different stage;
            # old notes-only proposals never mark it complete.
            "topologyResolution": topology_status(packets[record["id"]], receipts,
                                                  compiled=bool(candidates),
                                                  prepared=resolution_packets is not None),
        }


def inventory_summary(rows):
    return {
        "complexes": len(rows),
        "deterministic": dict(sorted(Counter(row["deterministic"]["status"] for row in rows).items())),
        "equipmentInference": dict(sorted(Counter(row["equipmentInference"]["status"] for row in rows).items())),
        "topologyResolution": dict(sorted(Counter(row["topologyResolution"]["status"] for row in rows).items())),
    }



def topology_status(packets, receipts, *, compiled=True, prepared=True):
    rows = []
    for p in packets:
        receipt = receipts.get(p["id"], {})
        rows.append({"id": p["id"], "questions": p["questions"],
                     "status": receipt.get("status", "pending_topology_resolution"),
                     "hypotheses": receipt.get("hypotheses")})
    counts = Counter(p["status"] for p in rows)
    if not compiled:
        status = "not_compiled"
    elif not prepared:
        status = "pending_topology_resolution"
    elif not rows:
        status = "no_generated_questions"
    elif len(counts) == 1:
        status = next(iter(counts))
    else:
        status = "mixed_resolution_status"
    return {"status": status, "packets": rows, "packetStatusCounts": dict(sorted(counts.items())),
            "publishedByEquipmentWorker": False, "publishedByTopologyWorker": False}


def refresh_resolution_inventory(compiled, receipts):
    """Update only model-stage status in the existing compiled inventory."""
    path = compiled / "station-inventory.jsonl"
    if not path.exists():
        return
    by_id = {r["id"]: r for r in receipts}
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        prior = row["topologyResolution"]
        row["topologyResolution"] = topology_status(prior["packets"], by_id,
            compiled=prior["status"] != "not_compiled")
    jsonl(path, rows)
    report = compiled / "coverage.json"
    if report.exists():
        value = json.loads(report.read_text())
        value["stationInventory"] = inventory_summary(rows)
        write_text(report, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
