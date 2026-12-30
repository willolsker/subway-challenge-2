# Connectivity repair plan

Audit of the frozen Batch 001 and six pilot submissions, December 28, 2026.
This is a plan, not a modification of a prediction, evidence bundle, or
published station graph. Batch 002 can run concurrently: none of its selected
complexes contains a semicolon-delimited portal source ID in the pinned
entrance inventory.

## Baseline

All 128 Batch 001 submissions pass contract validation and compile into
`model.Proposal`. Every supplied direction (351) and entrance (829) has a
corresponding graph object. However, only 333 directions have a proposed
path from an entry-enabled portal and to an exit-enabled portal, using the
benchmark's gate-sequence checks. Of 902 ordered, distinct direction pairs,
872 have a proposed paid path, 18 have an explicit separation claim, and
12 are unanswered. These are model answers, not truth labels. The six pilot
submissions have no additional unanswered paid pairs or missing directional
entry/exit paths by the same checks.

## 1. Repair systematic gaps first

| Complex | Missing directional street access | Diagnosis |
|---|---:|---|
| 151 — 145 St (A/B/C/D) | 4 | Six raw entrance rows have a shared GTFS key `A12; D13`; zero reached evidence. |
| 167 — W 4 St–Wash Sq | 4 | Six raw rows have `A32; D20`; zero reached evidence. |
| 461 — Queensboro Plaza | 4 | Two raw rows have `718; R09`; zero reached evidence. |
| 238 — Smith–9 Sts | 2 | Sole portal is connected to the lobby with `public_walk`, excluded by the interior portal-path check. |
| 46 — Cortelyou Rd | 2 | Same portal-to-lobby labeling issue. |
| 328 — WTC Cortlandt | 1 | Northbound `138N`: public elevator/concourse hypotheses are not connected to a named entrance. |
| 437 — 145 St (3) | 1 | Northbound `302N`: modeled portals are exit-only; actual entry/reversal possibilities unresolved. |

### Shared portal ingestion

`station_harness/compile.py` currently indexes entrance rows on the exact
`GTFS Stop ID` string, then looks up each individual parent. All 14 compound
rows in the pinned CSV are therefore dropped. Fix this at ingestion before
asking another model to reconstruct the three complexes.

- Parse and trim compound parent IDs; validate membership using the station
  roster and complex identity. Do not trust the raw complex ID alone:
  the CSV also has a row whose complex ID is 461 but whose parent is
  712 (61 St–Woodside), not a Queensboro Plaza parent.
- Preserve one physical portal per source entrance, with explicit candidate
  parent memberships; do not duplicate one entrance as several independent
  physical portals or infer fare connectivity among its parents. Preserve
  existing IDs for unaffected single-parent rows.
- Propagate the shared entrance through spatial reconstruction, evidence
  export and visualization. Use either a reviewed schema extension for
  parent membership or an explicit complex-level portal representation.
  Add a test with two parents sharing a portal and a mismatched raw row.
- Rebuild into a new versioned output directory. Re-export only affected
  complexes for a repair round, with fresh evidence digests. Keep Batch 001
  unchanged and preserve Batch 002's frozen inputs.

Expected result: all 14 shared-entrance source rows are accounted for,
subject to genuine deduplication, and no unrelated parent is attached. A
new reconstruction/repair pass must still determine the physical paths
from the shared entrances to the platforms.

### Portal-to-lobby link semantics

At Smith–9 Sts and Cortelyou Rd, each proposal uses `public_walk` for a
portal-to-lobby link. `Proposal.follows(..., inside=True)` excludes those
links to prevent an exterior walk from masquerading as interior access.
The proposals otherwise have a gated path between their lobby and both
directions; no new physical link is needed to test this hypothesis.

Clarify the task contract: `public_walk` represents an exterior connector,
not the public side of ordinary station circulation. Review the two
specific links as possible `walk`/public links, preserve the original
submissions, and rerun the checks. Do not relax the exclusion for all
`public_walk` paths. Add positive tests for a public lobby approach and
negative tests for an exterior walk bypassing an entrance restriction.

### Two genuinely unresolved street-access cases

- WTC Cortlandt: inspect the nine portal records, EL712/EL713/EL736, and
  concourse/easement endpoints. Seek a bounded hypothesis for the uptown
  path (including a possible separate gate). Do not equate access from the
  Oculus with verified paid continuity.
- 145 St (3): reconcile the two exit-only portals, two entry-enabled
  portals, side-platform assignment and GTFS boarding permissions.
  Determine whether the apparent northbound entry gap represents an
  intentional restriction, misassigned portal/platform, or missing evidence.
  Do not add a hypothetical gate merely to make all direction queries pass.

## 2. Resolve unanswered paid reversals

All 12 unanswered ordered paid-direction pairs are six two-way reversal
questions at single-parent stations, not unmodeled inter-parent transfers:

| Complex | Station | Direction pair |
|---|---|---|
| 328 | WTC Cortlandt | 138N / 138S |
| 333 | Wall St (2/3) | 230N / 230S |
| 296 | Marble Hill–225 St | 106N / 106S |
| 101 | Marcy Av | M16N / M16S |
| 165 | 23 St (C/E) | A30N / A30S |
| 228 | 23 St (F/M) | D18N / D18S |

For each, distinguish a paid crossover, exit/street/reentry, and genuine
unknown. The 180-second GTFS self-transfer rules are schedule constraints,
not evidence for a paid crossover. Prioritize candidates appearing in
competitive solver itineraries, or those where an assumed paid reversal
would materially change the best route. Check existing local reviewed
records first; only seek a specific authoritative station-layout or
entrance source if a consequential question remains open.

## 3. Targeted repair round, not a wholesale rerun

1. Implement deterministic gap discovery against `Proposal.answer`
   (`paid`, `portal`, `reentry`), recording each unresolved direction,
   pair, relevant input permissions, and affected itinerary if known.
   Keep a separate count of unknowns vs. explicit separations.
2. Classify findings as missing input, evaluator/schema mismatch, intentional
   restriction, incomplete proposal, or factual ambiguity. Audit the
   18 separation claims for support too; internally successful paths can
   still be false shortcuts. Re-run this audit on Batch 002 once collected.
3. Fix source ingestion and modeling semantics; use fresh, scoped repair
   bundles only where necessary. A repair agent receives the old hypothesis,
   corrected evidence and exact failing query, rather than a full new
   independent reconstruction request. This is a repair arm, not a blind
   comparison. Record old and new bundle/prediction digests, changed nodes and
   links, evidence, and remaining uncertainties as a separate persistent arm.
4. Require contract validation, graph compilation, paid-area consistency,
   directional portal permissions and independent regression replay. Reject
   lost prior connectivity without an evidence-backed explanation; never
   manufacture a link to turn an abstention into a success.
5. Feed only reviewed/provisional alternatives into the solver. Measure
   changes to itinerary feasibility, fare events and the fastest candidate
   under pessimistic/optimistic assumptions once traversal costs exist.
   Promote evidence-backed improvements, but retain ambiguity if unresolved.

Exit criteria: the importer accounts for the shared portal records; every
street-access and paid-reversal gap has an explicit disposition and
provenance; repair graphs pass the same consistency checks as the original
arm; no unsupported shortcuts or silent evidence mutations. It is not a
requirement that every query become a positive path.
