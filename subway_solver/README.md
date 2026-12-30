# Subway Challenge solver proof of concept

The solver overlays dated NYC Subway GTFS calls on the station harness's directed walking graph. The historical regular-feed runs use October 15, 2025 for the L and October 15–16 for citywide. New York service-day times carry through midnight. Staten Island Railway is outside the challenge scope used here.

## Local data audit

| Input | Use and limits |
| --- | --- |
| Station roster and compiled station complexes | Supply stable station, complex and GTFS parent IDs, names, and coordinates. The local roster has 445 complexes, 496 member records and equipment notes for 156 complexes (after station-ID normalization). The dated regular feed joins cleanly to all required NYC Subway stations. |
| Entrance CSV, station envelopes, and Track LRS | The compiler places entrances and clips candidate tracks to envelopes. The solver uses station coordinates for provisional cost bounds and mapped entrance and exit coordinates for the targeted reconstruction. Track clips and envelope matches supply no platform assignments or paid passages. |
| Equipment notes, amenity CSV, reviewed layouts and walks | The compiler uses equipment notes and source-reviewed layouts to establish physical transitions where supported. General amenities do not establish walk paths. The frozen legacy station worker results in `data/inference/legacy/` remain outside the solver. |
| Existing coverage output | The December 8, 2026 reports used the local inventory because the compiler had no matching feed. The citywide report had 270 reviewed directed transitions and no timed check with measured or bounded walking cost. |
| Downloaded GTFS | The pinned regular archive in `data/raw/gtfs/` covers August 11–November 1, 2025. The two supplemented archives were inventoried. The experiments use the regular archive, SHA-256 `268af523e9a4ffa3a6ae43958893a4559fbaa19f8d1596ed89ad730e7444ede1`. Physical inputs include later snapshots and reviews, so their use with a historical timetable is exploratory. |

Dated compiler output mapped 46 L directions, 32 with usable endpoints, and 48 citywide directions, 34 with usable endpoints. The dated denominators and exact locators are in each compiled `coverage.json` and `sources.json`. Citywide includes 475 GTFS parents, 424 subway complexes, and 472 station targets. Either public parent can satisfy a target when the MTA uses one station ID for multiple parents.

## Reproduce offline

Run from the repository root with Python 3.9 or later and the packages in `station_harness/requirements.txt` installed. Point `feed` at the pinned local ZIP. Use a fresh output directory to keep the older coverage and cache intact.

```sh
feed="data/raw/gtfs/gtfs_subway-2025.zip"
out="outputs/solver"
python3 -B station_harness/coverage_pipeline.py --date 2025-10-15 --gtfs "$feed" --route L --out "$out/L/compiled"
python3 -B station_harness/coverage_pipeline.py --date 2025-10-15 --gtfs "$feed" --citywide --out "$out/city/compiled"
python3 -B station_harness/coverage_pipeline.py --date 2025-10-16 --gtfs "$feed" --citywide --out "$out/city/2025-10-16"
python3 -B subway_solver/run.py "$out/L/compiled" --out "$out/L"
python3 -B subway_solver/run.py "$out/city/compiled" --next-day "$out/city/2025-10-16" --out "$out/city"
python3 -B subway_solver/run.py "$out/L/compiled" --check "$out/L/result.json"
python3 -B subway_solver/run.py "$out/city/compiled" --next-day "$out/city/2025-10-16" --check "$out/city/result.json"
python3 -B -m unittest discover -s subway_solver -v
python3 -B -m unittest discover -s station_harness -v
python3 -B station_harness/grand_st.py --out /tmp/subway-solver-grand-st.json
```

The run exits with status 1 if the baseline leaves targets unvisited. It still exports the partial route and missing IDs. Open either `inspector.html` locally to inspect each ride, its first visits, preceding transfer, modeled fare events, and connection margin. The map draws straight lines through station coordinates in call order. Each result JSON includes exact trips and call indices, physical path edge IDs where available, transfer time assumptions, and the ranked transfer list.

## Model and search

