# Subway Challenge

A proof-of-concept NYC Subway Challenge planner. The station harness compiles physical station evidence and scheduled service; the solver searches and independently replays itineraries with explicit provisional transfer assumptions. See [the solver documentation](subway_solver/README.md) for the model, pinned results and limitations.

## Repository layout

- `station_harness/`: station and service compiler, reviewed evidence, routing, and tests.
- [Station benchmark](station_benchmark/README.md) compares blind per-complex agent reconstructions with a track-spacing baseline. Includes six replayable proposals and a separate graph validator. The [Codex batch runner](station_benchmark/README.md#codex-reconstruction-batch-unverified-hypotheses) prepares and resumes a larger independent reconstruction arm without factual verification.
- `subway_solver/`: timetable graph, search, replay, experiments, inspector, and tests.
- `data/manifest.json`: fingerprints for the existing input snapshots.
- `data/raw/`: versioned historical input snapshots, including the GTFS archive; unused amenities and unpinned downloads stay local.
- `data/inference/`: persistent model hypotheses and frozen historical inference snapshots.
- `outputs/`: ignored, regenerable graphs, runs, status indexes and inspectors.
- `examples/results/`: selected L and citywide results from the historical proof of concept.
- `examples/reconstruction/`: selected historical reconstruction fixtures.
- `docs/archive/`: dated reports and historical pilot documentation.

## Setup

From the project root, with Python 3.9+:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r station_harness/requirements.txt
```

### Restore input data

The required snapshots in `data/raw/` are versioned in Git. To reproduce the published results, use the **exact snapshots** listed in `data/manifest.json`, restoring any missing files from your backup into the following locations. The original historical GTFS ZIP was copied from `~/Downloads/gtfs_subway.zip`.

```text
data/raw/
├── MTA_Subway_Stations.csv
├── MTA_Subway_Entrances_and_Exits__2024_20261208.csv
├── MTA_Subway_and_Rail_Station_Envelopes_20261208.csv
├── MTA_Subway_Station_Amenities__Beginning_May_2026.csv  (optional, ignored)
├── export.csv
├── Subways_Track_LRS.gdb/
└── gtfs/gtfs_subway-2025.zip
```

The exact historical snapshots are not known to be publicly archived at stable URLs. The hashes document their identity but cannot restore them. Keep a backup of `data/raw/` before sharing or deleting this workspace, and confirm redistribution permissions before publishing source data. The amenities file is recorded for completeness but is ignored because it is not one of the harness's five required local inputs.

For a **new, unpinned dataset**, download the latest CSVs manually with the following commands. These are live sources and may differ from the pinned files, changing graph output or invalidating the original experiment. Run in a separate directory, review them, and replace the snapshots only when intentionally updating the baseline:

```sh
mkdir -p /tmp/subway-data-current
curl -fL 'https://data.ny.gov/api/v3/views/39hk-dx4f/export.csv' -o /tmp/subway-data-current/MTA_Subway_Stations.csv
curl -fL 'https://data.ny.gov/api/v3/views/i9wp-a4ja/export.csv' -o /tmp/subway-data-current/MTA_Subway_Entrances_and_Exits__2024_20261208.csv
curl -fL 'https://data.ny.gov/api/v3/views/94fv-bak7/export.csv' -o /tmp/subway-data-current/export.csv
curl -fL 'https://data.ny.gov/api/v3/views/vkng-7ivg/export.csv' -o /tmp/subway-data-current/MTA_Subway_and_Rail_Station_Envelopes_20261208.csv
curl -fL 'https://data.ny.gov/api/v3/views/6yjv-fk7g/export.csv' -o /tmp/subway-data-current/MTA_Subway_Station_Amenities__Beginning_May_2026.csv
```

The [MTA Track LRS catalog](https://catalog.data.gov/dataset/mta-dos-track-linear-referencing-system-lrs) is the source for a new track download; obtain the file geodatabase and place it at `data/raw/Subways_Track_LRS.gdb/`. A current track export is not guaranteed to match the historical snapshot. For a new schedule, obtain a static subway GTFS archive from the [MTA developer resources](https://www.mta.info/developers); a current feed cannot reproduce the 2025 results.

Check the CSV and GTFS hashes against the manifest with:

```sh
python3 - <<'PY'
import hashlib, json
from pathlib import Path
for name, item in json.loads(Path('data/manifest.json').read_text())['datasets'].items():
    path = Path(item['path'])
    if path.is_dir():
        print(f'{name}: directory; compare individual file hashes in manifest')
    elif not path.exists():
        print(f'{name}: MISSING {path}')
    else:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        print(f'{name}: {"OK" if digest == item["sha256"] else "DIFFERS"} ({digest})')
PY
```

The manifest also lists the original per-file hashes for the track geodatabase. A changed source is a new experimental baseline, not a reproduction of the published result.

## Run

The two active station entry points are the offline coverage compiler and the
opt-in topology resolver.

```sh
feed=data/raw/gtfs/gtfs_subway-2025.zip
city=outputs/coverage/reconstruction-citywide
cache=data/inference/topology

# Compile dated citywide geometry and prepare station reconstruction (zero model calls).
python3 -B station_harness/coverage_pipeline.py --citywide --date 2025-10-15 \
  --gtfs "$feed" --resolution-cache "$cache" --out "$city"
# Inspect existing topology status, or add --run --ids 120 --max-calls 1 for one Kimi K3.1-Pro Thinking session.
python3 -B station_harness/resolve.py "$city" --resolution-cache "$cache"

# L-line solver and offline regressions.
python3 -B station_harness/coverage_pipeline.py --date 2025-10-15 --gtfs "$feed" --route L --out outputs/solver/L/compiled
python3 -B subway_solver/run.py outputs/solver/L/compiled --out outputs/solver/L
python3 -B -m unittest discover -s subway_solver -v
python3 -B -m unittest discover -s station_harness -v
python3 -B -m unittest discover -s station_benchmark -v
```

Live Kimi sessions can run shell commands automatically. See the [worker scope and controls](station_harness/README.md#independent-kimi-reconstruction) before running them.

Supply the same `--resolution-cache` to the compiler and resolver to share
persistent hypotheses across fresh output directories. Omit it for independent,
disposable experiments. Historical equipment-worker results are frozen in
`data/inference/legacy/`; optionally add `--legacy-inference data/inference/legacy`
to the compiler to inspect matching historical results without changing them.
Neither historical notes nor model hypotheses automatically become graph edges.
See the [station harness README](station_harness/README.md) and
[solver README](subway_solver/README.md) for the schema, citywide replay and limitations.
