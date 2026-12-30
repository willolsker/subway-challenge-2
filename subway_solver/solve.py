"""Connection scanning and independently checked itinerary replay."""
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass


@dataclass(frozen=True)
class Leg:
    trip: str
    board: int
    alight: int


def public_targets(graph, trip, start, end):
    return {graph.targets[stop] for stop, pickup, dropoff, _ in trip.calls[start:end+1]
            if (pickup == 0 or dropoff == 0) and stop in graph.targets}


def scan(graph, time, start, remaining, previous=None, *, cancelled=lambda: False, end_time=None):
    """Find a earliest-arriving alightable ride to a new target.

    Scan consecutive scheduled connections and retain the boarding history
    separately from the earliest walk-to-platform labels.
    """
    ready = {}
    onboard = {}
    if previous:
        trip = graph.trips[previous.trip]
        onboard[trip.id] = (previous.alight, previous.board, ())
        for stop, move in graph.moves[start].items():
            ready[stop] = (time + move.duration(graph.crowd), ())
    else:
        ready.update((stop, (time, ())) for stop in start)
    best = None
    for index in range(bisect_left(graph.departures, time), len(graph.connections)):
        if index % 1024 == 0 and cancelled():
            return ()
        dep, key, i, arr, u, v = graph.connections[index]
        if end_time is not None and dep >= end_time:
            break
        if end_time is not None and arr >= end_time:
            continue
        if best and dep > best[0]:
            break
        trip = graph.trips[key]
        state = onboard.get(key)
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
        # Staying aboard at a waypoint keeps the original boarding index.
        path = prefix + (Leg(key, board, j),)
        if public_targets(graph, trip, board, j) & remaining:
            if best is None or arr < best[0]:
                best = (arr, path)
        for stop, move in graph.moves[v].items():
            arrival = arr + move.duration(graph.crowd)
            if stop not in ready or arrival < ready[stop][0]:
                ready[stop] = (arrival, path)
    return best[1] if best else ()


def solve(graph, start_time, start_platforms, *, extend=True, prefix=(), cancelled=lambda: False, end_time=None):
    """Greedy construction, optionally completing an independently valid prefix."""
    remaining = graph.required.copy()
    legs = list(prefix)
    time, start = start_time, tuple(start_platforms)
    for leg in legs:
        remaining -= public_targets(graph, graph.trips[leg.trip], leg.board, leg.alight)
    if legs:
        last = legs[-1]
        trip = graph.trips[last.trip]
        time, start = trip.times[last.alight][0], trip.calls[last.alight][0]
    while remaining and not cancelled():
        patch = scan(graph, time, start, remaining, legs[-1] if legs else None, cancelled=cancelled, end_time=end_time)
        if not patch:
            break
        last = patch[-1]
        trip = graph.trips[last.trip]
        if extend:
            end = last.alight
            for i in range(end + 1, len(trip.calls)):
                stop, _, dropoff, _ = trip.calls[i]
                if dropoff == 0 and graph.targets.get(stop) in remaining and (end_time is None or trip.times[i][0] < end_time):
                    end = i
            last = Leg(last.trip, last.board, end)
        patch = (*patch[:-1], last)
        if legs and (patch[0].trip, patch[0].board) == (legs[-1].trip, legs[-1].board):
            legs.pop()
        legs.extend(patch)
        for leg in patch:
            remaining -= public_targets(graph, graph.trips[leg.trip], leg.board, leg.alight)
        time = trip.times[last.alight][0]
        start = trip.calls[last.alight][0]
    return legs


def direct(graph, start_time):
    """Find the least elapsed direct ride that covers the entire route."""
    best = None
    for trip in graph.trips.values():
        for i, (_, pickup, _, _) in enumerate(trip.calls[:-1]):
            dep = trip.times[i][1]
            if pickup or dep < start_time:
                continue
            covered = set()
            for j in range(i, len(trip.calls)):
                stop, board, alight, _ = trip.calls[j]
                if (board == 0 or alight == 0) and stop in graph.targets:
                    covered.add(graph.targets[stop])
                if j > i and not alight and covered == graph.required:
                    candidate = (trip.times[j][0] - dep, dep, trip.id, i, j)
                    if best is None or candidate < best:
                        best = candidate
                    break
    return [Leg(*best[2:])] if best else []


