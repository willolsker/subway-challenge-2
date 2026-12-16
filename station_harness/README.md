# Subway Challenge station harness

Run from the project directory with Python 3.9+ and the packages in
`station_harness/requirements.txt`. The five local inputs are read in place.

```sh
python3 station_harness/harness.py
python3 station_harness/harness.py --run --packet penn --max-calls 1
python3 station_harness/harness.py --run --max-calls 2
python3 station_harness/harness.py --all-stations
```

`--all-stations` compiles every complex and sends its local elevator and
escalator notes to Kimi. Results are saved individually in
`outputs/stations/station-results/` and reused on subsequent runs when inputs and
model configuration match. Progress reports cached, completed, failed,
no-evidence and queued counts. Use `--max-calls 10` to limit calls, `--workers`
to control concurrency, and `--timeout` to set the per-call time limit. Failed
results are retried on the next run. Complexes with no equipment notes are
recorded as no-evidence without a model call.

These are model-generated proposals, not validated graph edges: source IDs and
shape are checked, but support for each claim is not independently verified.
This mode does not discover external documents or resolve the gap queue.

The first command compiles the downloads and lists the remaining gaps. The second
uses the configured local Kimi CLI and the `moonshot-ai/kimi-k2.7-code` model on
the Penn packet. The third also processes Metropolitan–Lorimer. Use `--model`
or `KIMI_STATION_MODEL` for a different configured model alias. Use `--kimi` or
`KIMI_BIN` if the executable is outside PATH. Kimi requires its usual account
configuration and network access.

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
