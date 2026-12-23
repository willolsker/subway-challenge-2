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

The preferred full offline run (including legacy cache reconciliation) is:

```sh
python3 station_harness/coverage_pipeline.py --citywide --date 2025-10-15 \
  --gtfs data/raw/gtfs/gtfs_subway-2025.zip \
  --station-cache outputs/stations --out outputs/coverage/reconstruction-citywide
```

The legacy compiler and curated text-packet reviewer remain available:

```sh
python3 station_harness/harness.py
python3 station_harness/harness.py --run --packet penn --max-calls 1
python3 station_harness/harness.py --equipment-only  # offline refresh
python3 station_harness/harness.py --equipment-only --run --max-calls 1
```

**Behavior change:** `--all-stations` is now an alias for `--equipment-only`
and is offline by default. A model call always requires explicit `--run`.
The legacy equipment-only mode does not reconstruct stations and its proposals
are not consumed as verified topology. The ordinary legacy compile also
refreshes status and reapplies valid curated text-packet caches.

The configured Kimi CLI defaults to `moonshot-ai/kimi-k2.7-code`; use
`--model` or `KIMI_STATION_MODEL` for another configured alias.
`--kimi` or `KIMI_BIN` locates an executable outside PATH for the legacy
harness. Use `--workers`, `--max-calls`, and `--timeout` to bound legacy runs.
Kimi requires its normal account and network configuration.

## Current status and cache migration

`outputs/stations/station-results/<complexId>.json` now contains the current
legacy equipment-worker state, with its exact prompt/configuration fingerprint.
Each offline refresh revalidates matching historical proposals and atomically
archives superseded or malformed entries byte-for-byte to
`station-results-archive/<complexId>/<sha256>.json` before writing the new state.
Matching successful archived results can be restored after switching model
configurations. The equipment worker's configuration is saved independently of
the curated packet worker in `equipment-cache-config.json`.

| Active equipment status | Meaning |
| --- | --- |
| `no_equipment_evidence` | No eligible in-service equipment notes, not “no station evidence”. |
| `pending_inference` | Current notes/configuration have no compatible completed result. |
| `equipment_proposals_ready` | Current, shape-validated nonempty notes-only proposals, not verified. |
| `equipment_inference_empty` | A compatible model response explicitly contained no proposals. |
| `inference_failed` | Current model job failed and is retryable under explicit `--run`. |
| `inference_blocked` | Prompt exceeds the configured byte budget. |

`equipment-status.jsonl` indexes these states. The reconstruction compiler
adds `station-inventory.jsonl` (one row per scoped complex) with independent
`deterministic`, `equipmentInference`, and `topologyResolution` objects,
plus parent-level geometry and reviewed-face coverage. With no
`--station-cache`, legacy equipment cache statuses are reported as
`not_checked` rather than implicitly pending/completed. Supplying
`--station-cache` refreshes the complete local roster's cache offline, even
in a route-scoped run; the generated inventory is scoped to the stations in
the compilation. Cache refresh does not submit model jobs.

## Worker and cache

Each evidence file is a small batch for one source or related source slices.
The worker receives numbered excerpts and questions. The candidate graph changes
stay in Python. Kimi returns the supporting excerpt IDs for each question, with
an empty list for unsupported claims. Workers run independently in fresh
directories with a short system prompt and zero tools. The default K2.7 Code
model requires thinking. Other model aliases use no thinking by default. Use
`--thinking` or `--no-thinking` to override the mode for a model. Calls,
concurrency, payload bytes and timeouts have separate limits. The run log reports
payload bytes. It does not estimate billed tokens.

Successful answers are cached by prompt, model, thinking mode, and agent
configuration. An offline run reapplies any cached answers. Worker errors
are recorded in `runs.jsonl` and leave the failed packet retryable. Positive
patches are validated locally before publication. The included Penn packet asks
two negative controls about an in-fare passage and a purported published walking
distance.

## Output schema v1

