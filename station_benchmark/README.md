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

## Codex reconstruction batch (unverified hypotheses)

`codex_batch.py` prepares a deterministic queue using the same blind v1
evidence exporter. Batch 001 selects every remaining multi-parent complex
plus 50 underground, 30 elevated, and 15 other single-parent complexes,
round-robin across route/structure strata. The six pilot predictions are
excluded. The manifest freezes the selected complexes, input digests, prompt
digest, and remaining queue; rerunning preparation is idempotent and refuses
changed inputs. Generated worker directories are ignored; the manifest,
predictions and receipts are persistent under `data/inference/benchmark/`.

From the repository root:

```sh
python3 -B station_benchmark/codex_batch.py prepare outputs/coverage/reconstruction-citywide
python3 -B station_benchmark/codex_batch.py status --next 12

# Start independent, non-interactive Codex sessions (requires normal local CLI
# access and authentication; does not run reference comparisons).
python3 -B station_benchmark/codex_batch.py run --workers 3 --max-calls 12
# Resume, skipping collected/pending-output and failed jobs.
python3 -B station_benchmark/codex_batch.py run --workers 3 --max-calls 128
# Retry failed sessions without existing predictions.
python3 -B station_benchmark/codex_batch.py run --retry --workers 3 --max-calls 128
```

The executable defaults to `codex` on PATH or the macOS desktop app's bundled
binary; override with `run --codex PATH`. Each CLI invocation starts an
ephemeral session outside the repository, ignores user configuration, uses
workspace-write sandboxing with approvals disabled, and receives only the
station task files as its initial working directory. This is context isolation,
not a guarantee of read isolation from the host filesystem. Model selection defaults to Codex's CLI default;
`--model` pins a specific accessible model. The runner requests low,
medium or high reasoning effort based on deterministic evidence complexity.
CLI usage metrics are retained when the JSON event stream provides them.
Normal local CLI permissions are required; the nested CLI could not initialize
in the restricted desktop agent environment. If the CLI reports
`failed to decode models response` (for example, an unknown reasoning-effort
variant `max`), the bundled CLI is incompatible with the current model
catalog. Install a current standalone CLI from a normal terminal:

```sh
npm install -g @openai/codex@latest
codex --version
python3 -B station_benchmark/codex_batch.py run --codex "$(command -v codex)" --retry --workers 1 --max-calls 1
# Once a single worker succeeds, resume the remainder:
python3 -B station_benchmark/codex_batch.py run --codex "$(command -v codex)" --retry --workers 8 --max-calls 128
```

Catalog decoding failures now stop launching new jobs immediately; in-flight
workers are allowed to finish. Previously collected predictions are preserved.

Native fresh-context agents can use the equivalent work directory:

```text
outputs/benchmark/codex-batch-001/<complex-id>/
```

Read `task.md` and `summary.json` first; inspect the unmodified full
`evidence.json` or `plan.svg` only where needed. The summary deduplicates
identical track coordinate arrays within the complex, retaining parent and
track IDs; includes bearings, track bounds, sampled nearest track distances,
portal coordinates, equipment and schedule constraints; and does not make
topology decisions. A summary may omit detail, so the raw evidence remains
authoritative. Native agents share the surrounding workspace: isolation is
instruction-level, not a read-access boundary. Each must write only
`prediction.json` in its assigned directory.

```sh
python3 -B station_benchmark/codex_batch.py collect
python3 -B station_benchmark/codex_batch.py status --next 12
```

The collector checks unchanged inputs, station identity, JSON contract, and
references to input IDs, but **does not evaluate factual correctness or
compare with existing reviews**. Invalid outputs remain in the ignored
worker directory for diagnosis; move them aside before retrying. No batch
prediction is published into the station or solver graph. Each accepted
prediction is explicitly recorded as an unverified hypothesis.

### Batch 002: finish the frozen citywide inventory

Batch 002 is the exact 290-complex deferred queue from completed Batch 001.
It excludes the six pilot complexes and all 128 collected Batch 001
complexes. Preparation checks the prior manifest's partition of the inventory,
revalidates every prior batch prediction against the current evidence and
checks its receipt digest. It preserves the original worker inputs and
predictions. A digest of Batch 001's manifest is recorded in Batch 002.
The following is safe to rerun with unchanged inputs:

```sh
python3 -B station_benchmark/codex_batch.py \
  --batch data/inference/benchmark/codex-batch-002 \
  --work outputs/benchmark/codex-batch-002 \
  prepare outputs/coverage/reconstruction-citywide \
  --remaining-from data/inference/benchmark/codex-batch-001
```

Use the same explicit batch/work directories for every operation (otherwise
the CLI defaults to Batch 001):

```sh
python3 -B station_benchmark/codex_batch.py \
  --batch data/inference/benchmark/codex-batch-002 \
  --work outputs/benchmark/codex-batch-002 \
  run --workers 8 --max-calls 290

python3 -B station_benchmark/codex_batch.py \
  --batch data/inference/benchmark/codex-batch-002 \
  --work outputs/benchmark/codex-batch-002 \
  status --next 12
```

Use `run --retry --workers 8 --max-calls 290` with the same global
arguments if failures remain. `--max-calls` now caps the number of eligible
jobs dispatched per invocation (rather than merely documenting a cap).
Start with a smaller value if desired. Batch 002 uses the same task contract
and blind evidence exporter as Batch 001. All submissions remain unverified.

See [connectivity repair plan](connectivity-repair-plan.md) for the targeted
audit after the initial batches.
