"""Export verified, digest-matched station proposals for the static web app."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import shutil

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "station_benchmark"))
sys.path.insert(0, str(ROOT / "station_harness"))
from proposals import selected_proposals  # noqa: E402


def load(path):
    return json.loads(path.read_text())


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")


def export(out):
    proposals, skipped = selected_proposals(ROOT)
    entries = {}
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        staging = Path(tmp) / "data"
        stations = staging / "stations"
        stations.mkdir(parents=True)
        for complex_id, (batch, evidence, prediction, _, digest) in proposals.items():
            parents = evidence["parents"]
            name = " / ".join(dict.fromkeys(p["name"] for p in parents))
            routes = sorted({r for p in parents for r in p["daytimeRoutes"]})
            item = dict(id=complex_id, name=name, routes=routes, batch=batch,
                        platforms=sum(n["kind"] == "platform" for n in prediction["nodes"]))
            write(stations / f"{complex_id}.json", dict(station=item, prediction=prediction,
                  evidence=evidence, predictionHash=digest))
            entries[complex_id] = item
        if not entries:
            raise SystemExit("No valid matching station bundles; regenerate outputs/benchmark before exporting.")
        write(staging / "index.json", sorted(entries.values(), key=lambda x: (x["name"].casefold(), x["id"])))
        if out.exists():
            # Only replace generated files, after the new index is complete.
            shutil.rmtree(out)
        shutil.move(str(staging), str(out))
    print(f"Exported {len(entries)} complexes to {out.relative_to(ROOT)}; skipped {len(skipped)} proposals.")
    for item in skipped[:15]:
        print(f"  {item}", file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    target = ROOT / "web/public/data"
    target.parent.mkdir(parents=True, exist_ok=True)
    export(target)