def replay(graph, legs, start_time, start_platforms):
    """Check ride intervals, transfers, and public visits without search labels."""
    visited = set()
    visits = []
    records = []
    time = start_time
    previous = None
    first_departure = None
    for leg in legs:
        trip = graph.trips[leg.trip]
        if not 0 <= leg.board < leg.alight < len(trip.calls):
            raise ValueError(f"Invalid ride interval {leg}")
        start = trip.calls[leg.board][0]
        end = trip.calls[leg.alight][0]
        dep = trip.times[leg.board][1]
        arr = trip.times[leg.alight][0]
        if trip.calls[leg.board][1] or trip.calls[leg.alight][2]:
            raise ValueError(f"Ride violates pickup/drop-off permissions {leg}")
        transfer = None
        if previous is None:
            if start not in start_platforms or dep < time:
                raise ValueError(f"Unreachable initial boarding {leg}")
            first_departure = dep
        else:
            movement = graph.moves[previous].get(start)
            if movement is None:
                raise ValueError(f"No transfer {previous} to {start}")
            inferred = movement.source in ("inferred_paid", "inferred_reentry")
            face = movement.fromPlatform if inferred else graph.faces.get(previous)
            gates = []
            for key in movement.path:
                edge = graph.edges[key]
                if edge["status"] != ("inferred" if inferred else "observed") or edge["from"] != face:
                    raise ValueError(f"Broken physical path at {key}")
                if inferred and (edge["record"] != movement.complexId or
                                 (not edge["gateEvent"] and edge["fare"] !=
                                  ("public" if len(gates) == 1 else "paid"))):
                    raise ValueError(f"Invalid inferred fare path at {key}")
                face = edge["to"]
                if edge["gateEvent"]:
                    gates.append(edge["gateEvent"])
            if movement.source == "reviewed_topology_scenario_time" and (
                face != graph.faces.get(start) or tuple(gates) != movement.gates
            ):
                raise ValueError(f"Physical path endpoints or gate sequence mismatch {leg}")
            if inferred and (face != movement.toPlatform or tuple(gates) != movement.gates
                             or tuple(gates) not in ((), ("exit", "enter"))):
                raise ValueError(f"Inferred path endpoints or gate sequence mismatch {leg}")
            seconds = movement.duration(graph.crowd)
            margin = dep - time - seconds
            if margin < -1e-8:
                raise ValueError(f"Missed deterministic connection {leg}: {margin}")
            transfer = {"from": previous, "to": start, "marginS": margin,
                        "waitS": dep - time, "timeS": seconds, "movement": vars(movement)}
        new = []
        for index in range(leg.board, leg.alight + 1):
            stop, pickup, dropoff, _ = trip.calls[index]
            target = graph.targets.get(stop)
            if target and (not pickup or not dropoff) and target not in visited:
                new.append(target)
                visited.add(target)
                visits.append({"target": target, "stop": stop, "trip": trip.id,
                               "time": trip.times[index][0 if index > leg.board else 1]})
        records.append({**vars(leg), "route": trip.route, "from": start, "to": end,
                        "depart": dep, "arrive": arr, "new": new, "transfer": transfer,
                        "calls": [call[0] for call in trip.calls[leg.board:leg.alight+1]]})
        previous, time = end, arr
    counts = Counter(row["transfer"]["movement"]["source"] for row in records if row["transfer"])
    return {"required": len(graph.required), "visited": len(visited),
            "missing": sorted(graph.required - visited), "ready": start_time,
            "depart": first_departure, "arrive": time if records else None,
            "elapsedS": time - first_departure if records else None, "transferCounts": dict(counts),
            "legs": records, "visits": visits}
