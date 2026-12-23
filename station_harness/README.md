# Subway Challenge station harness

Run from the project directory with Python 3.9+ and the packages in
`station_harness/requirements.txt`. The five local inputs are read in place.

The station pipeline has three independent stages:

1. **Compile:** normalize IDs and join the local station, entrance, envelope,
   track and equipment evidence.
2. **Reconstruct:** derive deterministic geometry candidates and audit reviewed
   physical topology with the coverage compiler.
3. **Resolve:** prepare targeted geometry-based hypothesis questions, and
   optionally ask a model to resolve them. Hypotheses require review and do not
   automatically become graph transitions.

## Current workflow

```sh
feed=data/raw/gtfs/gtfs_subway-2025.zip
city=outputs/coverage/reconstruction-citywide
cache=data/inference/topology
python3 -B station_harness/coverage_pipeline.py --citywide --date 2025-10-15 \
  --gtfs "$feed" --resolution-cache "$cache" --out "$city"
python3 -B station_harness/resolve.py "$city" --resolution-cache "$cache"
```

The coverage compiler performs zero model calls. The resolver calls a model
only with explicit `--run`. Both commands accept the same persistent
`--resolution-cache` directory; without it, the generated compilation contains
an independent, disposable resolver cache. The legacy notes-only extraction
worker and excerpt-review CLI are retired. Reviewed source excerpts for Penn
and Metropolitan–Lorimer remain in `evidence/`; the Penn reviewed patch is
compiled deterministically via `reviewed_packets.py`, never from a live model.

### Historical equipment inference

The original model results, superseded records, configuration and prompt files
are frozen in `data/inference/legacy/`. They remain unverified research
artifacts. The optional compiler flag
`--legacy-inference data/inference/legacy` inspects the active v2 snapshot
against the original prompt fingerprint and current input records, without
writing to the snapshot, restoring older answers, or scheduling jobs. Matching
records retain their historical statuses. Incompatible records report
`historical_snapshot_mismatch`; missing or uninspected results report
`not_checked` (or `no_equipment_evidence` when no eligible notes exist).
Historical `pending_inference` or `inference_failed` statuses are not an
active work queue. The `station-inventory.jsonl` report distinguishes them
from deterministic reconstruction and active topology resolution.

## Station record schema

The deterministic compiler retains the original node and face tuples alongside
the authoritative directed transition graph.

- Node tuple `[id, kind, stopId, level, lonLat, evidence]`.
- Edge tuple `[from, to, mode, direction, fare, meters, evidence]`. A gate
  points toward its paid landing and has `fare=enter_at_end`. Reverse traversal
  exits. Whether a reentry is free is a separate unfinished fare-policy layer.
- Face tuple `[platform, track, direction, evidence]`.
- Unknown tuple `[subject, field, reason]`. A missing length remains `null`.
- Evidence is a local row key or `["documented", [excerpt IDs]]` for a patch
  supported by this run's source packet.

The deterministic pass includes station IDs, mapped entrances, equipment notes
and track/envelope intersections. A clipped track is a geometry candidate, so
it does not produce a boarding face. Names, divisions, boroughs and spatial
proximity are used together to match an envelope. Unmatched or ambiguous
envelopes stay in the gap queue. The Track LRS read uses planar lengths, ignores
its measure dimension, and selects rows without an end date.

Additional source discovery, automatic extraction of figure regions, detailed
platform approaches, and fare policy remain follow-on work.

## Service-date graph and coverage

The coverage compiler reuses the local CSV and spatial pass. It writes to a
separate output directory and works offline. Use the regular feed for a normal
service baseline and the supplemented feed for a pinned service-change snapshot.
The service date is a New York service day. GTFS times after midnight can exceed
24:00 and are retained in seconds.

```sh
python3 -B station_harness/coverage_pipeline.py --date 2025-10-15 --gtfs data/raw/gtfs/gtfs_subway-2025.zip --route L --out outputs/coverage/l
python3 -B station_harness/coverage_pipeline.py --date 2025-10-15 --gtfs data/raw/gtfs/gtfs_subway-2025.zip --citywide --out outputs/coverage/citywide
python3 -B -m unittest discover -s station_harness -v
```

For a supplemented archive pass `--feed-kind supplemented` explicitly. An absent
archive, a date outside the archive calendar, and a scope with no active trips
are reported as distinct reasons for fallback to the provisional local inventory.
The citywide scope covers NYCT subway by default. `--include-sir` extends the
scope to Staten Island Railway when present in the feed or local roster.

A challenge visit is one public train call at each MTA station ID. Multiple
GTFS parents for the same station remain distinct service records but share
a visit target. An unjoined GTFS parent stays in the target denominator as
unresolved. The compiler reports local stations without active public calls
alongside the dated inventory. A temporary closure exception requires
service-date evidence. The date of the stations and track downloads alone
cannot establish such an exception. Dated visitability measures individual
stations that can be included in some public trip. A single continuous
citywide itinerary still depends on connecting those trips.

