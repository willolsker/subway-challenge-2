"""Current legacy equipment-extraction status and non-destructive cache migration.

A station's equipment-worker state is never a statement about its topology.
The legacy prompt fingerprint is retained so matching historical proposals can
be reused without a new model call.
"""
import hashlib
import json
from collections import Counter
from pathlib import Path

from artifacts import compact, digest, jsonl, write_bytes, write_text

HERE = Path(__file__).resolve().parent
STAGE = "legacy_equipment_notes"
READY = "equipment_proposals_ready"
EMPTY = "equipment_inference_empty"
NO_EQUIPMENT = "no_equipment_evidence"
PENDING = "pending_inference"
FAILED = "inference_failed"
BLOCKED = "inference_blocked"
COMPLETE = {READY, EMPTY}
RETRYABLE = {PENDING, FAILED}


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


class EquipmentCache:
    def __init__(self, root, model, thinking, max_prompt_bytes):
        self.root = Path(root)
        self.directory = self.root / "station-results"
        self.archive_directory = self.root / "station-results-archive"
        self.max_prompt_bytes = max_prompt_bytes
        self.model = model
        self.thinking = thinking
        self.system = (HERE / "station-system.md").read_text(encoding="utf-8")
        self.agent = (HERE / "station-agent.yaml").read_text(encoding="utf-8")
        self.stats = Counter()

    @classmethod
    def configured(cls, root, default_model, *, model=None, thinking=None, max_prompt_bytes=None):
        """Reuse the last equipment-worker setup independently of packet workers."""
        path = Path(root) / "equipment-cache-config.json"
        saved = json.loads(path.read_text()) if path.exists() else {}
        chosen = model or saved.get("model", default_model)
        think = (thinking if thinking is not None else
                 saved.get("thinking", chosen == default_model) if chosen == saved.get("model")
                 else chosen == default_model)
        size = max_prompt_bytes if max_prompt_bytes is not None else saved.get("maxPromptBytes", 12000)
        return cls(root, chosen, think, size)

    def job(self, record):
        return equipment_job(record, self.model, self.thinking, self.system, self.agent)

    def path(self, job):
        return self.directory / (job["id"] + ".json")

    def archive(self, job, raw):
        # Exact bytes, including malformed or failed records, are preserved.
        # Content addressing makes subsequent refreshes idempotent.
        path = self.archive_directory / job["id"] / (hashlib.sha256(raw).hexdigest() + ".json")
        if not path.exists():
            write_bytes(path, raw)
            self.stats["archived"] += 1
        elif path.read_bytes() != raw:
            raise ValueError("archive checksum collision")
        return path

    @staticmethod
    def read(raw):
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError):
            return None
        return result if isinstance(result, dict) else None

    @staticmethod
    def current(job, previous):
        """Upgrade and validate either a legacy or current matching record."""
        if not previous or previous.get("id") != job["id"] or previous.get("key") != job["key"]:
            return None
        if previous.get("stage", STAGE) != STAGE:
            return None
        status = previous.get("status")
        if status in COMPLETE | {"completed"}:
            if not job["notes"]:
                return None
            try:
                result = validate_proposals(previous.get("proposals"), job["notes"])
            except ValueError:
                return None
            return status_record(job, READY if result else EMPTY, proposals=result)
        if status in (NO_EQUIPMENT, "no_evidence") and not job["notes"] and previous.get("proposals") == []:
            return status_record(job, NO_EQUIPMENT)
        if status in (FAILED, "error") and job["notes"] and isinstance(previous.get("error"), str):
            if previous["error"] == "prompt exceeds --max-prompt-bytes":
                return status_record(job, BLOCKED, error=previous["error"])
            return status_record(job, FAILED, error=previous["error"])
        if status in (PENDING, BLOCKED) and job["notes"]:
            return status_record(job, PENDING)
        return None

    def restore(self, job):
        """Recover a compatible successful result from an older configuration."""
        for path in sorted((self.archive_directory / job["id"]).glob("*.json")):
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != path.stem:
                continue
            result = self.current(job, self.read(raw))
            if result and result["status"] in COMPLETE:
                self.stats["restored"] += 1
                return result
        return None

    def save(self, job, result, *, archive_previous=False):
        path = self.path(job)
        data = (compact(result) + "\n").encode()
        if path.exists():
            raw = path.read_bytes()
            if raw == data:
                return
            if archive_previous:
                self.archive(job, raw)
        write_bytes(path, data)

    def refresh(self, job):
        path = self.path(job)
        raw = path.read_bytes() if path.exists() else None
        current = self.current(job, self.read(raw)) if raw is not None else None
        if raw is not None and current is None:
            self.archive(job, raw)
            self.stats["stale"] += 1
        if not job["notes"]:
            result = status_record(job, NO_EQUIPMENT)
        elif current and current["status"] in COMPLETE:
            result = current
        else:
            result = self.restore(job)
            if result is None:
                if len(job["payload"].encode()) > self.max_prompt_bytes:
                    result = status_record(job, BLOCKED, error="prompt exceeds --max-prompt-bytes")
                elif current and current["status"] == FAILED:
                    result = current
                else:
                    result = status_record(job, PENDING)
        self.save(job, result)
        return result

    def refresh_all(self, records):
        statuses, jobs = {}, {}
        for key, record in sorted(records.items()):
            job = self.job(record)
            statuses[key] = self.refresh(job)
            if statuses[key]["status"] in RETRYABLE:
                jobs[key] = job
        # Archive generated active files for complexes absent from the current
        # complete source inventory, not unrelated files in the directory.
        for path in sorted(self.directory.glob("*.json")):
            if path.stem in records:
                continue
            raw = path.read_bytes()
            previous = self.read(raw)
            if previous and previous.get("id") == path.stem and isinstance(previous.get("key"), str):
                self.archive({"id": path.stem}, raw)
                path.unlink()
                self.stats["removed_complex"] += 1
        self.write_index(statuses)
        write_text(self.root / "equipment-cache-config.json",
                   compact({"v": 1, "model": self.model, "thinking": self.thinking,
                            "maxPromptBytes": self.max_prompt_bytes}) + "\n")
        return statuses, jobs

    def write_index(self, statuses):
        jsonl(self.root / "equipment-status.jsonl",
              ({"id": key, **summarize(statuses[key])} for key in sorted(statuses)))


def unchecked_equipment(record):
    """Do not report a cached run's status unless a cache was actually checked."""
    return {"stage": STAGE, "status": "not_checked" if record["equipment"] else NO_EQUIPMENT,
            "equipmentNotes": len(record["equipment"]), "proposalCount": None,
            "proposalsAreVerified": False}
