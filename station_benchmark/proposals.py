"""Shared selection of digest-matched station hypotheses for consumers."""
import hashlib
import json


def load(path):
    return json.loads(path.read_text())


def selected_proposals(root):
    from model import Proposal
    evidence_root = root / "outputs/benchmark"
    prediction_root = root / "data/inference/benchmark"
    entries, skipped = {}, []
    batches = sorted(prediction_root.glob("codex-batch-*"))
    if (prediction_root / "pilot").is_dir():
        batches.insert(0, prediction_root / "pilot")
    for batch in batches:
        for path in sorted(batch.glob("*/prediction.json")):
            try:
                raw = path.read_bytes()
                prediction = json.loads(raw)
                complex_id = prediction["complex"]
                if not complex_id.isdecimal() or complex_id != path.parent.name:
                    raise ValueError("Invalid complex ID")
                candidates = [evidence_root / name / complex_id / "evidence.json"
                              for name in (batch.name, "bundles", "web-bundles")]
                evidence = next((bundle for p in candidates if p.exists()
                                 for bundle in [load(p)] if bundle["bundle"] == prediction["bundle"]), None)
                if evidence is None:
                    raise ValueError("No matching evidence bundle")
                model = Proposal(evidence, prediction)
                entries[complex_id] = (batch.name, evidence, prediction, model,
                                       hashlib.sha256(raw).hexdigest())
            except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
                skipped.append(f"{path.relative_to(root)}: {exc}")
    return entries, skipped