| Output | Contents |
| --- | --- |
| `coverage.json` | Baseline counts, scope, coverage fractions, evidence counts, and ranked gaps. Scheduled metrics are null during fallback. |
| `service.json` | Challenge targets, in-scope GTFS parents, directional stop calls and permissions, headsigns, trip patterns and their timed instances, GTFS transfer constraints, and join issues. |
| `stations.jsonl` and `connectors.jsonl` | V1 tuples for station and connector records. The selected route can bring in context from the rest of a shared complex or an explicitly reviewed public connection. |
| `graph.json` and `transitions.jsonl` | V2 companion with directional boarding faces, fare areas, date-specific service bindings, and the authoritative directed walk transitions. |
| `sources.json`, `claims.jsonl`, `equipment.jsonl` | Input fingerprints, source locators, conflicting and inferred claims, track clips, equipment landing flags and alternate routes, and same-type portal-match candidates. |
| `relationships.jsonl`, `gap-queue.jsonl`, `route-checks.jsonl` | Transfer/fare relationships, unresolved findings, and the directed path checks used for coverage. |

A mapped boarding face links its GTFS direction to a physical platform. A
usable endpoint additionally has a documented path for the applicable
directional service role or a shared platform with another boarding face.
Street access has its own count. A through train can visit stations that lack
surveyed approaches. The provisional direction counts use two slots per parent
including terminals. The dated counts use the exact public stop IDs that appear
in the selected service day. A reversal review may establish that fare areas
are separate even while a public path remains unresolved.

A GTFS transfer can carry route, trip, or minimum-time constraints independently
of what the physical graph proves. Transfer candidates, station envelopes, and
track clips never manufacture a paid passage. The verified scenario uses
`status=observed` transitions. The exploratory scenario also admits
`status=inferred` transitions explicitly supplied as links. Proximity
candidates are in `claims.jsonl` and never become transitions on their own.

### Routing and additional evidence

Build `routing.StationRouter` from the tuple nodes in the station and connector
records, keyed by node ID, and the V2 transitions. `paid_only=True` excludes
all boundary crossings. `step_free=True` requires confirmed step-free
transitions. Gate events always describe the physical exit and entry. A
`fare_policy` callback can attach prices or eligibility to these events.

A plain query returns a topological path. `time=True` uses recorded time and
reports relevant missing costs. `bound="min"` or `bound="max"` selects one
end of recorded ranges. A caller may explicitly supply a labeled
`unknown_time={"kind":"bounded","min":20,"max":90,"label":"scenario name"}`
for relevant unmeasured transitions. Such a path is a scenario result.
Distance is separately nullable and uses measured values or labeled bounds.
Costs apply per directed transition and are never derived from track lengths
or from the GTFS minimum transfer time.

`reviews/layouts.json` contains the source-located Canarsie station review.
The Grand St reviewed layout (`reviews/grand_st.json`) and compiler
(`grand_st.py`) replay against the current local inputs and are exercised by
the coverage regression tests. Run `python3 -B station_harness/grand_st.py`
for a standalone diagnostic built from raw data. The published
Grand St street crossing uses both equipment alternate-route records and the
identified elevator portals. The simulated crossing inside the Grand St replay
remains a test fixture, not a published path. The Penn packet uses independently reviewed excerpts.
The documented Penn route can cross two subway gates while its fare-policy
result and walking time remain open.

Use `--walks paths.json` for a reviewed pedestrian path or original plan
interpretation. It is repeatable. Specify explicit portal IDs, direction
(`both`, `forward`, or `reverse`) and source references. A contradicted
portal pair is excluded. Each original plan reference should include the
plan revision and exact figure or crop locator. The accepted input shape is

```json
{
  "v": 1,
  "sources": {
    "walk-survey": {
      "path": "survey-notes.pdf",
      "locator": "p. 2, observed route between portal IDs",
      "version": "survey date or revision"
    }
  },
  "walks": [{
    "from": "actual-first-portal-id",
    "to": "actual-second-portal-id",
    "status": "observed",
    "travel": "both",
    "stepFree": null,
    "distanceM": null,
    "timeS": null,
    "evidence": ["walk-survey"]
  }]
}
```

Source-authored walk records and reviewed patches are deterministic inputs.
Model hypotheses are handled by the separate topology resolver below.

## Deterministic reconstruction candidates

The coverage compiler also writes a non-routable reconstruction for each
in-scope GTFS parent and relevant complex member. It uses the existing local
datasets only; no model calls or external lookups are required. To run the full
dated citywide experiment without replacing the historical solver outputs:

```sh
python3 station_harness/coverage_pipeline.py --citywide --date 2025-10-15 \
  --gtfs data/raw/gtfs/gtfs_subway-2025.zip \
  --resolution-cache data/inference/topology --out outputs/coverage/reconstruction-citywide
```

