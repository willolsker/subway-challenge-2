"""Read the frozen equipment-worker snapshot without rerunning or modifying it.

The old prompt fingerprint is reproduced only to check that historical
notes-only proposals still correspond to the current source record.
They are never published as topology.
"""
import json
from artifacts import compact, digest

STAGE = "legacy_equipment_notes"
READY = "equipment_proposals_ready"
EMPTY = "equipment_inference_empty"
NO_EQUIPMENT = "no_equipment_evidence"
PENDING = "pending_inference"
FAILED = "inference_failed"
BLOCKED = "inference_blocked"
COMPLETE = {READY, EMPTY}


def equipment_job(record, model, thinking, system, agent):
    notes = [[row[1], row[2]] for row in record["equipment"]]
    payload = compact({"complex": record["id"], "stops": [s["name"] for s in record["stops"]],
                       "equipment": notes})
    return {"id": record["id"], "notes": notes, "payload": payload,
            "key": digest(compact([model, thinking, system, agent, payload]))}


def validate_proposals(result, notes):
    codes = {row[0] for row in notes}
    if not isinstance(result, list):
        raise ValueError("expected a JSON array")
    for item in result:
        if (not isinstance(item, dict) or set(item) != {"source", "from", "to", "mode", "claim"}
                or any(not isinstance(v, str) or not v.strip() for v in item.values())):
            raise ValueError("invalid proposal fields")
        if item["source"] not in codes or item["mode"] != (
                "elevator" if item["source"].startswith("EL") else
                "escalator" if item["source"].startswith("ES") else None):
            raise ValueError("invalid equipment reference or mode")
    return result


def status_record(job, status, *, proposals=None, error=None):
    return {"v": 2, "id": job["id"], "stage": STAGE, "key": job["key"],
            "status": status, "equipmentNotes": len(job["notes"]),
            "promptBytes": len(job["payload"].encode()), "proposalsAreVerified": False,
            "proposals": proposals if proposals is not None else [],
            **({"error": error} if error is not None else {})}


def summarize(status):
    return {k: status[k] for k in ("stage", "key", "status", "equipmentNotes", "promptBytes",
                                    "proposalsAreVerified")} | {"proposalCount": len(status["proposals"])}


def load_historical_equipment(root, records):
    """Inspect historical v2 results; never migrate, restore, or rewrite them."""
    config = json.loads((root / "equipment-cache-config.json").read_text())
    system = (root / "station-system.md").read_text()
    agent = (root / "station-agent.yaml").read_text()
    statuses = {}
    for key, record in records.items():
        job = equipment_job(record, config["model"], config["thinking"], system, agent)
        path = root / "station-results" / (key + ".json")
        if not path.exists():
            continue
        try:
            previous = json.loads(path.read_text())
            if (previous["v"] != 2 or previous["id"] != key or previous["stage"] != STAGE
                    or previous["key"] != job["key"] or previous["proposalsAreVerified"] is not False):
                raise ValueError("historical fingerprint or schema mismatch")
            status = previous["status"]
            proposals = validate_proposals(previous["proposals"], job["notes"])
            if (status not in {READY, EMPTY, NO_EQUIPMENT, PENDING, FAILED, BLOCKED}
                    or bool(proposals) != (status == READY)
                    or (status == NO_EQUIPMENT) != (not job["notes"])):
                raise ValueError("inconsistent historical result")
            statuses[key] = status_record(job, status, proposals=proposals)
        except (KeyError, ValueError, TypeError, AttributeError):
            # Do not silently reuse stale proposals or mutate the original.
            statuses[key] = status_record(job, "historical_snapshot_mismatch")
    return statuses


def unchecked_equipment(record):
    """Do not report a cached run's status unless a cache was actually checked."""
    return {"stage": STAGE, "status": "not_checked" if record["equipment"] else NO_EQUIPMENT,
            "equipmentNotes": len(record["equipment"]), "proposalCount": None,
            "proposalsAreVerified": False}
