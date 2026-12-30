"""Bounded timetable-aware beam search, with inspectable partial incumbents."""
from collections import Counter
from dataclasses import dataclass
from heapq import nsmallest
from functools import lru_cache
from time import monotonic
from typing import Optional

from candidates import RideIndex
from solve import Leg, replay, solve as greedy_solve


@dataclass(frozen=True)
class State:
    platform: str
    arrival: int
    first_departure: Optional[int]
    visited: int
    risk: float = 0
    parent: Optional["State"] = None
    leg: Optional[Leg] = None
    strategy: str = "beam"

    @property
    def elapsed(self):
        return 0 if self.first_departure is None else self.arrival - self.first_departure

    @property
    def ready(self):
        state = self
        while state.parent is not None:
            state = state.parent
        return state.arrival

    def itinerary(self):
        legs = []
        state = self
        while state.leg is not None:
            legs.append(state.leg)
            state = state.parent
        return list(reversed(legs)), state.platform


@dataclass(frozen=True)
class Config:
    width: int = 48
    max_seconds: float = 60
    max_depth: int = 240
    launch_window: int = 3600
    per_pattern: int = 2
    per_parent: int = 48
    station_seconds: float = 440
    terminal_seconds: float = 450
    target_margin: float = 45
    margin_weight: float = 2
    reposition_seconds: float = 120
    seed_incumbent: bool = True
    rollout_interval: int = 5


def seeds(graph):
    longest = sorted(graph.trips.values(), key=lambda t: (-len(t.calls), t.id))
    origins = list(dict.fromkeys(t.calls[0][0] for t in longest if t.calls[0][1] == 0))
    outer = ("101S", "A65N", "H11N", "701S", "L29N", "D43N", "204S", "G05S", "R45N")
    return [p for p in dict.fromkeys((*outer, *origins[:18]))
            if p in graph.directions and graph.directions[p]["canBoard"]]


