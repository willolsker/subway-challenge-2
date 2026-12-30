"""Branch-contracted Large Neighborhood Search (LNS) over dated GTFS timetables."""
from bisect import bisect_left
from collections import defaultdict
from heapq import heappop, heappush
from math import log, sqrt
from random import Random
from time import monotonic

from beam import State
from candidates import RideIndex
from graph import meters
from solve import Leg, public_targets, replay, solve as greedy_solve


def _pop(n):
    return n.bit_count() if hasattr(n, "bit_count") else bin(n).count("1")


def _target_coords(graph):
    """Map each required target id to one representative (lon, lat) coordinate."""
    coords = {}
    for d, target in graph.targets.items():
        if target in coords:
            continue
        parent = graph.directions[d]["parent"]
        loc = graph.stops.get(parent, {}).get("lonLat")
        if loc:
            coords[target] = loc
    return coords


def _target_degrees(graph):
    adj = defaultdict(set)
    for trip in graph.trips.values():
        calls = trip.calls
        for a, b in zip(calls, calls[1:]):
            u, v = graph.targets.get(a[0]), graph.targets.get(b[0])
            if u and v and u != v:
                adj[u].add(v)
                adj[v].add(u)
    return adj, {t: len(adj[t]) for t in graph.required}


class PairIndex:
    """Fast lookup of earliest catchable scheduled rides from stop u to stop v."""

    def __init__(self, graph):
        self.graph = graph
        buckets = defaultdict(list)
        # Group by exact trip pattern to avoid scanning redundant trips.
        patterns = defaultdict(list)
        for trip in graph.trips.values():
            patterns[trip.calls].append(trip)
        for calls, trips in patterns.items():
            # Keep sorted departure order per boarding index.
            n = len(calls)
            for i in range(n - 1):
                if calls[i][1] != 0:
                    continue
                u = calls[i][0]
                ordered = sorted(trips, key=lambda t: (t.times[i][1], t.id))
                for j in range(i + 1, n):
                    if calls[j][2] != 0:
                        continue
                    v = calls[j][0]
                    if u == v:
                        continue
                    key = (u, v)
                    bucket = buckets[key]
                    for trip in ordered:
                        bucket.append((trip.times[i][1], trip.times[j][0], trip.id, i, j))
        self.by_pair = {}
        self.deps = {}
        for key, items in buckets.items():
            # Keep Pareto-optimal rides only? Sort by dep and prune dominated later departures
            # is risky if later overtakes, so sort by dep and take small lookahead in query.
            items.sort(key=lambda x: (x[0], x[1]))
            self.by_pair[key] = items
            self.deps[key] = [x[0] for x in items]

    def earliest(self, u, v, ready, *, end_time=None, forbid_trip=None, lookahead=24):
        """Return earliest-arriving (dep, arr, Leg) from u to v departing >= ready."""
        items = self.by_pair.get((u, v))
        if not items:
            return None
        deps = self.deps[(u, v)]
        pos = bisect_left(deps, ready)
        best = None
        limit = min(len(items), pos + lookahead)
        for idx in range(pos, limit):
            dep, arr, trip_id, board, alight = items[idx]
            if end_time is not None and arr >= end_time:
                continue
            if forbid_trip is not None and trip_id == forbid_trip:
                continue
            if best is not None and dep > best[1]:
                break
            if best is None or arr < best[1]:
                best = (dep, arr, Leg(trip_id, board, alight))
        return best


