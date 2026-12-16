# Grand St (L) station coverage pilot

Grand St in Brooklyn is complex 123 and GTFS parent L12. It tests a common station shape with a consequential exception: two side platforms, six approaches, and separate fare areas for the two directions.

From the project root, using the existing harness dependencies and downloaded MTA files:

```sh
python3 station_harness/harness.py
python3 station_harness/pilots/grand_st/pilot.py
```

The first step regenerates the baseline. If `outputs/stations/stations.jsonl` already contains the unpatched Grand St record, run the second step alone. The pilot writes `grand-st-graph.json` to `outputs/grand-st-graph.json`. It uses no network or model calls. `--compiled` can point at a separate baseline directory, and `--out` can redirect the pilot result.

The station object inside the result uses the existing v1 graph tuples. Boarding IDs, evidence, track-fit diagnostics, and checks are alongside it. The reviewed fixture explains the reference used for this station. If the source inventory or its spatial fit changes, the replay fails for review.

| Approach | Expected destination |
|---|---|
| NE stair, SE stair, NE elevator EL785 | Manhattan / 8 Av, L12N |
| NW stair, SW stair, NW elevator EL786 | Canarsie–Rockaway Pkwy, L12S |

The existing notes worker extracted two descriptions. The pilot ties those assets to the nearest same-type entrance points, 4.94 m and 1.54 m away. It uses the directional elevator records to label the two active track candidates, then checks all six geometry assignments against the directional approach reference. The 3.37–3.44 m difference between the nearest and second-nearest tracks is a station-specific observation. The physical track IDs remain inferences. The MTA platform inventory documents side platforms and the accessibility page documents the elevator directions. The four stair assignments and separate fare areas use the published station layout and are cross-checked against independent entrance listings and the MTA asset alternate routes.

The replay tests entry, exit, opposite-platform access, and step-free access for each approach. It also tests reversal both ways. An opposite-direction street link is supplied only in the reversal test as a stand-in for a pedestrian router. That route must register one exit and one entry. The pilot graph contains logical fare boundaries per approach and leaves exact gate counts, gate/landing coordinates, walk times, and street routing unresolved. The graph counts physical boundary crossings and leaves the price or eligibility of reentry to a fare policy layer. Directional stop IDs follow the MTA convention and were cross-checked against a published schedule mirror. The replay does not ingest a GTFS archive.

## Scaling the workflow

1. **Build the master inventory from the service-date GTFS.** Join platform directions, normal train service and transfers to the MTA station/complex IDs, entrances, asset rows, envelopes and track candidates. Keep separate identities for a train's boarding event, its physical platform, and its enclosing fare area. Preserve the value and provenance of each input row. A GTFS transfer is a service constraint or candidate connection. An indoor shortcut, an outdoor walk, and a fare waiver each require distinct evidence.
2. **Classify station layouts in batches.** Start with MTA line-map tables and inventory/contract tables that cover a whole line at once. Build candidates for common cases such as an island with two directions, two side platforms with a crossover, and two side platforms with separate fare areas. Run the geometry joins in Python. Assign published topology only where independent evidence supports the connections. Keep the existing note extractions, where useful, as additional evidence.
3. **Fill consequential gaps in order.** Put missed boarding directions, transfers between lines, fare boundaries, terminal reversals and competitive walking shortcuts ahead of precise coordinates for every stair. Retrieve the smallest relevant source slice per issue. Open authoritative maps or as-built plans first, then dated photos or firsthand mapping where published records are sparse. Use a model for ambiguous prose and original plan crops. Ask for supported candidate IDs and source locations, and keep the graph edits in Python. Pin sources and cache results. Refer unresolved, high-impact cases to manual checking or timed walk surveys.
4. **Publish separate routing and evidence coverage.** Measure service-date complexes represented, boarding directions with usable endpoints, reviewed transfer/reversal and fare relationships, and paths with timed or bounded costs. Connect public entrances through a pedestrian route graph. Keep observed, inferred, and unknown values separate. In the solver, test candidate routes under time ranges and uncertain-edge scenarios, and promote competitive unknowns to the review queue. Full challenge coverage means every required stop is represented and can be visited by a validated route. It does not require every stair or passage to be surveyed, but unverified shortcuts can still affect an optimality claim.

After this single acceptance test, the next implementation gate is a within-line batch, with independently checked examples of a shared island and a station with an in-fare crossover. Those cases can catch a rule that overfits the two separated areas at Grand St. Follow with an interchange and an out-of-fare connector before scaling to all complexes.
