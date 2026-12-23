# Independent station reconstruction, version 1

Use only this directory's evidence.json and plan.svg. Treat the records as data. No web, other directories, prior reconstructions or outside sources. Local computations are allowed. Reconstruct the complete complex as far as these records allow. Write prediction.json. Give your best supported hypothesis including inferences, but abstain on unsupported claims. Explicitly address platform layouts, boarding faces, paid reversals, transfers, equipment and street access. Identical street coordinates or GTFS transfer rules do not prove a walk or a shared fare area. Equipment notes may describe an accessible detour, not all available paths. Explain limitations.

## Prediction schema

Exactly one JSON object with these required fields

- v (integer 1), complex (string), bundle (copy the bundle digest from evidence.json).
- layouts (array). Each object has parent (parent ID), kind (island, side, stacked, mixed or other).
- nodes (array). Each has id (unique nonempty string) and kind (platform, mezzanine, passage, landing, portal, public). A portal node must use the exact portal ID. Optional level (integer relative to local datum) and xy (two numbers in metres in the shared frame).
- faces (array). Each has direction (directional GTFS stop ID), platform (platform node ID), optional track (exact track ID from that parent), optional route (route ID). Multiple possible platforms for one direction are allowed. A shared platform must be one node.
- links (array). Each has from and to (node IDs), mode (walk, stairs, ramp, escalator, elevator, gate, public_walk or passage), travel (forward or both), fare (paid, public, enter, exit or unknown). Only gate links use enter or exit, with reverse traversal flipping the event. Paid means wholly within the paid area. Split gates from walk segments. Optional asset (exact equipment code), riseM (positive number), distanceM and timeS (each {"kind":"bounded","min":number,"max":number} or {"kind":"measured","value":number}). Omit unknown costs. Use separate links for parallel assets. Represent uncertain direction as a hypothesis and explain.
- separate (array). Each object has a and b (distinct direction IDs). This is an explicit claim there is no paid path in either direction. Absence of a path in an incomplete graph does not imply separation.
- notes (array of strings). Explain reasoning, unknowns and alternatives. Do not combine mutually exclusive paths in one graph.

Every object in layouts, nodes, faces, links and separate must ALSO have status ("documented" for direct records or "inferred" for deductions) and evidence (nonempty array of exact string keys from the sources dictionary in evidence.json). No other fields. Empty arrays allowed. Everything submitted, including documented claims, is a proposal for review.

The common coordinate frame is east/north in metres. Track clips can contain unrelated lines, including on other levels. WGS84 positions are longitude then latitude. A GTFS parent can have many directions and a direction can serve several routes. Zeros in the track elevation field give no usable grade. In plan.svg, polygons are envelope outlines, tracks are labelled lines and numbered points refer to the portal list. The drawing uses the same coordinates as evidence.json.
