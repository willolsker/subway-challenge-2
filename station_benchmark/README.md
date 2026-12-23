# Blind station reconstruction benchmark

Six independent agents reconstructed one complex each from local evidence. The
comparison uses an intentionally narrow deterministic baseline. The baseline
selects side platforms when the maximum sampled gap between exactly two
parallel track clips is below 6 m, and an island when the minimum is above
7 m. A shared island provides a paid reversal. Otherwise the baseline abstains on
fare connectivity. The thresholds were chosen after seeing L layouts in earlier
exploration. This is a pilot of how much each method can answer on familiar
cases. It cannot estimate performance on an unseen citywide sample.

## Pilot results

Each cell gives matches / disagreements / abstentions against the repository's
existing reviews. Missing reference labels are excluded. Five complexes supply
labels, with Broadway Junction evaluated qualitatively.

| Question | Spacing | Independent agents |
|---|---:|---:|
| Platform layout | 5 / 0 / 1 | 5 / 1 / 0 |
| Same physical platform for both directions | 5 / 0 / 1 | 5 / 1 / 0 |
| Directed paid connectivity, including explicit separations | 2 / 0 / 18 | 20 / 0 / 0 |
| Reviewed entrance and exit paths | 0 / 0 / 24 | 24 / 0 / 0 |
| Reviewed street reversals with exit and entry | 0 / 0 / 2 | 2 / 0 / 0 |

The 20 fare queries include 12 directions at Metropolitan–Lorimer and two
per remaining scored complex. Four are negative checks at Grand and Halsey.
Direction pairs are correlated. The 24 portal queries are positive examples
only. The agents proposed **144 additional directional portal paths** without
a reference label. Inspect the report's unscored paths before drawing
conclusions about false shortcuts.

| ID | Case | What the proposal reconstructed |
|---|---|---|
| 120 | Bedford Av | Shared island, two-lift access chain and speculative stair connections |
| 123 | Grand St | Separate paid areas and an exit, street crossing and reentry |
| 124 | Montrose Av | Shared paid mezzanine inferred from two stairs and the envelope |
| 129 | Halsey St | Separate controls inferred from street approaches |
| 629 | Metropolitan Av–Lorimer St | Paid interchange with separate G platforms. The L transfer branch to Canarsie uses stairs in the proposal where the reviewed layout has a ramp. |
| 621 | Broadway Junction | Three mezzanine escalators with rises, excluding both freight lifts. All 30 ordered paid direction pairs lack reviewed answers. Operating direction and fare continuity are hypotheses. |

Both agent disagreements stem from a single G29 label. The existing reference
uses the island entry in [W32808, Table 1, MR 285](https://www.mta.info/document/87261#page=4).
After the submission was frozen, the [MTA G line map](https://www.mta.info/maps/subway-line-maps/g-line)
was checked and lists two side platforms. Equipment records EL780 and EL781
also describe distinct directional access. Substituting the map's layout
would give 6/6 matches on layout and 6/6 on shared-platform questions. The
report keeps the original reference. No external material was supplied to
the agents. No proposals have been published to the solver.

No agent supplied walking times or traversal distances. A graph can pass a
connectivity check with the wrong approach, equipment, geometry or walking
cost. The validator checks reference IDs and structural consistency, not
whether cited records substantiate a claim. The benchmark does not score
precise track assignments, route-specific operations, accessibility, timing
or geometry. Spatial and fare hypotheses still require independent review.

## Reproduce the comparison

Use the root README setup and pinned inputs. Run from the repository root.
The following uses a fresh working directory and the six saved answers.
No model calls or web access are needed.

```sh
work=$(mktemp -d)
python3 -B station_harness/coverage_pipeline.py --citywide --date 2025-10-15 \
  --gtfs data/raw/gtfs/gtfs_subway-2025.zip --out "$work/city"
python3 -B station_benchmark/run.py export "$work/city" --out "$work/blind" \
  --ids 120 123 124 129 621 629
python3 -B station_benchmark/run.py compare "$work/blind" "$work/city" \
  --arm agent data/inference/benchmark/pilot --out "$work/results"
python3 -B -m unittest discover -s station_benchmark -v
```

The report in `$work/results/report.json` contains per-query answers,
unscored positive paid and portal paths, equipment coverage, input hashes
and metrics. Each arm also produces per-complex proposal graphs. All compiled
arcs have inferred status even if the submitter marked an item documented.
A paid path uses only explicitly paid links. Reentry requires exit then entry.
Street links cannot substitute for an interior entrance connection. A missing
route is an abstention unless separation is explicitly claimed. When several
platforms could serve a direction, every combination must support a positive
paid answer. The harness assesses the direction as a whole.

## Run another arm

Omit `--ids` to export all complexes. Optional `--amenities PATH` adds
latest-month inventory counts and changes the evidence hash. The unpinned
amenities file was excluded from the pilot. Bundles combine clipped tracks,
envelope outlines, portal points, raw equipment, schedule information, and
adjacent track-name hints in evidence.json, with a plan.svg and [task.md](task.md).
The exporter uses a field allowlist and refuses populated destinations.

Use a fresh agent per complex with only that bundle available. Ask it to
follow task.md and write prediction.json. The pilot used six Codex subagents
with fresh conversation contexts, directory-scoped instructions and no
web access requested. This is instruction-level isolation in a shared workspace.
For strict isolation mount just the one directory in a separate environment.
The CLI is model-independent and never launches a worker. The snapshot is
replayable even when subsequent model runs would differ.

```sh
python3 -B station_benchmark/run.py validate "$work/blind/120" "$work/blind/120/prediction.json"
python3 -B station_benchmark/run.py compare "$work/blind" "$work/city" \
  --arm agent data/inference/benchmark/pilot --arm fresh "$work/blind" \
  --out "$work/comparison"
```

Every arm must submit one file per selected complex. Use `--ids` on compare
to select a subset. Changed bundles, missing predictions and invalid graphs
fail the comparison. Keep reference data and reports outside worker directories.
Persist expensive hypotheses under data/inference and regenerable runs under outputs.