def search(graph, ready, starts, config=Config(), *, checkpoint=None, cancelled=lambda: False,
           index=None, prefixes=(), incumbent=None, launch_end=None, end_time=None, elapsed_bound=None):
    """Return best valid prefix and complete incumbent, not an optimality proof.

    Each action is a whole ride. Through-rides are represented without a
    transfer; consecutive legs of the same trip are deliberately disallowed.
    Earlier arrival dominates only for equal platform, coverage and launch
    time (and equal last trip, since that constrains the next action).
    """
    start_clock = monotonic()
    index = index if index is not None else RideIndex(graph)
    count = len(index.bits)
    terminal_count = index.terminals.bit_count() if hasattr(int, "bit_count") else bin(index.terminals).count("1")
    pop = (lambda n: n.bit_count()) if hasattr(int, "bit_count") else lru_cache(maxsize=65536)(lambda n: bin(n).count("1"))
    distance_hint = lru_cache(maxsize=65536)(index.distance_hint)

    def score(s):
        return (s.elapsed + config.station_seconds * (count - pop(s.visited))
                + config.terminal_seconds * (terminal_count - pop(s.visited & index.terminals)) + s.risk
                + config.reposition_seconds * distance_hint(s.platform, s.visited))

    def order(s):
        return (score(s), -pop(s.visited), s.arrival, s.platform)

    beam = list(prefixes) or [State(s, ready, None, 0) for s in dict.fromkeys(starts)]
    if any(s.ready != ready for s in beam):
        raise ValueError("Prefixes must belong to the round launch window")
    if not beam:
        raise ValueError("No boarding seeds")
    best_partial = max((s for s in beam if s.leg is not None and s.visited != index.full),
                       key=lambda s: (pop(s.visited), -s.elapsed, -s.risk), default=None)
    launch_end = ready + config.launch_window if launch_end is None else min(launch_end, ready + config.launch_window)
    best_complete = incumbent
    expanded = generated = depth = 0
    last_emit = -float("inf")
    reason = "depth_limit"
    retained = {}

    def emit(force=False):
        nonlocal last_emit
        now = monotonic()
        if checkpoint and (force or now - last_emit >= 1):
            checkpoint({"depth": depth, "expanded": expanded, "generated": generated,
                        "beamSize": len(beam), "runtimeS": round(now - start_clock, 3),
                        "score": None if best_partial is None else round(score(best_partial), 2),
                        "frontierCoverage": max((pop(s.visited) for s in beam), default=0)},
                       best_partial, best_complete)
            last_emit = now

    def stop():
        if cancelled():
            return "cancelled"
        if monotonic() - start_clock >= config.max_seconds:
            return "time_limit"
        return None

    emit(True)
    def consider_completion(legs, seed, strategy):
        nonlocal best_complete
        if not legs:
            return
        report = replay(graph, legs, ready, (seed,))
        if report["missing"] or report["depart"] > launch_end or (end_time is not None and report["arrive"] >= end_time):
            return
        if best_complete and report["elapsedS"] >= best_complete.elapsed:
            return
        state = State(seed, ready, None, 0, strategy=strategy)
        for leg, record in zip(legs, report["legs"]):
            mask = sum(index.bits[target] for target in record["new"])
            transfer = record["transfer"]
            risk = 0 if not transfer else max(0, config.target_margin - transfer["marginS"]) * config.margin_weight
            state = State(record["to"], record["arrive"], report["depart"],
                          state.visited | mask, state.risk + risk, state, leg, strategy)
        best_complete = state
        emit(True)

    # A cheap constructive baseline provides a real incumbent, not a
    # synthesized route. Keep beam partials separate so progress remains
    # meaningful even when a complete greedy solution exists at startup.
    if config.seed_incumbent and not prefixes:
        for seed in starts:
            if stop():
                break
            consider_completion(greedy_solve(graph, ready, (seed,), extend=True, cancelled=lambda: bool(stop()), end_time=end_time), seed, "greedy")

    for depth in range(1, config.max_depth + 1):
        candidates = []
        for state in beam:
            reason_now = stop()
            if reason_now:
                reason = reason_now
                break
            expanded += 1
            children = {}
            improved_complete = False
            for leg, endpoint, dep, arr, mask, margin in index.rides(
                    state.platform, state.arrival, initial=state.leg is None,
                    launch_end=launch_end, per_pattern=config.per_pattern):
                if generated % 1024 == 0:
                    reason_now = stop()
                    if reason_now:
                        break
                # Remaining aboard is covered by the longer candidate from
                # the original boarding. Do not create a fake self-transfer.
                if end_time is not None and arr >= end_time:
                    continue
                if state.leg is not None and leg.trip == state.leg.trip:
                    continue
                visited = state.visited | mask
                child = State(endpoint, arr, dep if state.first_departure is None else state.first_departure,
                              visited, state.risk + (0 if margin is None else
                              max(0, config.target_margin - margin) * config.margin_weight), state, leg)
                generated += 1
                if visited == index.full:
                    if best_complete is None or (child.elapsed, child.arrival, child.risk) < (
                            best_complete.elapsed, best_complete.arrival, best_complete.risk):
                        best_complete = child
                        improved_complete = True
                    continue
                if best_partial is None or (-pop(visited), child.elapsed, child.risk) < (
                        -pop(best_partial.visited), best_partial.elapsed, best_partial.risk):
                    best_partial = child
                # An incumbent gives a safe elapsed-time bound on extensions.
                if (best_complete is not None and child.elapsed >= best_complete.elapsed) or (elapsed_bound is not None and child.elapsed >= elapsed_bound):
                    continue
                # A later train with identical coverage and endpoint is
                # rarely useful enough to consume the per-parent budget.
                key = (endpoint, visited)
                rank = order(child)
                previous = children.get(key)
                if previous is None or rank < previous[0]:
                    children[key] = rank, child
            candidates.extend(item[1] for item in nsmallest(config.per_parent, children.values(), key=lambda item: item[0]))
            emit(improved_complete)
            if reason_now:
                reason = reason_now
                break
        else:
            reason_now = None
        if reason_now:
            break
        # Deduplicate exact equivalent histories and retain directional diversity.
        next_beam = []
        by_platform = Counter()
        by_coverage = Counter()
        by_pair = Counter()
        overflow = []
        cap = max(2, config.width // 8)
        for child in sorted(candidates, key=order):
            key = (child.platform, child.visited, child.first_departure, child.leg.trip)
            front = retained.get(key, ())
            if any(t <= child.arrival and risk <= child.risk for t, risk in front):
                continue
            pair = (child.platform, child.visited)
            if (by_platform[child.platform] >= cap or by_coverage[child.visited] >= max(2, config.width // 8)
                    or by_pair[pair] >= 1):
                overflow.append(child)
                continue
            retained[key] = [(t, r) for t, r in front if not (child.arrival <= t and child.risk <= r)] + [(child.arrival, child.risk)]
            next_beam.append(child)
            by_platform[child.platform] += 1
            by_coverage[child.visited] += 1
            by_pair[pair] += 1
            if len(next_beam) >= config.width:
                break
        for child in overflow:
            if len(next_beam) >= config.width:
                break
            key = (child.platform, child.visited, child.first_departure, child.leg.trip)
            front = retained.get(key, ())
            if any(t <= child.arrival and risk <= child.risk for t, risk in front):
                continue
            retained[key] = list(front) + [(child.arrival, child.risk)]
            next_beam.append(child)
        beam = next_beam
        # Periodically complete a couple of distinct beam prefixes with the
        # cheap connection scanner. This yields real full candidates early
        # and can improve the incumbent before the beam reaches full coverage.
        if config.seed_incumbent and config.rollout_interval and depth % config.rollout_interval == 0 and beam:
            candidates = (beam[0], max(beam, key=lambda s: (pop(s.visited), -s.elapsed)))
            tried = set()
            for state in candidates:
                if stop() or state.visited in tried:
                    continue
                tried.add(state.visited)
                prefix, seed = state.itinerary()
                completion = greedy_solve(graph, ready, (seed,), extend=True, prefix=prefix, cancelled=lambda: bool(stop()), end_time=end_time)
                consider_completion(completion, seed, "beam_rollout")
        emit()
        if not beam:
            reason = "frontier_exhausted"
            break
    emit(True)
    return {"partial": best_partial, "complete": best_complete, "reason": reason,
            "frontier": tuple(beam), "expanded": expanded, "generated": generated}
