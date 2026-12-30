"""Compile cautious, versioned transfer estimates from benchmark proposals."""
from dataclasses import dataclass
from heapq import heappop, heappush
from pathlib import Path
import sys

from graph import Movement
from routing import cost_at

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "station_benchmark"))


@dataclass(frozen=True)
class InferredMovement(Movement):
    complexId: str = ""
    predictionHash: str = ""
    batch: str = ""
    fromPlatform: str = ""
    toPlatform: str = ""


def bounds(edge):
    if edge["timeS"] is not None:
        return cost_at(edge["timeS"], "min"), cost_at(edge["timeS"], "max")
    if edge["distanceM"] is not None:
        return cost_at(edge["distanceM"], "min") / 1.6, cost_at(edge["distanceM"], "max") / .85
    return {"stairs": (12, 65), "ramp": (10, 55), "escalator": (12, 65),
            "elevator": (25, 100), "gate": (4, 18), "public_walk": (30, 180),
            "passage": (8, 75), "walk": (8, 75)}.get(edge["mode"], (8, 75))


def path_for(proposal, start, end, events):
    """Find one time-bounded directed path with an exact fare-event sequence."""
    pending = [(0, start, 0)]
    best = {(start, 0): 0}
    parents = {}
    while pending:
        cost, node, stage = heappop(pending)
        state = node, stage
        if cost != best[state]:
            continue
        if state == (end, len(events)):
            path = []
            while state != (start, 0):
                state, edge = parents[state]
                path.append(edge)
            return list(reversed(path))
        for edge in proposal.known.arcs[node]:
            event = edge["gateEvent"]
            if event:
                if stage == len(events) or event != events[stage]:
                    continue
                new_stage = stage + 1
            else:
                # Between exit and entry, only explicitly public links.
                if edge["fare"] != ("public" if stage == 1 else "paid"):
                    continue
                new_stage = stage
            next_state = edge["to"], new_stage
            weight = cost + bounds(edge)[1]
            if weight < best.get(next_state, float("inf")):
                best[next_state] = weight
                parents[next_state] = state, edge
                heappush(pending, (weight, *next_state))
    return None


def integrate(graph, *, root=ROOT):
    from proposals import selected_proposals
    entries, skipped = selected_proposals(root)
    counts = {"proposals": 0, "paid": 0, "reentry": 0, "separatedFallback": 0,
              "ambiguous": 0, "skipped": len(skipped)}
    versions = {}
    for complex_id, (batch, bundle, prediction, proposal, digest) in entries.items():
        directions = [d for d, row in graph.directions.items() if row.get("complexId") == complex_id]
        if not directions or bundle["date"] != graph.service.get("physicalReferenceDate", graph.service.get("date")):
            continue
        counts["proposals"] += 1
        versions[complex_id] = {"batch": batch, "predictionHash": digest, "bundle": bundle["bundle"]}
        # Avoid direction-level shortcuts if different routes could use
        # different platforms, or if a route-specific claim omits a service.
        faces = {}
        for d in directions:
            candidates = [f for f in prediction["faces"] if f["direction"] == d]
            services = {s[0] for s in graph.directions[d].get("services", [])}
            covered = {f["route"] for f in candidates if "route" in f}
            platforms = {f["platform"] for f in candidates}
            if len(platforms) == 1 and (any("route" not in f for f in candidates) or services <= covered):
                faces[d] = next(iter(platforms))
        edge_lookup = {e["id"]: e for e in proposal.edges}
        graph.edges.update(edge_lookup)
        for u in directions:
            for v, old in list(graph.moves[u].items()):
                if v not in directions or old.source.startswith("reviewed"):
                    continue
                separated = (u, v) in proposal.separate
                if u not in faces or v not in faces:
                    counts["ambiguous"] += 1
                    path, events = None, ()
                else:
                    events = ()
                    path = None if separated else path_for(proposal, faces[u], faces[v], events)
                    if path is None:
                        events = ("exit", "enter")
                        path = path_for(proposal, faces[u], faces[v], events)
                if path is None:
                    if separated:
                        graph.moves[u][v] = Movement(max(old.low, 110), max(old.high, 350),
                            "provisional_street", gates=("assumed exit", "assumed entry"),
                            evidence=old.evidence + ("explicit inferred separation",), floor=old.floor)
                        counts["separatedFallback"] += 1
                    continue
                costs = [bounds(edge) for edge in path]
                low = max(5, sum(x[0] for x in costs))
                high = max(25, sum(x[1] for x in costs), low)
                graph.moves[u][v] = InferredMovement(low, high,
                    "inferred_reentry" if events else "inferred_paid",
                    path=tuple(e["id"] for e in path), gates=events,
                    evidence=tuple(sorted({ref for e in path for ref in e["evidence"]} |
                                          {ref for f in prediction["faces"] if f["direction"] in (u, v)
                                           for ref in f["evidence"]})),
                    floor=old.floor, complexId=complex_id, predictionHash=digest, batch=batch,
                    fromPlatform=faces[u], toPlatform=faces[v])
                counts["reentry" if events else "paid"] += 1
    return {"counts": counts, "versions": versions, "skipped": skipped[:20]}