| File | Contents |
| --- | --- |
| `stations.jsonl` | One record for every source complex. Contains member stops, known nodes and edges, platform faces, equipment evidence and unresolved fields. |
| `connectors.jsonl` | Graph records for supported connections between separate complexes. |
| `sources.json` | Local filenames and external excerpt locators with SHA-256 hashes. |
| `gap-queue.jsonl` | Remaining reconstruction gaps by complex and subject. |
| `evidence-queue.jsonl` | Candidate statements with no positive answer, including negative controls. |
| `runs.jsonl` | One receipt per supplied packet in this run. |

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

This initial implementation uses curated source packets. Discovery of additional
documents, automatic extraction of figure regions, full resolution of each
platform approach, and GTFS-based boarding and fare policy are follow-on work.

## Service-date graph and coverage

The coverage compiler reuses the local CSV and spatial pass. It writes to a
separate output directory and works offline. Use the regular feed for a normal
service baseline and the supplemented feed for a pinned service-change snapshot.
The service date is a New York service day. GTFS times after midnight can exceed
24:00 and are retained in seconds.

```sh
python3 station_harness/coverage_pipeline.py --date 2026-12-08 --feed-kind regular --route L --out outputs/coverage/l
python3 station_harness/coverage_pipeline.py --date 2026-12-08 --feed-kind regular --citywide --out outputs/coverage/citywide
python3 -B -m unittest discover -s station_harness -p test_coverage.py -v
```

Add `--gtfs /path/to/gtfs_subway.zip` to either command for a dated run. For a
supplemented archive pass `--feed-kind supplemented` explicitly. An absent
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
The Grand St fixture replays against the current local inputs. The published
Grand St street crossing uses both equipment alternate-route records and the
identified elevator portals. The simulated crossing inside the legacy pilot
remains a test fixture. The Penn packet uses independently reviewed excerpts.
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

For text evidence review, opt in with `--model-packets station_harness/evidence`.
The packet format is the legacy excerpt-and-candidate-question schema. The
worker answers with supporting evidence IDs or an empty list. Use
`--max-calls`, `--retries`, `--timeout`, and `--max-prompt-bytes` to bound
work. Retries count toward the call limit. Accepted responses checkpoint
under `cache/` and can be resumed in the same output directory. Results in
`model-proposals/` require a reviewed source claim before graph publication.
Workers do not run in an ordinary offline compile.

## Deterministic reconstruction candidates

The coverage compiler also writes a non-routable reconstruction for each
in-scope GTFS parent and relevant complex member. It uses the existing local
datasets only; no model calls or external lookups are required. To run the full
dated citywide experiment without replacing the historical solver outputs:

```sh
python3 station_harness/coverage_pipeline.py --citywide --date 2025-10-15 \
  --gtfs data/raw/gtfs/gtfs_subway-2025.zip --out outputs/coverage/reconstruction-citywide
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
or platform assignments are manufactured from geometry alone. A future
review/inference stage can resolve the candidates before integrating them
into the station graph.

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

The compiler refreshes the topology resolver's current status with **zero**
model calls. To inspect or optionally execute the prepared work:

```sh
python3 station_harness/resolve.py outputs/coverage/reconstruction-citywide
# Explicit opt-in: only a bounded pilot, with original model cache untouched.
python3 station_harness/resolve.py outputs/coverage/reconstruction-citywide \
  --run --packet parent:R43 --max-calls 1
```

Use `--model`, `--thinking`, `--kimi`, `--max-prompt-bytes` (default 32000)
and `--timeout` to configure the resolver independently of the legacy worker.
The default run is an offline status refresh. A live run defaults to at most
two calls; `--packet` can restrict those calls. The resolver accepts only the
supplied question IDs, at most three distinct listed options per question,
scoped evidence references and short reasons; an empty array abstains. Model
results are cached by the entire packet, model, thinking and agent/system
configuration, so changed inputs cannot retain an obsolete status. Prior
compatible answers remain available in `topology-resolution/cache/`;
failed attempts have distinct current receipts and are retryable.
The current packet states in `topology-resolution/resolution-status.jsonl`
are reflected in the unified station inventory and coverage report for the
default resolver output directory; an alternate `--out` is independent.

Model output is **hypotheses requiring review**, not verified facts, distances,
times, paid paths or station edges. No hypothesis is published into the routing
graph. The older equipment extraction cache is independent of this resolver.