- Consecutive departure-to-arrival events retain trip identity. Remaining aboard takes no transfer. The search boards and alights only at normal public calls. Replay independently walks exact ride intervals, checks directed physical paths, recomputes all margins and gate events, and rebuilds the target set from the visited calls.
- When a directional call binds to a reviewed face and a physical route exists, the overlay uses the harness router's observed edges. Recorded time bounds have priority. Distances and movement type supply scenario bounds where walk times are unknown. Typical unsupported movement uses a bounded stair, elevator, ramp, gate, or platform time. Measured-distance conversion uses 0.85–1.6 m/s. Street estimates add circulation and crossing allowances to point distances.
- Where the physical approach is missing, the overlay permits provisional transfers within a complex or between GTFS-declared transfer stops. It labels unresolved fare state and retains separate exit/entry assumptions for modeled street links. A reviewed separate fare area cannot yield a claimed paid reversal. GTFS forbidden transfers and time floors constrain the overlay independently. Fare events record boundaries. Fare waiver eligibility and price are outside this model.
- The L search selects the shortest elapsed public through ride covering all targets after the ready time. Citywide tries outer branch and long-pattern origin seeds. Connection scans greedily head for the next uncovered station, with an alternate policy that extends through remaining new stops on the same train. The comparison favors complete coverage and then elapsed time. Starting at a boarding platform and ending at an alighting platform exclude entry and final exit time. Waiting across midnight is part of the citywide itinerary.
- Deterministic walking uses the midpoint of each modeled movement range, with the GTFS minimum applied afterward. `--crowd .25` adds 25% to modeled walk time before the floor. `--delay-sd`, `--trials`, and `--seed` control the operational stress test. By default it samples a Gaussian offset with a 45-second standard deviation per trip and uniform uncertainty per walk. A missed trip can be replaced by the next catchable service with the same route and exact planned call sequence. Recovery can propagate delays and fail if equivalent service runs out. No calibrated probability or global real-time rerouting is implied by these trials.
- Transfer evidence is ranked by modeled walk-time range and scheduled margin. The report also flags when changing only that walk within its bounds could flip catchability. For the highest-ranked used pair with eligible mapped portals, the iteration constructs a provisional street transfer from the nearest eligible exit and entry. It reruns the search at the old lower and upper walk bounds, then reruns using the portal-based range. This keeps the original compiler graph untouched. Portal coordinates establish endpoints. Actual pedestrian connectivity, street routing, platform-to-portal access and fare handling require further evidence.

The proof supports the pinned archive's fixed trips and stop-level transfer rules. Frequency templates, guaranteed transfers, and route- or trip-specific transfer rules fail explicitly. Continuation days require the same directional inventory and transfer rules. The replay verifies exploratory itinerary feasibility against the supplied schedules and movement assumptions. It does not establish a same-date physical survey or a record-ready challenge route.

## Pinned results

| Run | Coverage | Rides | Scheduled elapsed | Stress trials completed |
| --- | ---: | ---: | ---: | ---: |
| L, Canarsie–Rockaway Pkwy to 8 Av | 24/24 | 1 | 34m 30s | 200/200 |
| Citywide baseline, from Bay Ridge–95 St | 472/472 | 65 | 30h 38m | 14/200 |
| Citywide after Court Square reconstruction | 472/472 | 65 | 30h 38m | 16/200 |

The citywide baseline departs at 03:06 on October 15 and arrives at 09:44 on October 16. Its 64 transfers include 2 with reviewed topology and modeled times and 62 with provisional connectivity. Zero citywide trials kept every originally scheduled train. Among completed baseline trials, median finish was about 47 minutes late and the 90th percentile was about 66 minutes late.

Court Square G-to-7 was the second-ranked uncertainty and the first with an eligible mapped portal pair. An estimated 41 m between portals produced an effective 180–245 s time range after the GTFS floor, down from 180–459 s. The selected connection has a five-minute scheduled window. Its modeled margin increased from about 2 s to 120 s. Rerunning at the high end of the original range changed the ride sequence while keeping the same finish time. The portal-based run kept the baseline ride sequence. The trial counts are scenario results from uncalibrated inputs.

