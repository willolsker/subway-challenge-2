# Subway Challenge station coverage

The compiler ran offline for the L and the full NYCT subway inventory. The
requested service day was Tuesday, December 8, 2026 in New York, using normal
regular-feed service as the intended scenario. No archive covering that date
was available. The outputs therefore use the local MTA station inventory.
They can establish documented station paths, but scheduled direction counts,
dated train visits, and the continuous citywide itinerary are still unknown.

| Coverage | L | Citywide |
| --- | ---: | ---: |
| Local station IDs represented | 24 / 24 | 472 / 472 |
| Local GTFS parent records represented | 24 / 24 | 475 / 475 |
| Provisional directions mapped to boarding faces | 46 / 48 | 48 / 950 |
| Provisional directions with usable walk or transfer endpoints | 32 / 48 | 34 / 950 |
| Provisional directions with documented street access | 14 / 48 | 14 / 950 |
| Distinct station IDs with a usable endpoint | 16 / 24 | 17 / 472 |
| Interchange relationships verified | 1 / 10 | 2 / 115 |
| Within-stop reversal and fare relationships verified | 18 / 24 | 19 / 475 |
| Combined physical fare relationships verified | 19 / 34 | 21 / 590 |
| Checked routes with measured or bounded times | 0 / 34 | 0 / 38 |
| Checked routes with measured or bounded distances | 0 / 34 | 0 / 38 |
| Scheduled directions and dated ride-visitable stations | Unknown | Unknown |

The original inventory has 445 complexes, 496 constituent stop records and
135 complexes with equipment notes. Excluding 21 Staten Island Railway rows
gives 424 subway complexes and 475 parent records. West 4 St, 145 St and
Queensboro Plaza each have two distinct GTFS parents under one station ID.
Either parent can satisfy that station's visit in a dated run.

The L route's 24 stops are listed in the MTA normal-service reference. This
establishes the published through-service pattern. It does not confirm a trip
or platform assignment for the requested date. The provisional direction
denominator is two directional slots per local stop, including terminals.
A verified fare review can establish separate fare areas before an outside
reversal is surveyed. An interchange may verify a walk between physical
platforms even when a trip-specific boarding face remains unresolved.

| Evidence records | L | Citywide |
| --- | ---: | ---: |
| Observed | 45 | 47 |
| Inferred | 28 | 440 |
| Conflicting | 3 | 3 |
| Unknown | 9 | 116 |

The evidence counts cover claims, candidates, and interchange records. The
ranked queues also include missing boarding, fare and time work and contain
61 L items and 1,518 citywide items. Citywide topology has 270 reviewed
directed walking or boarding transitions. Proximity and track geometry are
retained as candidates. The default graph has no exploratory transitions.

## Verified routes

- **Grand St.** The pilot replay passed all 28 checks. All six approaches still
  map to the reviewed direction. The elevators provide step-free access to
  their respective faces. The paid-only graph rejects reversal in both
  directions. A separately sourced public crossing connects the two elevator
  entrances and records an exit followed by an entry. The published crossing
  uses both MTA alternate-route descriptions. Crossing time, curb access, and
  track IDs remain unmeasured, unverified, and inferred respectively.
- **Bedford Av and DeKalb Av.** Both directions connect on Bedford's island and
  via DeKalb's west paid mezzanine. Neither path crosses a fare gate. Wilson
  Av's reviewed circulation plan also establishes a paid reversal. Street
  access there is step-free toward Manhattan only.
- **Lorimer St–Metropolitan Av.** The L-to-G passage is usable on the verified
  in-fare graph. The step-free graph excludes the internal passage. The
  out-of-system accessible route and any reentry policy were left unresolved.
- **Penn Station.** Either direction through the W 33rd St public concourse
  registers an exit and an entry at the subway boundaries. Test fare policies
  with different prices preserve the same events. The concourse route has
  no measured costs. The graph retains the distinct local and express
  platforms and leaves their dated trip assignments unresolved.
- **Broadway Junction.** The L southbound side platform and usable island face
  leave a trip-dependent assignment unresolved. The compiler records the
  conflicting platform descriptions and withholds a unique station mapping.

## Remaining work that can change route choice

1. Pin the dated archive to establish the visited set, terminal boarding and
   arrival permissions, short turns, and transfer constraints. The optional
   supplemented scenario needs the archive captured for that service window.
2. Verify the citywide transfer spine. On the L, the most consequential
   remaining paths are Broadway Junction's A/C and J/Z connections, the 6 Av
   and Union Sq interchanges, the A/C/E transfer at 8 Av, and Myrtle–Wyckoff.
3. Recheck Livonia Av–Junius St pedestrian access and construction status for the
   chosen day. The MTA line map identifies an out-of-system transfer. The new
   direct bridge was still reported under construction in December 2026.
4. Time or bound the paths already accepted, including DeKalb, Grand St,
   Lorimer–Metropolitan, and the Penn concourse. Validate nearby portal matches
   such as the Rector St pair and the Lafayette Av–Fulton St pair before the
   solver considers competing street walks.

## Verification and reproduction

Seven acceptance tests passed, including a small synthetic GTFS archive with
calendar additions and removals, overnight times, ambiguous stop joins,
and a transfer constraint that creates no walking edge. Both offline batches
reproduced byte-for-byte. The legacy harness still reapplied the Penn cache,
and the standalone Grand St pilot passed all 28 checks. Neither production
run used a live model.

Run from the existing project directory with its local MTA downloads.

```sh
python3 station_harness/coverage_pipeline.py --date 2026-12-08 --feed-kind regular --route L --out station-output-coverage/l
python3 station_harness/coverage_pipeline.py --date 2026-12-08 --feed-kind regular --citywide --out station-output-coverage/citywide
python3 -B -m unittest discover -s station_harness -p test_coverage.py -v
```

The two output directories contain full graph, connector, source, relationship,
evidence and coverage records. To compile dated service, add `--gtfs
/path/to/gtfs_subway.zip`. The compiler requires the existing local MTA inputs
listed in the harness README. Their exact fingerprints are in each
`sources.json`.