class MacroGraph:
    """Contract degree-2 chains into atomic branch/line segments for TSP seeding."""

    def __init__(self, graph):
        self.graph = graph
        self.coords = _target_coords(graph)
        adj, deg = _target_degrees(graph)
        self.adj = adj
        self.deg = deg
        self.terminals = {t for t, d in deg.items() if d == 1}

        # Build static min-travel-time graph across targets (rail + transfer midpoints).
        edge_min = {}
        for trip in graph.trips.values():
            calls = trip.calls
            times = trip.times
            for i in range(len(calls) - 1):
                u = graph.targets.get(calls[i][0])
                v = graph.targets.get(calls[i + 1][0])
                if not u or not v or u == v:
                    continue
                dt = times[i + 1][0] - times[i][1]
                if dt is None or dt < 0:
                    continue
                key = (u, v) if u < v else (v, u)
                if key not in edge_min or dt < edge_min[key]:
                    edge_min[key] = dt
        # Include transfer edges (using modeled duration).
        transfer_min = {}
        for u_dir, moves in graph.moves.items():
            ut = graph.targets.get(u_dir)
            if not ut:
                continue
            for v_dir, move in moves.items():
                vt = graph.targets.get(v_dir)
                if not vt or vt == ut:
                    continue
                dt = move.duration(graph.crowd)
                key = (ut, vt) if ut < vt else (vt, ut)
                if key not in transfer_min or dt < transfer_min[key]:
                    transfer_min[key] = dt

        self.static_adj = defaultdict(dict)
        for (u, v), w in {**transfer_min, **edge_min}.items():
            prev = self.static_adj[u].get(v)
            if prev is None or w < prev:
                self.static_adj[u][v] = w
                self.static_adj[v][u] = w
        for (u, v), w in transfer_min.items():
            prev = self.static_adj[u].get(v)
            if prev is None or w < prev:
                self.static_adj[u][v] = w
                self.static_adj[v][u] = w

        # Contract maximal degree-2 chains between junctions (deg != 2) into macro-segments.
        self.segments = self._build_segments(adj, deg)
        self.target_to_seg = {}
        for seg_id, seg in enumerate(self.segments):
            for t in seg:
                self.target_to_seg[t] = seg_id

        # Compute centroid + representative anchor for each segment.
        self.seg_anchor = []
        self.seg_ends = []
        for seg in self.segments:
            self.seg_anchor.append(seg[len(seg) // 2])
            self.seg_ends.append((seg[0], seg[-1]))

        # Cache shortest-path distance between segment anchors (computed lazily).
        self._dist_cache = {}

    def _build_segments(self, adj, deg):
        # Include transfer neighbors only to split complexes cleanly? Keep rail-only
        # chains so each segment is rideable in a single sweep!
        visited = set()
        segments = []
        non_deg2 = [t for t in sorted(self.graph.required) if deg.get(t, 0) != 2]
        # Walk chains starting from non-degree-2 nodes.
        for start in non_deg2:
            nbrs = sorted(adj[start])
            if not nbrs:
                if start not in visited:
                    visited.add(start)
                    segments.append((start,))
                continue
            for nxt in nbrs:
                if nxt in visited and deg.get(nxt, 0) == 2:
                    continue
                if deg.get(nxt, 0) != 2:
                    if start not in visited:
                        visited.add(start)
                        segments.append((start,))
                    continue
                chain = [start]
                visited.add(start)
                prev, cur = start, nxt
                while cur not in visited and deg.get(cur, 0) == 2:
                    chain.append(cur)
                    visited.add(cur)
                    step = [x for x in adj[cur] if x != prev]
                    if not step:
                        break
                    prev, cur = cur, step[0]
                if cur not in chain and cur not in visited and deg.get(cur, 0) != 2:
                    # Leave junction as its own node if shared, just append if terminal.
                    if deg.get(cur, 0) == 1:
                        chain.append(cur)
                        visited.add(cur)
                segments.append(tuple(chain))
        # Handle any pure degree-2 cycles or leftovers.
        for t in sorted(self.graph.required):
            if t in visited:
                continue
            chain = [t]
            visited.add(t)
            cur = t
            while True:
                step = [x for x in sorted(adj[cur]) if x not in visited]
                if not step:
                    break
                cur = step[0]
                chain.append(cur)
                visited.add(cur)
            segments.append(tuple(chain))
        return segments

    def dist_from(self, target):
        cached = self._dist_cache.get(target)
        if cached is not None:
            return cached
        dists = {target: 0.0}
        pq = [(0.0, target)]
        while pq:
            d, u = heappop(pq)
            if d != dists[u]:
                continue
            for v, w in self.static_adj[u].items():
                nd = d + w
                if nd < dists.get(v, float("inf")):
                    dists[v] = nd
                    heappush(pq, (nd, v))
        self._dist_cache[target] = dists
        return dists

    def macro_tour(self, start_target, rng, *, randomized=True):
        """Return a 2-opt refined ordering of macro-segment IDs starting near start_target."""
        n = len(self.segments)
        if n <= 1:
            return list(range(n))
        start_seg = self.target_to_seg.get(start_target, 0)
        unvisited = set(range(n))
        unvisited.remove(start_seg)
        order = [start_seg]
        while unvisited:
            cur_seg = order[-1]
            cur_t = self.seg_anchor[cur_seg]
            dists = self.dist_from(cur_t)
            scored = []
            for s in unvisited:
                a, b = self.seg_ends[s]
                d = min(dists.get(a, 99999.0), dists.get(b, 99999.0), dists.get(self.seg_anchor[s], 99999.0))
                # Slightly prefer dead-end branches when nearby so they aren't stranded.
                if self.terminals & set(self.segments[s]):
                    d *= 0.78
                scored.append((d, s))
            scored.sort()
            pick = scored[0][1] if (not randomized or len(scored) == 1) else scored[min(len(scored) - 1, int(rng.random() ** 2.4 * min(4, len(scored))))][1]
            order.append(pick)
            unvisited.remove(pick)
        # Fast 2-opt using cached anchor distances.
        def seg_dist(i, j):
            a, b = self.seg_anchor[i], self.seg_anchor[j]
            return self.dist_from(a).get(b, 99999.0)
        improved = True
        passes = 0
        while improved and passes < 6:
            improved = False
            passes += 1
            for i in range(1, n - 2):
                for j in range(i + 2, n):
                    a, b, c = order[i - 1], order[i], order[j - 1]
                    d = order[j] if j < n else None
                    before = seg_dist(a, b) + (seg_dist(c, d) if d is not None else 0)
                    after = seg_dist(a, c) + (seg_dist(b, d) if d is not None else 0)
                    if after + 1 < before:
                        order[i:j] = reversed(order[i:j])
                        improved = True
        return order


def _extend_leg(graph, leg, remaining, end_time=None):
    """Extend a leg forward on the same trip through any remaining uncovered stops."""
    trip = graph.trips[leg.trip]
    end = leg.alight
    for i in range(end + 1, len(trip.calls)):
        stop, _, dropoff, _ = trip.calls[i]
        if dropoff == 0 and graph.targets.get(stop) in remaining:
            if end_time is None or trip.times[i][0] < end_time:
                end = i
    return Leg(leg.trip, leg.board, end)


def csa_to_targets(graph, start_time, start_stop, goal_targets, previous=None, *,
                   end_time=None, max_arrival=None, window_s=0, terminals=(),
                   branch_bonus=0, coverage_weight=0.0, all_remaining=None, rng=None):
    """Fast Connection Scan from (start_stop, start_time) to any target in goal_targets.

    When window_s == 0, returns the earliest-arriving valid path.
    When window_s > 0, evaluates rides arriving within t0 + window_s and picks
    the best score favoring multi-stop coverage and dead-end branch hits.
    """
    if not goal_targets:
        return ()
    ready = {}
    onboard = {}
    if previous is not None:
        trip = graph.trips[previous.trip]
        onboard[trip.id] = (previous.alight, previous.board, ())
        for stop, move in graph.moves[start_stop].items():
            ready[stop] = (start_time + move.duration(graph.crowd), ())
    else:
        ready[start_stop] = (start_time, ())
    # Also permit a single direct move from start_stop when previous is None?
    # Keep initial boarding on start_stop only (matching replay semantics).
    best_arr = None
    best_path = None
    best_score = float("inf")
    cutoff = max_arrival
    target_set = all_remaining if all_remaining is not None else goal_targets
    connections = graph.connections
    departures = graph.departures
    n_conn = len(connections)
    pos = bisect_left(departures, start_time)
    for idx in range(pos, n_conn):
        dep, key, i, arr, u, v = connections[idx]
        if end_time is not None and dep >= end_time:
            break
        if cutoff is not None and dep > cutoff:
            break
        if best_arr is not None and dep > best_arr + window_s:
            break
        if end_time is not None and arr >= end_time:
            continue
        if cutoff is not None and arr >= cutoff:
            continue
        state = onboard.get(key)
        trip = graph.trips[key]
        if state and state[0] == i:
            _, board, prefix = state
        elif trip.calls[i][1] == 0 and u in ready and ready[u][0] <= dep:
            _, prefix = ready[u]
            board = i
        else:
            continue
        j = i + 1
        onboard[key] = (j, board, prefix)
        if trip.calls[j][2] != 0:
            continue
        path = prefix + (Leg(key, board, j),)
        hit = public_targets(graph, trip, board, j) & goal_targets
        if hit:
            if window_s <= 0:
                if best_arr is None or arr < best_arr:
                    best_arr = arr
                    best_path = path
            else:
                if best_arr is None or arr < best_arr:
                    best_arr = arr
                # Score extended coverage on this same trip.
                ext = _extend_leg(graph, path[-1], target_set, end_time=end_time)
                ext_arr = trip.times[ext.alight][0]
                ext_new = public_targets(graph, trip, ext.board, ext.alight) & target_set
                dt = max(1, ext_arr - start_time)
                n_new = len(ext_new)
                bonus = branch_bonus if (terminals and (ext_new & terminals)) else 0
                if coverage_weight > 0:
                    sc = (dt - bonus) / (1.0 + coverage_weight * max(0, n_new - 1))
                else:
                    sc = dt - bonus
                if rng is not None:
                    sc *= rng.uniform(0.94, 1.06)
                if sc < best_score:
                    best_score = sc
                    best_path = (*path[:-1], ext)
        for stop, move in graph.moves[v].items():
            arrival = arr + move.duration(graph.crowd)
            if cutoff is not None and arrival > cutoff:
                continue
            prev_ready = ready.get(stop)
            if prev_ready is None or arrival < prev_ready[0]:
                ready[stop] = (arrival, path)
    return best_path or ()


def _append_patch(graph, legs, patch, remaining):
    if not patch:
        return remaining
    if legs and (patch[0].trip, patch[0].board) == (legs[-1].trip, legs[-1].board):
        legs.pop()
    legs.extend(patch)
    for leg in patch:
        remaining -= public_targets(graph, graph.trips[leg.trip], leg.board, leg.alight)
    return remaining


def smart_solve(graph, start_time, start_platform, *, prefix=(), end_time=None,
                window_s=600, branch_bonus=360, coverage_weight=0.5, terminals=(),
                rng=None, cancelled=lambda: False):
    """Coverage-and-branch-aware constructive solver using Connection Scan."""
    remaining = graph.required.copy()
    legs = list(prefix)
    for leg in legs:
        remaining -= public_targets(graph, graph.trips[leg.trip], leg.board, leg.alight)
    if legs:
        last = legs[-1]
        trip = graph.trips[last.trip]
        time, stop = trip.times[last.alight][0], trip.calls[last.alight][0]
    else:
        time, stop = start_time, start_platform
    while remaining and not cancelled():
        patch = csa_to_targets(
            graph, time, stop, remaining, legs[-1] if legs else None,
            end_time=end_time, window_s=window_s, terminals=terminals,
            branch_bonus=branch_bonus, coverage_weight=coverage_weight,
            all_remaining=remaining, rng=rng,
        )
        if not patch:
            break
        last = _extend_leg(graph, patch[-1], remaining, end_time=end_time)
        patch = (*patch[:-1], last)
        remaining = _append_patch(graph, legs, patch, remaining)
        trip = graph.trips[last.trip]
        time, stop = trip.times[last.alight][0], trip.calls[last.alight][0]
    return legs


def realize_macro_order(graph, macro, start_time, start_platform, order, *,
                        end_time=None, lookahead_segs=3, cancelled=lambda: False):
    """Turn a macro-segment ordering into a concrete, exact-timetable itinerary."""
    remaining = graph.required.copy()
    legs = []
    time, stop = start_time, start_platform
    # Build ordered list of segment target sets.
    pending = [set(macro.segments[s]) for s in order]
    while remaining and not cancelled():
        # Drop already-covered segments.
        pending = [s & remaining for s in pending if s & remaining]
        if not pending:
            break
        # Allow grabbing any of the next `lookahead_segs` segments to avoid rigid detours.
        goal = set()
        for seg in pending[:lookahead_segs]:
            goal |= seg
        patch = csa_to_targets(
            graph, time, stop, goal, legs[-1] if legs else None,
            end_time=end_time, window_s=0,
        )
        if not patch:
            patch = csa_to_targets(
                graph, time, stop, remaining, legs[-1] if legs else None,
                end_time=end_time, window_s=0,
            )
        if not patch:
            break
        last = _extend_leg(graph, patch[-1], remaining, end_time=end_time)
        patch = (*patch[:-1], last)
        remaining = _append_patch(graph, legs, patch, remaining)
        trip = graph.trips[last.trip]
        time, stop = trip.times[last.alight][0], trip.calls[last.alight][0]
    return legs


def legs_to_state(graph, index, ready, start, legs, config, strategy, *, launch_end=None, end_time=None):
    """Independently replay a leg list into a validated State chain."""
    if not legs:
        return None
    try:
        report = replay(graph, legs, ready, (start,))
    except ValueError:
        return None
    if launch_end is not None and report["depart"] > launch_end:
        return None
    if end_time is not None and report["arrive"] >= end_time:
        return None
    state = State(start, ready, None, 0, strategy=strategy)
    for leg, record in zip(legs, report["legs"]):
        mask = sum(index.bits[target] for target in record["new"])
        transfer = record["transfer"]
        risk = 0 if not transfer else max(0, config.target_margin - transfer["marginS"]) * config.margin_weight
        state = State(record["to"], record["arrive"], report["depart"],
                      state.visited | mask, state.risk + risk, state, leg, strategy)
    return state


def shift_suffix(graph, pairs, start_time, start_stop, prev_leg, suffix_legs, *, end_time=None, max_arrival=None):
    """Re-time a suffix of legs to the earliest catchable equivalent (u, v) rides."""
    if not suffix_legs:
        return []
    out = []
    time = start_time
    cur_stop = start_stop
    prev = prev_leg
    for leg in suffix_legs:
        trip = graph.trips[leg.trip]
        u = trip.calls[leg.board][0]
        v = trip.calls[leg.alight][0]
        # Compute earliest allowed boarding time at u.
        if prev is None:
            board_ready = time
            forbid = None
        else:
            move = graph.moves[cur_stop].get(u)
            if move is None:
                # Bridge via CSA to u's target if transfer no longer direct.
                u_target = graph.targets.get(u)
                if not u_target:
                    return None
                bridge = csa_to_targets(graph, time, cur_stop, {u_target}, prev,
                                        end_time=end_time, max_arrival=max_arrival)
                if not bridge:
                    return None
                out.extend(bridge)
                last = bridge[-1]
                lt = graph.trips[last.trip]
                time = lt.times[last.alight][0]
                cur_stop = lt.calls[last.alight][0]
                prev = last
                if cur_stop == u:
                    # Wait: if already at u on the bridge train, check remaining target.
                    continue
                move = graph.moves[cur_stop].get(u)
                if move is None:
                    return None
            board_ready = time + move.duration(graph.crowd)
            forbid = prev.trip
        if max_arrival is not None and board_ready >= max_arrival:
            return None
        cand = pairs.earliest(u, v, board_ready, end_time=end_time, forbid_trip=forbid)
        if cand is None:
            return None
        _, arr, new_leg = cand
        if max_arrival is not None and arr >= max_arrival:
            return None
        out.append(new_leg)
        time = arr
        cur_stop = v
        prev = new_leg
    return out


def _leg_new_targets(graph, legs):
    """Return list of newly covered target sets for each leg in order."""
    seen = set()
    news = []
    for leg in legs:
        cov = public_targets(graph, graph.trips[leg.trip], leg.board, leg.alight)
        n = cov - seen
        news.append(n)
        seen |= n
    return news, seen


def _merge_same_trip(legs):
    out = []
    for leg in legs:
        if out and leg.trip == out[-1].trip and leg.board == out[-1].alight:
            out[-1] = Leg(leg.trip, out[-1].board, leg.alight)
        elif out and (leg.trip, leg.board) == (out[-1].trip, out[-1].board):
            out[-1] = leg if leg.alight >= out[-1].alight else out[-1]
        else:
            out.append(leg)
    return out


def op_deadhead_bridge(graph, pairs, legs, start, ready, rng, *, end_time=None, max_arrival=None):
    """Remove a contiguous zero-new-station deadhead block and bridge directly via CSA."""
    news, _ = _leg_new_targets(graph, legs)
    dead = []
    i = 0
    while i < len(legs):
        if not news[i]:
            j = i
            while j < len(legs) and not news[j]:
                j += 1
            dead.append((i, j))
            i = j
        else:
            i += 1
    if not dead:
        return None
    # Bias toward longer-duration deadhead stretches.
    scored = []
    for i, j in dead:
        t0 = graph.trips[legs[i].trip].times[legs[i].board][1]
        t1 = graph.trips[legs[j - 1].trip].times[legs[j - 1].alight][0]
        scored.append((t1 - t0, i, j))
    scored.sort(reverse=True)
    _, i, j = scored[rng.randrange(min(len(scored), 5))]
    # Optionally expand by 1 leg on left/right to let CSA pick a better line transfer.
    if i > 0 and rng.random() < 0.45:
        i -= 1
    if j < len(legs) and rng.random() < 0.35:
        j += 1
    prefix = list(legs[:i])
    suffix = list(legs[j:])
    covered = set()
    for l in prefix:
        covered |= public_targets(graph, graph.trips[l.trip], l.board, l.alight)
    for l in suffix:
        covered |= public_targets(graph, graph.trips[l.trip], l.board, l.alight)
    missing = graph.required - covered
    if prefix:
        lt = graph.trips[prefix[-1].trip]
        t_cur = lt.times[prefix[-1].alight][0]
        s_cur = lt.calls[prefix[-1].alight][0]
        prev = prefix[-1]
    else:
        t_cur, s_cur, prev = ready, start, None
    # Route through any missing targets first, then reconnect to suffix.
    mid = []
    rem = set(missing)
    while rem:
        patch = csa_to_targets(graph, t_cur, s_cur, rem, prev, end_time=end_time, max_arrival=max_arrival)
        if not patch:
            return None
        last = _extend_leg(graph, patch[-1], rem, end_time=end_time)
        patch = (*patch[:-1], last)
        _append_patch(graph, mid, patch, rem)
        lt = graph.trips[last.trip]
        t_cur, s_cur, prev = lt.times[last.alight][0], lt.calls[last.alight][0], last
    if suffix:
        next_u = graph.trips[suffix[0].trip].calls[suffix[0].board][0]
        next_target = graph.targets.get(next_u)
        # If suffix[0] isn't directly reachable from s_cur, bridge to it.
        if prev is not None and next_u not in graph.moves[s_cur] and next_target:
            bridge = csa_to_targets(graph, t_cur, s_cur, {next_target}, prev,
                                    end_time=end_time, max_arrival=max_arrival)
            if not bridge:
                return None
            mid.extend(bridge)
            lt = graph.trips[bridge[-1].trip]
            t_cur, s_cur, prev = lt.times[bridge[-1].alight][0], lt.calls[bridge[-1].alight][0], bridge[-1]
        tail = shift_suffix(graph, pairs, t_cur, s_cur, prev, suffix,
                            end_time=end_time, max_arrival=max_arrival)
        if tail is None:
            return None
    else:
        tail = []
    cand = _merge_same_trip(prefix + mid + tail)
    # Repair any accidentally missed targets cleanly at the end.
    _, seen = _leg_new_targets(graph, cand)
    if seen != graph.required:
        rem = graph.required - seen
        lt = graph.trips[cand[-1].trip] if cand else None
        t_cur = lt.times[cand[-1].alight][0] if lt else ready
        s_cur = lt.calls[cand[-1].alight][0] if lt else start
        prev = cand[-1] if cand else None
        while rem:
            patch = csa_to_targets(graph, t_cur, s_cur, rem, prev, end_time=end_time, max_arrival=max_arrival)
            if not patch:
                return None
            last = _extend_leg(graph, patch[-1], rem, end_time=end_time)
            patch = (*patch[:-1], last)
            rem = _append_patch(graph, cand, patch, rem)
            lt = graph.trips[last.trip]
            t_cur, s_cur, prev = lt.times[last.alight][0], lt.calls[last.alight][0], last
    return cand


def op_tail_repair(graph, legs, start, ready, rng, terminals, *, end_time=None):
    """Keep a prefix of the itinerary and re-solve the tail with randomized smart_solve."""
    n = len(legs)
    if n < 6:
        return None
    # Bias cuts toward the back half and around big waits / zero-new legs.
    weights = []
    news, _ = _leg_new_targets(graph, legs)
    lo = max(1, int(n * 0.12))
    hi = n - 2
    for i in range(lo, hi):
        w = 1.0
        if not news[i]:
            w += 3.0
        if i > 0:
            prev_arr = graph.trips[legs[i - 1].trip].times[legs[i - 1].alight][0]
            dep = graph.trips[legs[i].trip].times[legs[i].board][1]
            if dep - prev_arr >= 420:
                w += 3.0
        weights.append(w)
    cut = rng.choices(range(lo, hi), weights=weights, k=1)[0]
    prefix = list(legs[:cut])
    mode = rng.random()
    if mode < 0.65:
        return smart_solve(
            graph, ready, start, prefix=prefix, end_time=end_time,
            window_s=rng.choice((300, 600, 900, 1200)),
            branch_bonus=rng.choice((0, 240, 480, 720)),
            coverage_weight=rng.choice((0.25, 0.5, 0.85, 1.2)),
            terminals=terminals, rng=rng,
        )
    else:
        return greedy_solve(graph, ready, (start,), extend=rng.random() < 0.8,
                            prefix=prefix, end_time=end_time)


def op_trim_endpoints(graph, legs, start, ready):
    """Trim redundant prefix/suffix rides or stops (e.g. mid-line start backtracking to terminal)."""
    if not legs:
        return ready, start, legs
    legs = list(legs)
    changed = False
    while len(legs) >= 1:
        def leg_targets(leg):
            trip = graph.trips[leg.trip]
            return {graph.targets[trip.calls[i][0]]
                    for i in range(leg.board, leg.alight + 1)
                    if trip.calls[i][0] in graph.targets}

        per_leg = [leg_targets(l) for l in legs]
        # 1. Drop redundant first leg or absorb it into an earlier boarding on leg 1.
        if len(legs) >= 2:
            rest = set().union(*per_leg[1:])
            only_first = per_leg[0] - rest
            t1 = graph.trips[legs[1].trip]
            if not only_first:
                legs = legs[1:]
                start = t1.calls[legs[0].board][0]
                ready = t1.times[legs[0].board][1]
                changed = True
                continue
            needed = set(only_first)
            board = None
            for i in range(legs[1].board - 1, -1, -1):
                stop, pickup, _, _ = t1.calls[i]
                tgt = graph.targets.get(stop)
                if tgt in needed:
                    needed.discard(tgt)
                if not needed and pickup == 0:
                    board = i
                    break
            if board is not None:
                legs = [Leg(legs[1].trip, board, legs[1].alight), *legs[2:]]
                start = t1.calls[board][0]
                ready = t1.times[board][1]
                changed = True
                continue

        # 2. Drop redundant last leg.
        if len(legs) >= 2:
            before = set().union(*per_leg[:-1])
            if not (per_leg[-1] - before):
                legs = legs[:-1]
                changed = True
                continue

        # 3. Trim redundant leading stops on legs[0].
        t0 = graph.trips[legs[0].trip]
        later = set().union(*per_leg[1:]) if len(legs) >= 2 else set()
        # Keep the earliest call needed to preserve any target not visited later in legs[0] or later legs.
        last_seen = {}
        for i in range(legs[0].board, legs[0].alight + 1):
            tgt = graph.targets.get(t0.calls[i][0])
            if tgt is not None:
                last_seen[tgt] = i
        must_at_or_before = min((pos for tgt, pos in last_seen.items() if tgt not in later),
                                default=legs[0].alight)
        new_board = legs[0].board
        for i in range(legs[0].board + 1, must_at_or_before + 1):
            if t0.calls[i][1] == 0:
                new_board = i
                break
        if new_board > legs[0].board:
            legs[0] = Leg(legs[0].trip, new_board, legs[0].alight)
            start = t0.calls[new_board][0]
            ready = t0.times[new_board][1]
            changed = True
            continue

        # 4. Trim redundant trailing stops on legs[-1].
        tn = graph.trips[legs[-1].trip]
        earlier = set().union(*per_leg[:-1]) if len(legs) >= 2 else set()
        first_seen = {}
        for i in range(legs[-1].board, legs[-1].alight + 1):
            tgt = graph.targets.get(tn.calls[i][0])
            if tgt is not None and tgt not in first_seen:
                first_seen[tgt] = i
        must_at_or_after = max((pos for tgt, pos in first_seen.items() if tgt not in earlier),
                               default=legs[-1].board)
        new_alight = legs[-1].alight
        for i in range(legs[-1].alight - 1, must_at_or_after - 1, -1):
            if tn.calls[i][2] == 0:
                new_alight = i
                break
        if new_alight < legs[-1].alight:
            legs[-1] = Leg(legs[-1].trip, legs[-1].board, new_alight)
            changed = True
            continue
        break
    return ready, start, legs


def op_relocate_block(graph, pairs, macro, legs, start, ready, rng, *, end_time=None, max_arrival=None):
    """Extract a 1-3 leg block and re-insert its targets at a better position in the tour."""
    n = len(legs)
    if n < 10:
        return None
    news, _ = _leg_new_targets(graph, legs)
    # Pick a block that actually covers something.
    candidates = [i for i in range(1, n - 2) if news[i]]
    if not candidates:
        return None
    i = rng.choice(candidates)
    length = rng.choice((1, 1, 2, 3))
    j = min(n - 1, i + length)
    removed_targets = set()
    for k in range(i, j):
        removed_targets |= news[k]
    if not removed_targets:
        return None
    # Determine remaining legs without [i:j] and pick candidate re-insertion points
    # geographically closest to the removed block.
    anchor = next(iter(removed_targets))
    anchor_loc = macro.coords.get(anchor)
    base_legs = list(legs[:i]) + list(legs[j:])
    # Compute distances from anchor to each gap k in base_legs.
    gap_scores = []
    for k in range(0, len(base_legs)):
        if k == i:
            continue
        stop = graph.trips[base_legs[k].trip].calls[base_legs[k].board][0]
        t = graph.targets.get(stop)
        loc = macro.coords.get(t) if t else None
        if anchor_loc and loc:
            d = meters(anchor_loc, loc)
        else:
            d = 99999.0
        gap_scores.append((d, k))
    if not gap_scores:
        return None
    gap_scores.sort()
    k = rng.choice([item[1] for item in gap_scores[:min(8, len(gap_scores))]])
    # Build (segment_A) + (removed_targets) + (segment_B) cleanly.
    if k < i:
        part1 = list(legs[:k])
        part2 = list(legs[k:i])
        part3 = list(legs[j:])
        chunks = [(part1, set()), (None, removed_targets), (part2, set()), (part3, set())]
    else:
        orig_k = k + (j - i)
        part1 = list(legs[:i])
        part2 = list(legs[j:orig_k])
        part3 = list(legs[orig_k:])
        chunks = [(part1, set()), (part2, set()), (None, removed_targets), (part3, set())]

    out = []
    covered = set()
    t_cur, s_cur, prev = ready, start, None
    for chunk_legs, target_set in chunks:
        if chunk_legs is not None:
            if not chunk_legs:
                continue
            if prev is None:
                # Re-start at chunk_legs[0] board stop (only valid if k==0, so keep start).
                tail = shift_suffix(graph, pairs, t_cur, s_cur, None, chunk_legs,
                                    end_time=end_time, max_arrival=max_arrival)
            else:
                first_u = graph.trips[chunk_legs[0].trip].calls[chunk_legs[0].board][0]
                if first_u not in graph.moves[s_cur]:
                    ft = graph.targets.get(first_u)
                    if not ft:
                        return None
                    bridge = csa_to_targets(graph, t_cur, s_cur, {ft}, prev,
                                            end_time=end_time, max_arrival=max_arrival)
                    if not bridge:
                        return None
                    for l in bridge:
                        covered |= public_targets(graph, graph.trips[l.trip], l.board, l.alight)
                    out.extend(bridge)
                    lt = graph.trips[bridge[-1].trip]
                    t_cur, s_cur, prev = lt.times[bridge[-1].alight][0], lt.calls[bridge[-1].alight][0], bridge[-1]
                tail = shift_suffix(graph, pairs, t_cur, s_cur, prev, chunk_legs,
                                    end_time=end_time, max_arrival=max_arrival)
            if tail is None:
                return None
            for l in tail:
                covered |= public_targets(graph, graph.trips[l.trip], l.board, l.alight)
            out.extend(tail)
        else:
            rem = set(target_set) - covered
            while rem:
                patch = csa_to_targets(graph, t_cur, s_cur, rem, prev,
                                        end_time=end_time, max_arrival=max_arrival)
                if not patch:
                    return None
                last = _extend_leg(graph, patch[-1], graph.required - covered, end_time=end_time)
                patch = (*patch[:-1], last)
                for l in patch:
                    cov = public_targets(graph, graph.trips[l.trip], l.board, l.alight)
                    covered |= cov
                    rem -= cov
                out.extend(patch)
                lt = graph.trips[last.trip]
                t_cur, s_cur, prev = lt.times[last.alight][0], lt.calls[last.alight][0], last
        if out:
            lt = graph.trips[out[-1].trip]
            t_cur, s_cur, prev = lt.times[out[-1].alight][0], lt.calls[out[-1].alight][0], out[-1]
    out = _merge_same_trip(out)
    rem = graph.required - covered
    while rem:
        patch = csa_to_targets(graph, t_cur, s_cur, rem, prev, end_time=end_time, max_arrival=max_arrival)
        if not patch:
            return None
        last = _extend_leg(graph, patch[-1], rem, end_time=end_time)
        patch = (*patch[:-1], last)
        rem = _append_patch(graph, out, patch, rem)
        lt = graph.trips[last.trip]
        t_cur, s_cur, prev = lt.times[last.alight][0], lt.calls[last.alight][0], last
    return out


def op_two_opt(graph, pairs, legs, start, ready, rng, *, end_time=None, max_arrival=None):
    """Reverse a contiguous slice of legs (by target-visit order) and re-realize."""
    n = len(legs)
    if n < 12:
        return None
    i = rng.randrange(1, n - 6)
    j = rng.randrange(i + 3, min(n - 1, i + 14))
    news, _ = _leg_new_targets(graph, legs)
    # Build ordered list of target groups from the reversed middle slice.
    mid_groups = [news[k] for k in range(j - 1, i - 1, -1) if news[k]]
    if len(mid_groups) < 2:
        return None
    out = list(legs[:i])
    covered = set()
    for l in out:
        covered |= public_targets(graph, graph.trips[l.trip], l.board, l.alight)
    lt = graph.trips[out[-1].trip]
    t_cur, s_cur, prev = lt.times[out[-1].alight][0], lt.calls[out[-1].alight][0], out[-1]
    for grp in mid_groups:
        rem = grp - covered
        while rem:
            patch = csa_to_targets(graph, t_cur, s_cur, rem, prev, end_time=end_time, max_arrival=max_arrival)
            if not patch:
                return None
            last = _extend_leg(graph, patch[-1], graph.required - covered, end_time=end_time)
            patch = (*patch[:-1], last)
            for l in patch:
                cov = public_targets(graph, graph.trips[l.trip], l.board, l.alight)
                covered |= cov
                rem -= cov
            out.extend(patch)
            lt = graph.trips[last.trip]
            t_cur, s_cur, prev = lt.times[last.alight][0], lt.calls[last.alight][0], last
    suffix = list(legs[j:])
    if suffix:
        first_u = graph.trips[suffix[0].trip].calls[suffix[0].board][0]
        if first_u not in graph.moves[s_cur]:
            ft = graph.targets.get(first_u)
            if not ft:
                return None
            bridge = csa_to_targets(graph, t_cur, s_cur, {ft}, prev, end_time=end_time, max_arrival=max_arrival)
            if not bridge:
                return None
            for l in bridge:
                covered |= public_targets(graph, graph.trips[l.trip], l.board, l.alight)
            out.extend(bridge)
            lt = graph.trips[bridge[-1].trip]
            t_cur, s_cur, prev = lt.times[bridge[-1].alight][0], lt.calls[bridge[-1].alight][0], bridge[-1]
        tail = shift_suffix(graph, pairs, t_cur, s_cur, prev, suffix,
                            end_time=end_time, max_arrival=max_arrival)
        if tail is None:
            return None
        for l in tail:
            covered |= public_targets(graph, graph.trips[l.trip], l.board, l.alight)
        out.extend(tail)
    out = _merge_same_trip(out)
    rem = graph.required - covered
    while rem:
        patch = csa_to_targets(graph, t_cur, s_cur, rem, prev, end_time=end_time, max_arrival=max_arrival)
        if not patch:
            return None
        last = _extend_leg(graph, patch[-1], rem, end_time=end_time)
        patch = (*patch[:-1], last)
        rem = _append_patch(graph, out, patch, rem)
        lt = graph.trips[last.trip]
        t_cur, s_cur, prev = lt.times[last.alight][0], lt.calls[last.alight][0], last
    return out


def op_retime(graph, pairs, index, legs, start, ready, rng, *, scenario=None, end_time=None, max_arrival=None):
    """Shift the launch time of an incumbent itinerary and re-time all legs."""
    offset = scenario["offset"] if scenario else 0
    first_dep = graph.trips[legs[0].trip].times[legs[0].board][1]
    shift = rng.choice((-7200, -3600, -1800, -900, -300, 300, 900, 1800, 3600, 7200))
    target_t = max(offset, min(offset + 86399, first_dep + shift))
    # Snap near an actual departure from start platform.
    times = []
    for board in index.boards.get(start, ()):
        pos = bisect_left(board.departures, target_t)
        times.extend(t for t in board.departures[max(0, pos - 1):pos + 2]
                     if offset <= t < offset + 86400)
    if times:
        target_t = min(times, key=lambda t: abs(t - target_t))
    shifted = shift_suffix(graph, pairs, target_t, start, None, legs,
                           end_time=end_time, max_arrival=max_arrival)
    if shifted is None:
        return None
    return target_t, shifted


def optimize_lns(graph, ready, starts, config, *, max_seconds=None, explore_times=True,
                 explore_starts=True, checkpoint=None, progress=None, cancelled=lambda: False,
                 seed=42, restored=None, persist=None, scenarios=None, use_sa=True):
    """Anytime branch-contracted LNS with Simulated Annealing and exact timetable replay."""
    if max_seconds is not None and max_seconds <= 0:
        raise ValueError("Search budget must be positive")
    clock = monotonic()
    rng = Random(seed)
    index = RideIndex(graph)
    pairs = PairIndex(graph)
    macro = MacroGraph(graph)
    starts = list(dict.fromkeys(starts))
    if not starts:
        raise ValueError("No boarding seeds")
    all_starts = sorted(p for p, row in graph.directions.items()
                        if row["canBoard"] and index.boards.get(p)) if explore_starts else starts
    all_starts = all_starts or starts
    scenarios = scenarios or []
    by_offset = {s["offset"]: s for s in scenarios}

    def scenario_at(ready_time):
        return by_offset.get(ready_time // 86400 * 86400)

    def label(ready_time):
        s = scenario_at(ready_time)
        return s["id"] if s else None

    def complete_rank(state):
        return (state.elapsed, state.arrival, state.risk)

    stats = {s["id"]: {"date": s["date"], "services": s["services"], "rounds": 0,
                       "explorations": 0, "visited": 0, "bestElapsedS": None, "bestDeparture": None}
             for s in scenarios}

    best_complete = None
    best_partial = None
    current_state = None
    scenario_best = {}
    iteration = 0
    accepted_moves = 0
    improved_moves = 0
    stagnation = 0
    last_saved = last_progress = -float("inf")
    last_metrics = {}
    runtime_offset = 0

    from resume import encode, decode, tuples
    if restored:
        if restored.get("version") != 1:
            raise ValueError("Unsupported adaptive resume state")
        if restored.get("rng") is not None:
            rng.setstate(tuples(restored["rng"]))
        prior = restored.get("metrics", {})
        for key, value in prior.get("scenarioStats", {}).items():
            if key in stats:
                stats[key].update(value)
        iteration = prior.get("expanded", 0)
        accepted_moves = prior.get("generated", 0)
        stagnation = prior.get("stagnation", 0)
        runtime_offset = prior.get("runtimeS", 0)
        last_metrics = prior.copy()
        best_partial = decode(graph, index, config, restored.get("partial"))
        best_complete = decode(graph, index, config, restored.get("complete"))
        current_state = decode(graph, index, config, restored.get("current")) or best_complete
        for key, record in restored.get("scenarioBest", {}).items():
            if key in stats:
                scenario_best[key] = decode(graph, index, config, record)

    deadline = None if max_seconds is None else clock + max_seconds

    def stopped():
        return cancelled() or (deadline is not None and monotonic() >= deadline)

    def save():
        if persist:
            persist({"version": 1, "rng": rng.getstate(), "exploration": iteration,
                     "exploitation": improved_moves, "metrics": last_metrics, "roundInProgress": False,
                     "partial": encode(best_partial), "complete": encode(best_complete),
                     "current": encode(current_state), "archive": [],
                     "scenarioBest": {key: encode(s) for key, s in scenario_best.items()}})

    def publish(strategy, round_ready, round_starts, *, improved=False, final=False):
        nonlocal best_partial, best_complete, last_saved, last_progress, last_metrics
        now = monotonic()
        if not final and not improved and now - last_progress < 0.75:
            return
        last_metrics = {
            "depth": len(best_complete.itinerary()[0]) if best_complete else (len(best_partial.itinerary()[0]) if best_partial else 0),
            "expanded": iteration,
            "generated": accepted_moves,
            "beamSize": len(macro.segments),
            "runtimeS": round(runtime_offset + now - clock, 3),
            "round": iteration,
            "strategy": strategy,
            "roundReady": round_ready,
            "roundStarts": round_starts,
            "roundWidth": len(macro.segments),
            "stagnation": stagnation,
            "score": best_complete.elapsed if best_complete else None,
            "frontierCoverage": _pop(best_complete.visited) if best_complete else (_pop(best_partial.visited) if best_partial else 0),
            "partialVisited": _pop(best_partial.visited) if best_partial else 0,
            "completeElapsedS": best_complete.elapsed if best_complete else None,
        }
        if scenarios:
            sc = scenario_at(round_ready)
            last_metrics.update(roundScenario=sc["id"] if sc else None,
                                roundDate=sc["date"] if sc else None,
                                roundLocalReady=round_ready - sc["offset"] if sc else round_ready,
                                scenarioStats={k: dict(v) for k, v in stats.items()})
        if checkpoint and (final or improved or now - last_saved >= 4):
            checkpoint(last_metrics, best_partial, best_complete, current_state)
            last_saved = now
            save()
        if progress and (final or now - last_progress >= 0.75):
            progress(last_metrics)
            last_progress = now

    def register(state, strat_name, round_ready, round_starts):
        nonlocal best_complete, best_partial, improved_moves, stagnation
        if state is None:
            return False
        if state.visited != index.full:
            if best_partial is None or (-_pop(state.visited), state.elapsed) < (-_pop(best_partial.visited), best_partial.elapsed):
                best_partial = state
                publish(strat_name, round_ready, round_starts, improved=True)
            return False
        if scenarios:
            wid = label(state.ready)
            if wid in stats:
                prev_sc = scenario_best.get(wid)
                if prev_sc is None or complete_rank(state) < complete_rank(prev_sc):
                    scenario_best[wid] = state
                row = stats[wid]
                row["visited"] = len(index.bits)
                if row["bestElapsedS"] is None or state.elapsed < row["bestElapsedS"]:
                    row.update(bestElapsedS=state.elapsed, bestDeparture=state.first_departure)
        if best_complete is None or complete_rank(state) < complete_rank(best_complete):
            best_complete = state
            improved_moves += 1
            stagnation = 0
            publish(strat_name, round_ready, round_starts, improved=True)
            return True
        return False

    # Phase 1: Fair initial seeding across ALL scenarios (at configured ready time).
    init_scenarios = scenarios if scenarios else [{"id": None, "offset": 0, "end": None, "date": None}]
    # Sweep fast greedy over all outer seeds first so LNS always starts at or
    # below the legacy greedy baseline instead of burning iterations catching up.
    greedy_seeds = starts[:27] if len(starts) > 27 else starts
    if best_complete is None:
        for sc in init_scenarios:
            if stopped():
                break
            r_time = ready + sc["offset"]
            l_end = sc["offset"] + 86399 if sc["id"] is not None else None
            e_time = sc["end"]
            for s_plat in greedy_seeds:
                if stopped():
                    break
                iteration += 1
                if sc["id"] is not None:
                    stats[sc["id"]]["rounds"] += 1
                    stats[sc["id"]]["explorations"] += 1
                legs = greedy_solve(graph, r_time, (s_plat,), extend=True, cancelled=stopped, end_time=e_time)
                st = legs_to_state(graph, index, r_time, s_plat, legs, config, "greedy",
                                   launch_end=l_end, end_time=e_time)
                if register(st, "greedy", r_time, [s_plat]):
                    current_state = st
            for s_plat in starts[:3]:
                if stopped():
                    break
                iteration += 1
                # Smart coverage-and-branch greedy seed.
                legs = smart_solve(graph, r_time, s_plat, end_time=e_time,
                                   terminals=macro.terminals, cancelled=stopped)
                st = legs_to_state(graph, index, r_time, s_plat, legs, config, "smart_greedy",
                                   launch_end=l_end, end_time=e_time)
                if register(st, "smart_greedy", r_time, [s_plat]):
                    current_state = st
                # Also try macro-branch TSP seed!
                if stopped():
                    break
                t0 = graph.targets.get(s_plat)
                if t0 is not None:
                    order = macro.macro_tour(t0, rng, randomized=False)
                    legs = realize_macro_order(graph, macro, r_time, s_plat, order,
                                               end_time=e_time, cancelled=stopped)
                    st = legs_to_state(graph, index, r_time, s_plat, legs, config, "macro_tour",
                                       launch_end=l_end, end_time=e_time)
                    if register(st, "macro_tour", r_time, [s_plat]):
                        current_state = st
                publish("initial_lns", r_time, [s_plat])

    if current_state is None:
        current_state = best_complete

    # Phase 2: Anytime LNS destroy-and-repair loop with Simulated Annealing.
    temperature = 1800.0
    cooling = 0.992
    while not stopped():
        iteration += 1
        stagnation += 1
        if current_state is None:
            # Fallback if no complete route found yet: keep trying smart_solve on random starts.
            sc = rng.choice(init_scenarios)
            r_time = (rng.randrange(0, 86400, 3600) if explore_times else ready) + sc["offset"]
            s_plat = rng.choice(all_starts)
            legs = smart_solve(graph, r_time, s_plat, end_time=sc["end"], terminals=macro.terminals, rng=rng, cancelled=stopped)
            st = legs_to_state(graph, index, r_time, s_plat, legs, config, "smart_greedy",
                               launch_end=sc["offset"] + 86399 if sc["id"] is not None else None, end_time=sc["end"])
            if register(st, "smart_greedy", r_time, [s_plat]):
                current_state = st
            publish("smart_greedy", r_time, [s_plat])
            continue

        # Periodically restart from best_complete or another scenario/time.
        if stagnation > 0 and stagnation % 25 == 0 and best_complete is not None:
            current_state = best_complete
            temperature = max(900.0, temperature * 1.4)

        work_state = current_state
        if scenarios and iteration % 9 == 0:
            # Pick a scenario fairly (UCB / least explored).
            sc = min(scenarios, key=lambda s: (stats[s["id"]]["explorations"], stats[s["id"]]["bestElapsedS"] or 1e9))
            sc_state = scenario_best.get(sc["id"])
            if sc_state is not None:
                work_state = sc_state
        else:
            sc = scenario_at(work_state.ready) if scenarios else {"id": None, "offset": 0, "end": None, "date": None}

        legs, start = work_state.itinerary()
        r_ready = work_state.ready
        l_end = sc["offset"] + 86399 if sc and sc["id"] is not None else None
        e_time = sc["end"] if sc else None
        if sc and sc["id"] is not None:
            stats[sc["id"]]["rounds"] += 1

        # Select operator.
        roll = rng.random()
        cand_legs = None
        cand_ready = r_ready
        cand_start = start
        strat = "deadhead_bridge"
        if roll < 0.28:
            strat = "deadhead_bridge"
            cand_legs = op_deadhead_bridge(graph, pairs, legs, start, r_ready, rng, end_time=e_time)
        elif roll < 0.50:
            strat = "tail_repair"
            cand_legs = op_tail_repair(graph, legs, start, r_ready, rng, macro.terminals, end_time=e_time)
        elif roll < 0.68:
            strat = "relocate"
            cand_legs = op_relocate_block(graph, pairs, macro, legs, start, r_ready, rng, end_time=e_time)
        elif roll < 0.80:
            strat = "two_opt"
            cand_legs = op_two_opt(graph, pairs, legs, start, r_ready, rng, end_time=e_time)
        elif roll < 0.90 and explore_times:
            strat = "retime"
            res = op_retime(graph, pairs, index, legs, start, r_ready, rng, scenario=sc, end_time=e_time)
            if res is not None:
                cand_ready, cand_legs = res
        else:
            # Fresh randomized macro-tour restart on a chosen start/time.
            strat = "macro_tour"
            cand_start = rng.choice(starts if rng.random() < 0.6 else all_starts)
            if explore_times and rng.random() < 0.65:
                cand_ready = rng.randrange(0, 86400, 3600) + (sc["offset"] if sc else 0)
            if sc and sc["id"] is not None:
                stats[sc["id"]]["explorations"] += 1
            t0 = graph.targets.get(cand_start)
            if t0 is not None:
                order = macro.macro_tour(t0, rng, randomized=True)
                cand_legs = realize_macro_order(graph, macro, cand_ready, cand_start, order,
                                                end_time=e_time, lookahead_segs=rng.choice((1, 2, 3, 4)),
                                                cancelled=stopped)

        if cand_legs:
            cand_ready_t, cand_start_t, cand_legs_t = op_trim_endpoints(graph, cand_legs, cand_start, cand_ready)
            cand_state = legs_to_state(graph, index, cand_ready_t, cand_start_t, cand_legs_t, config,
                                       strat, launch_end=l_end, end_time=e_time)
            if cand_state is not None and cand_state.visited == index.full:
                cand_ready, cand_start, cand_legs = cand_ready_t, cand_start_t, cand_legs_t
                delta = cand_state.elapsed - work_state.elapsed
                improved = register(cand_state, strat, cand_ready, [cand_start])
                if delta <= 0:
                    current_state = cand_state
                    accepted_moves += 1
                elif use_sa and delta < temperature * 4 and rng.random() < pow(2.718281828, -delta / max(1.0, temperature)):
                    current_state = cand_state
                    accepted_moves += 1
                elif improved:
                    current_state = cand_state
                    accepted_moves += 1
        temperature = max(60.0, temperature * cooling)
        publish(strat, cand_ready, [cand_start])

    publish(last_metrics.get("strategy", "macro_tour"),
            last_metrics.get("roundReady", ready),
            last_metrics.get("roundStarts", starts), final=True)
    save()
    return {"partial": best_partial, "complete": best_complete,
            "reason": "cancelled" if cancelled() else "time_limit"}