Broadway Junction A-to-L is the highest-ranked evidence gap. Confirm the directional platform assignments, legal walkway, and timed transfer there first. At Court Square, verify the in-system route and time both it and any legal street reentry. Time the Times Sq R-to-shuttle and Broadway–Lafayette-to-Bleecker transfers next. The citywide trial results also motivate testing an itinerary selector that values spare connection time and reroutes after missed trains.

## Timetable-aware adaptive search workbench

The original `run.py` greedy proof and its historical results remain intact.
The worker defaults to an adaptive anytime search over actual scheduled trip intervals.
The React workbench can inspect the best partial, current round candidate, and
best complete itinerary while the worker is running. Single bounded beam search
remains available.

From the repository root, open two terminals:

```sh
# Terminal 1
python3 -B subway_solver/server.py
# Terminal 2
cd web
npm run dev
```

Open the Vite URL followed by `/solver`. The API binds to loopback port 8765;
Vite proxies `/api` to it. It runs a single search subprocess at a time.
Run output persists under `outputs/solver/runs/<run-id>/`. Closing the page
does not stop the worker; use **Stop search** for cooperative cancellation.
The fixed beam mode uses the historical L/city directories listed above.
Adaptive citywide runs require a separate, consistently compiled three-day
horizon (October 15–17, 2025). It leaves the earlier two-day baseline intact
and gives departures throughout October 15 roughly two additional days of
scheduled service. Generate these artifacts from the repository root:

```sh
feed="data/raw/gtfs/gtfs_subway-2025.zip"
out="outputs/solver/adaptive/city"
python3 -B station_harness/coverage_pipeline.py --date 2025-10-15 --gtfs "$feed" --citywide --out "$out/compiled"
python3 -B station_harness/coverage_pipeline.py --date 2025-10-16 --gtfs "$feed" --citywide --out "$out/2025-10-16"
python3 -B station_harness/coverage_pipeline.py --date 2025-10-17 --gtfs "$feed" --citywide --out "$out/2025-10-17"
```

Compile all three with the same version of the inputs/compiler. The L uses
its existing one-day schedule (through rides are short). The station explorer's
data export still needs the matching evidence bundles.

The worker can also be invoked without the API, using a fresh folder:

```sh
python3 -B subway_solver/worker.py outputs/solver/runs/l-test --scope L --seconds 10 --width 16
python3 -B subway_solver/worker.py outputs/solver/runs/city-endless --scope city
python3 -B subway_solver/worker.py outputs/solver/runs/city-test --scope city --seconds 60 --width 48
python3 -B subway_solver/worker.py outputs/solver/runs/city-pure-beam --scope city --fixed --pure-beam --seconds 60
```

Use `--ready` (seconds after New York service midnight) for the initial
launch window, `--fixed-time` to keep that window throughout the search,
`--start` to restrict all rounds to one directional GTFS starting platform,
or `--no-inferred` to change the scenario. Without an explicit starting
platform the adaptive search prioritizes outer/long-pattern seeds and
eventually explores all boardable directions. It samples hourly ready windows
throughout the first service day, with local refinements around incumbent
departures. Starting on a platform excludes entry/exit time; the first
boarding must be within one hour of that round's ready time. The objective is
elapsed journey duration from first boarding, not initial waiting time.
The default adaptive run has no time limit; `--seconds` sets a finite budget
(1–900 seconds). `--fixed` uses the original single-beam mode (60 seconds by
default). Timing is cooperative after data loading. For CLI cancellation,
create a file named `cancel` in the run directory from another terminal.

### Search and replay

- `candidates.py` indexes departures by direction, route pattern, and
  boarding occurrence, and precomputes coverage masks. A candidate is an
  exact boarding/alighting interval of a scheduled trip. Two upcoming
  departures per pattern, a per-parent candidate budget, and a diverse
  bounded beam keep the search tractable. Rides visiting no new stations
  are allowed for repositioning. No globally optimal solution is claimed.
- `beam.py` ranks elapsed time, remaining coverage (including terminal
  branches), a geographic-network hop hint, and tight connection penalties.
  By default it seeds a complete incumbent with the existing greedy search
  and periodically runs greedy completions of promising beam prefixes.
  The UI identifies greedy, beam, and beam-plus-greedy-completion itineraries
  separately. Disable the incumbent/rollouts option for a pure beam run.
