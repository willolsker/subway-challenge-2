"""Indexed boarding opportunities and reusable ride coverage masks."""
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass

from solve import Leg


@dataclass
class BoardIndex:
    trips: list
    departures: list
    board: int
    spans: tuple


class RideIndex:
    def __init__(self, graph):
        self.graph = graph
        self.bits = {target: 1 << i for i, target in enumerate(sorted(graph.required))}
        self.full = (1 << len(self.bits)) - 1
        groups = defaultdict(list)
        neighbors = defaultdict(set)
        for trip in graph.trips.values():
            groups[trip.route, trip.calls].append(trip)
        self.boards = defaultdict(list)
        for (_, calls), trips in groups.items():
            call_bits = [
                self.bits.get(graph.targets.get(stop), 0) if pickup == 0 or dropoff == 0 else 0
                for stop, pickup, dropoff, _ in calls
            ]
            for a, b in zip(calls, calls[1:]):
                u, v = graph.targets.get(a[0]), graph.targets.get(b[0])
                if u and v and u != v:
                    neighbors[u].add(v)
                    neighbors[v].add(u)
            for i, (stop, pickup, _, _) in enumerate(calls[:-1]):
                if pickup:
                    continue
                ordered = sorted(trips, key=lambda t: (t.times[i][1], t.id))
                coverage = call_bits[i]
                spans = []
                for j in range(i + 1, len(calls)):
                    coverage |= call_bits[j]
                    if calls[j][2] == 0:
                        spans.append((j, calls[j][0], coverage))
                if spans:
                    self.boards[stop].append(BoardIndex(
                        ordered, [t.times[i][1] for t in ordered], i, tuple(spans)))
        self.terminals = sum(self.bits[t] for t in self.bits if len(neighbors[t]) == 1)
        # Add possible transfer movements only for a search-ranking hint.
        # This is not an admissible timetable lower bound.
        for u, moves in graph.moves.items():
            a = graph.targets.get(u)
            for v in moves:
                b = graph.targets.get(v)
                if a and b and a != b:
                    neighbors[a].add(b)
                    neighbors[b].add(a)
        self.rings = {}
        for target in self.bits:
            frontier, seen, rings = {target}, set(), []
            while frontier:
                rings.append(sum(self.bits[t] for t in frontier))
                seen.update(frontier)
                frontier = {v for u in frontier for v in neighbors[u]} - seen
            self.rings[target] = tuple(rings)

    def distance_hint(self, platform, coverage):
        remaining = self.full ^ coverage
        if not remaining:
            return 0
        rings = self.rings.get(self.graph.targets.get(platform), ())
        return next((i for i, ring in enumerate(rings) if ring & remaining), len(rings))

    def rides(self, platform, ready, *, initial=False, launch_end=None, per_pattern=2):
        """Yield exact trip intervals, including rides with no new targets.

        Keep several next departures per pattern (later trips may overtake).
        No claim of exhaustive enumeration is made with this bounded choice.
        """
        moves = ((platform, None),) if initial else self.graph.moves[platform].items()
        for stop, move in moves:
            walking = 0 if move is None else move.duration(self.graph.crowd)
            available = ready + walking
            for index in self.boards.get(stop, ()):
                pos = bisect_left(index.departures, available)
                for trip in index.trips[pos:pos + per_pattern]:
                    dep = trip.times[index.board][1]
                    if initial and launch_end is not None and dep > launch_end:
                        break
                    margin = None if initial else dep - available
                    for j, endpoint, mask in index.spans:
                        yield Leg(trip.id, index.board, j), endpoint, dep, trip.times[j][0], mask, margin
