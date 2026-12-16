"""Seeded operational stress tests and a transfer evidence sensitivity ranking."""
from collections import Counter, defaultdict
from random import Random


def recovery_options(graph, legs):
    # A replacement must call at every planned directional stop in order.
    by_origin = defaultdict(list)
    for trip in graph.trips.values():
        for i, (stop, pickup, _, _) in enumerate(trip.calls[:-1]):
            if not pickup:
                by_origin[stop].append((trip, i))
    options = []
    for leg in legs:
        planned = graph.trips[leg.trip]
        calls = planned.calls[leg.board:leg.alight+1]
        options.append([(trip.id, i, i + len(calls) - 1)
                        for trip, i in by_origin[calls[0][0]]
                        if trip.route == planned.route and
                        trip.calls[i:i+len(calls)] == calls])
    return options


def simulate(graph, legs, replay, *, trials, seed, delay_sd):
    """Stress the fixed plan under full-trip offsets and uncertain walk times.

    Recover by selecting the first catchable later scheduled equivalent ride.
    There is no adaptive rerouting or guarantee of staying within the feed.
    """
    if not legs:
        return {"trials": trials, "completed": 0, "onPlan": 0, "misses": {}}
    options = recovery_options(graph, legs)
    trip_ids = sorted({key for choices in options for key, _, _ in choices})
    rng = Random(seed)
    finished = []
    misses = Counter()
    on_plan = 0
    for _ in range(trials):
        offsets = {key: rng.gauss(0, delay_sd) for key in trip_ids}
        fractions = [rng.random() for _ in legs]
        time = replay["ready"]
        faithful = True
        for i, leg in enumerate(legs):
            trip = graph.trips[leg.trip]
            dep = trip.times[leg.board][1]
            transfer = replay["legs"][i]["transfer"]
            if transfer:
                move = graph.moves[transfer["from"]][transfer["to"]]
                time += move.duration(graph.crowd, fractions[i])
            actual = dep + offsets[leg.trip]
            if actual >= time:
                time = trip.times[leg.alight][0] + offsets[leg.trip]
                continue
            faithful = False
            misses[i] += 1
            candidates = []
            for key, board, alight in options[i]:
                other = graph.trips[key]
                scheduled = other.times[board][1]
                departure = scheduled + offsets[key]
                if scheduled >= dep and departure >= time:
                    candidates.append((departure, other.times[alight][0] + offsets[key], key))
            if not candidates:
                break
            _, time, _ = min(candidates)
        else:
            finished.append(time - replay["arrive"])
            on_plan += faithful
    finished.sort()
    quantiles = {str(q): round(finished[round(q * (len(finished) - 1))], 1)
                 for q in (.5, .9) if finished}
    return {"trials": trials, "completed": len(finished), "onPlan": on_plan,
            "finishOffsetS": quantiles, "misses": dict(misses), "seed": seed,
            "trainOffsetSdS": delay_sd}


def rank(graph, replay, stochastic):
    """Prioritize used connections whose bounds can change catchability."""
    scores = defaultdict(lambda: {"score": 0, "uses": [], "simulatedMisses": 0})
    for i, leg in enumerate(replay["legs"]):
        transfer = leg["transfer"]
        if transfer is None:
            continue
        u, v = transfer["from"], transfer["to"]
        movement = graph.moves[u][v]
        lo = movement.duration(graph.crowd, 0)
        hi = movement.duration(graph.crowd, 1)
        width = hi - lo
        margin = transfer["marginS"]
        # A broad estimate with a tight connection ranks above the same
        # estimate with several minutes of spare time.
        score = width * width / (max(1, width) + margin)
        row = scores[u, v]
        row.update({"from": u, "to": v, "rangeS": [lo, hi], "source": movement.source,
                    "streetCandidate": graph.reconstruct(u, v) is not None})
        row["score"] += round(score, 2)
        row["uses"].append({"leg": i, "marginS": margin, "waitS": transfer["waitS"],
                            "boundsCanChangeConnection": lo <= transfer["waitS"] < hi})
        row["simulatedMisses"] += stochastic["misses"].get(i, 0)
    return sorted(scores.values(), key=lambda row: (-row["score"], row["from"], row["to"]))