- `adaptive.py` shares one ride index and the globally best complete
  itinerary across rounds of up to 15 seconds. The first round uses the
  original candidate seeds; subsequent rounds alternate between exploration,
  reoptimizing saved prefixes, and refining departure windows. Stagnation
  increases exploration and occasionally widens beam and candidate limits.
  The controller varies ranking weights without changing feasibility or
  elapsed-time objective. It keeps at most 32 diverse archived prefixes.
  No convergence or global optimality guarantee is implied.
- `transfers.py` selects the same digest-matched station predictions as the
  station exporter. Reviewed paths retain priority. Unambiguous directional
  platform assignments supply inferred paid or explicitly exit/reentry
  paths; uncertain assignments leave provisional movements in place.
  Explicit inferred separations without a modeled reentry use a labeled
  provisional street transfer. GTFS prohibitions and time floors are
  preserved. Unmeasured segment times use mode-based bounds, not schematic
  geometry or observed walking times. The resulting predictions remain
  unverified hypotheses.
- Each checkpoint independently replays each selected candidate against the
  same temporal graph, using its own original ready time, including directed
  paths and fare events. The current round candidate, global best partial and
  complete incumbent are valid individual itineraries, not unions of states.

### Run artifacts and API

Each run has `manifest.json` (configuration/status), `network.json` (station
coordinates and directions), `inputs.json` (source fingerprints and proposal
versions), append-only `events.jsonl`, numbered atomic checkpoint JSON files,
an atomic `best.json` once a complete incumbent has been found, and
`result.json` on normal completion or cancellation. Adaptive checkpoints
contain round/strategy, launch window, starting directions, width, cumulative
expansions, global best and current round candidate. Full snapshots are
normally at least five seconds apart, except for improvements and finalization;
lightweight progress events stream roughly once per second. Adaptive runs also persist `resume.json` containing the controller's RNG state,
exploration/exploitation cursors, archive, cumulative counters and best/current
routes. The controller saves at round boundaries and itinerary checkpoints.
It restores routes by independently replaying exact trip intervals, and
continues at the next adaptive round (not the precise in-memory beam
expansion that was interrupted). Existing adaptive runs created before
`resume.json` existed can resume from their latest replayable checkpoint;
their old RNG state and archive cannot be recovered.
Disk usage grows with elapsed runtime; there is no automatic history pruning.
Stopping, exhausting a beam, hitting a deadline, and reaching a complete
incumbent are distinct outcomes.

### Stop and resume

Select a stopped, budget-limited or interrupted adaptive run in the workbench
and press **Resume search**. This appends to the same run ID, checkpoint
history and cumulative compute time. The selected runtime budget applies
to the new session; other search settings remain fixed. For CLI usage:

```sh
python3 -B subway_solver/worker.py outputs/solver/runs/city-endless --resume
python3 -B subway_solver/worker.py outputs/solver/runs/city-test --resume --seconds 60
python3 -B subway_solver/worker.py outputs/solver/runs/city-test --resume --endless
```

The runtime budget does not count idle time or data loading. Each resume
checks input fingerprints, inferred transfer versions and search settings;
if inputs change, start a new run rather than mixing models. For legacy
adaptive runs without exact file hashes, the original input metadata and
replay checks are used before upgrading the fingerprints.
Single-beam benchmark runs are not resumable.

The local API supports starting/listing runs, reading a run/network/checkpoint,
cancelling, resuming via `POST /api/runs/<id>/resume` (optional JSON
`maxSeconds` override), and subscribing to progress at
`/api/runs/<id>/events` (SSE, with last-event-ID reconnection).
Run directory ownership uses an OS file lock inherited by the worker, so a
server restart cannot launch a second worker into a live run. A stale
active manifest without a live worker is marked interrupted on server startup
and can be resumed. Stop workers started with older code before upgrading the
server, as they do not hold the new ownership lock.
The API is intended for local development, not public hosting.
