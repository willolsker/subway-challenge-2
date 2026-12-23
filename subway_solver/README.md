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