The new files referenced by `graph.json` are:

- **`reconstruction.jsonl`**: track centerline clips, source feature GlobalIDs,
  projected portal positions and offsets to each candidate track, sample-based
  parallel track spacing and hypothetical island midlines, candidate layouts,
  entrance permissions, complex-member portal context, street elevator landing
  flags and potential direction access, and GTFS neighbor track-name support.
  Reviewed layouts, directional boarding faces and fare judgments are included
  where available, independently of the hypotheses.
- **`reconstruction-transfers.jsonl`**: for the existing audited relationship
  pairs, nearest candidate track separation in plan and nearest eligible
  exit/entry portal pairs in each direction. These are not pedestrian routes.
- **`coverage.json` → `deterministicReconstruction`**: counts per selected
  GTFS parent, split by envelope and point-search evidence. Candidate coverage
  is deliberately a separate measure from verified routability.

Coordinates in the parent records are meters relative to the station-point
origin in EPSG:2263 State Plane (US survey feet). The origin and CRS are included.
Tracks are clipped to the uniquely matched station envelope when possible.
If an envelope is unmatched, ambiguous or contains no track clips, a 120 m
station-centered search region supplies weaker candidates within 75 m of the
station point. This region is **not** a reconstructed station footprint. Track
clips can include passing, crossing, adjacent or vertically separated tracks.
A sampled parallel-pair test (at least 25 m of clip length, plausible 2.5–25 m
plan spacing, stable spacing and longitudinal overlap) emits alternative
island/side/non-boarding hypotheses without selecting any. The midpoint trace
locates only the geometric island hypothesis, not a measured platform.

Street elevator matches require a unique normalized station MRN and nearby
same-type portal match. The observed equipment flags and service direction are
preserved as constraints; they do not determine gate position or a complete
accessible path. Complex-member portals retain their original parent and
entry/exit flags. Adjacent dated GTFS calls provide shared track-name hints
per route, not proof of continuous track use or train-to-platform assignment.
Geometric separations are planar offsets, not measured walking distances or
valid traversal-time bounds.

No hypothesis in either file is a walking transition. The existing
`transitions.jsonl`, `serviceBindings`, verified route checks and solver remain
authoritative; no paid paths, grade, gate locations, step-free connections,
or platform assignments are manufactured from geometry alone. The resolver below generates hypotheses about these candidates. Independently
reviewed evidence is still required before integrating transitions.

Both equipment joins normalize numeric station MRNs (e.g. `021` → `21`).
The legacy notes inventory retains shared-MRN assets once per complex
without assigning them to a particular parent; the V2 equipment records
preserve the raw MRN and all ambiguous parent candidates.

## Geometry-aware topology resolver

The coverage compiler writes `resolution-packets.jsonl` containing scoped,
compact questions for unresolved layouts, directional track assignments,
entrance-direction access, fare reversals, and transfer relationships. Each
packet retains the distinction between source records, inferred plan geometry,
and reviewed topology. Known reviewed fare decisions and reviewed entrance paths
are not reopened. Parent packets contain track clips sampled for the prompt,
parallel-track spacing, portal offsets, directional service/neighbor evidence,
and equipment landing flags and notes. Full geometry stays in
`reconstruction.jsonl`. Transfer packets retain the uncertainty around
portal-to-portal paths and fare relationships.

The compiler refreshes topology status with **zero** model calls. To inspect
or optionally execute the prepared work:

```sh
city=outputs/coverage/reconstruction-citywide
cache=data/inference/topology
python3 -B station_harness/resolve.py "$city" --resolution-cache "$cache"
# Explicit opt-in: a bounded run of one packet.
python3 -B station_harness/resolve.py "$city" --resolution-cache "$cache" \
  --run --packet parent:R43 --max-calls 1
```

Use `--model`, `--thinking`, `--kimi` (or `KIMI_BIN`),
`--max-prompt-bytes` (default 32000), and `--timeout` to configure the
worker. The default model is `moonshot-ai/kimi-k2.7-code`; this requires
a configured local Kimi CLI for live runs.
The default run is an offline status refresh. A live run defaults to at most
two calls; `--packet` can restrict those calls. The resolver accepts only
supplied question IDs, up to three listed options per question, scoped
evidence references and short reasons; an empty array abstains.

Cache keys include the packet, model, thinking and agent/system configuration,
so changed inputs cannot retain obsolete status. With the persistent cache
selected, compatible hypotheses and their archives remain under
`data/inference/topology/cache/` and `data/inference/topology/archive/`,
independent of the compiled graph. Failed attempts are local, retryable
receipts. Generated `topology-resolution/resolution-status.jsonl` is always
written to the compilation's output directory unless `--out` is given;
the default output updates the unified station inventory and coverage report.

Model output is **hypotheses requiring review**, not verified facts, distances,
times, paid paths or station edges. No hypothesis is automatically published
into the routing graph.
