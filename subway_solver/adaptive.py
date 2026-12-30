"""Anytime portfolio of bounded timetable searches with a shared incumbent."""
from dataclasses import replace
from random import Random
from time import monotonic

from beam import search
from candidates import RideIndex
from resume import encode, decode, tuples


def partial_rank(state):
    return (-bin(state.visited).count("1"), state.elapsed, state.risk)


def complete_rank(state):
    return (state.elapsed, state.arrival, state.risk)


def prefix_of(state, rng):
    choices = []
    while state.parent is not None:
        state = state.parent
        if state.leg is not None:
            choices.append(state)
    return rng.choice(choices) if choices else None


def optimize(graph, ready, starts, config, *, max_seconds=None, explore_times=True,
             explore_starts=True, checkpoint=None, progress=None, cancelled=lambda: False,
             seed=42, round_seconds=15, restored=None, persist=None):
    """Keep exact launch-window provenance on each state across search rounds.

    Only elapsed duration bounds extensions; heuristic scores are not comparable
    across configurations. Archive and beam sizes remain bounded.
    """
    if round_seconds <= 0 or (max_seconds is not None and max_seconds <= 0):
        raise ValueError("Search budgets must be positive")
    clock = monotonic()
    rng = Random(seed)
    index = RideIndex(graph)
    starts = list(dict.fromkeys(starts))
    if not starts:
        raise ValueError("No boarding seeds")
    all_starts = sorted(p for p, row in graph.directions.items()
                        if row["canBoard"] and index.boards.get(p)) if explore_starts else starts
    all_starts = all_starts or starts
    # Traverse shuffled station/time combinations without materializing their
    # Cartesian product. Rotate through hourly windows on the first service day.
    windows = list(range(0, 86400, 3600)) if explore_times else [ready]
    rng.shuffle(windows)
    pool = list(all_starts)
    rng.shuffle(pool)
    exploration = 0
    exploitation = 0
    archive = {}
    best_partial = best_complete = current = None
    total_expanded = total_generated = round_number = stagnation = 0
    last_saved = last_progress = -float("inf")
    last_metrics = {}
    in_round = False
    runtime_offset = 0
    if restored:
        if restored.get("version") != 1:
            raise ValueError("Unsupported adaptive resume state")
        if restored.get("rng") is not None:
            rng.setstate(tuples(restored["rng"]))
        exploration = restored.get("exploration", 0)
        exploitation = restored.get("exploitation", 0)
        prior = restored.get("metrics", {})
        total_expanded = prior.get("expanded", 0)
        total_generated = prior.get("generated", 0)
        round_number = prior.get("round", 0)
        stagnation = prior.get("stagnation", 0)
        runtime_offset = prior.get("runtimeS", 0)
        last_metrics = prior.copy()
        best_partial = decode(graph, index, config, restored.get("partial"))
        best_complete = decode(graph, index, config, restored.get("complete"))
        current = decode(graph, index, config, restored.get("current"))
        if best_complete is not None and best_complete.visited != index.full:
            raise ValueError("Saved incumbent is incomplete")
        for record in restored.get("archive", []):
            state = decode(graph, index, config, record)
            if state and state.visited != index.full:
                archive[state.platform, state.visited, state.ready // 3600] = state
        archive = dict(sorted(archive.items(), key=lambda item: partial_rank(item[1]))[:32])
    deadline = None if max_seconds is None else clock + max_seconds

    def save():
        if persist:
            persist({"version": 1, "rng": rng.getstate(), "exploration": exploration,
                     "exploitation": exploitation, "metrics": last_metrics, "roundInProgress": in_round,
                     "partial": encode(best_partial), "complete": encode(best_complete),
                     "current": encode(current), "archive": [encode(s) for s in archive.values()]})

    def stopped():
        return cancelled() or (deadline is not None and monotonic() >= deadline)

    def publish(metrics, partial, complete, *, final=False):
        nonlocal best_partial, best_complete, current, last_saved, last_progress, last_metrics
        current = partial
        improved = False
        if partial is not None and (best_partial is None or partial_rank(partial) < partial_rank(best_partial)):
            improved = best_partial is None or partial_rank(partial)[0] < partial_rank(best_partial)[0]
            best_partial = partial
        if complete is not None and (best_complete is None or complete_rank(complete) < complete_rank(best_complete)):
            best_complete = complete
            improved = True
        now = monotonic()
        last_metrics = {**metrics, "runtimeS": round(runtime_offset + now - clock, 3),
                        "expanded": total_expanded + metrics["expanded"],
                        "generated": total_generated + metrics["generated"],
                        "round": round_number, "strategy": strategy,
                        "roundReady": round_ready, "roundStarts": round_starts,
                        "roundWidth": cfg.width, "stagnation": stagnation,
                        "partialVisited": -partial_rank(best_partial)[0] if best_partial else 0,
                        "completeElapsedS": best_complete.elapsed if best_complete else None}
        # Snapshot full routes periodically or when coverage/incumbent improves;
        # lightweight telemetry continues independently.
        if checkpoint and (final or improved or now - last_saved >= 5):
            checkpoint(last_metrics, best_partial, best_complete, current)
            last_saved = now
            save()
        if progress and (final or now - last_progress >= 1):
            progress(last_metrics)
            last_progress = now

    strategy = last_metrics.get("strategy", "initial")
    round_ready = last_metrics.get("roundReady", ready)
    round_starts = last_metrics.get("roundStarts", starts)
    cfg = replace(config, width=last_metrics.get("roundWidth", config.width))
    while not stopped():
        round_number += 1
        before = best_complete
        before_partial = best_partial
        prefixes = ()
        if round_number == 1:
            strategy, round_ready, round_starts = "initial", ready, starts
        elif (best_complete is not None or best_partial is not None) and (round_number % 3 == 1 if stagnation >= 4 else round_number % 2 == 0):
            exploitation += 1
            source = (best_complete or best_partial) if not archive or rng.random() < .75 else rng.choice(list(archive.values()))
            # Periodically shift the launch window around the best departure
            # rather than reusing its exact timetable prefix.
            if explore_times and exploitation % 3 == 0:
                strategy = "retime"
                source = best_complete or best_partial
                round_ready = max(0, min(82800, source.first_departure + rng.choice((-3600, -1800, -900, 900, 1800))))
                round_starts = [source.itinerary()[1]]
            else:
                strategy = "exploit"
                prefix = prefix_of(source, rng) or (source if source.visited != index.full else None)
                if prefix is not None:
                    prefixes = (prefix,)
                    round_ready, round_starts = prefix.ready, [prefix.itinerary()[1]]
                else:
                    round_ready, round_starts = source.ready, [source.itinerary()[1]]
        else:
            strategy = "deepen" if stagnation >= 4 and round_number % 3 == 0 else "diversify"
            # Prefer original outer seeds early, then cover all boardable directions.
            if exploration < len(starts):
                station = starts[exploration]
                window_index = exploration
            else:
                cycle, position = divmod(exploration - len(starts), len(pool))
                station = pool[position]
                window_index = position + cycle
            round_starts = [station]
            round_ready = windows[window_index % len(windows)]
            exploration += 1
        width = min(256, config.width * (2 if strategy == "deepen" else 1))
        cfg = replace(config, width=width,
                      max_seconds=min(round_seconds, max(0, deadline - monotonic())) if deadline is not None else round_seconds,
                      per_pattern=min(6, config.per_pattern + (2 if strategy == "deepen" else 0)),
                      per_parent=min(192, config.per_parent * (2 if strategy == "deepen" else 1)),
                      station_seconds=config.station_seconds * (rng.uniform(.65, 1.35) if round_number > 1 else 1),
                      terminal_seconds=config.terminal_seconds * (rng.uniform(.5, 1.8) if round_number > 1 else 1),
                      reposition_seconds=config.reposition_seconds * (rng.uniform(.5, 2) if round_number > 1 else 1))
        in_round = True
        result = search(graph, round_ready, round_starts, cfg, index=index, prefixes=prefixes,
                        incumbent=best_complete, cancelled=stopped,
                        checkpoint=lambda metrics, partial, complete: publish(metrics, partial, complete))
        in_round = False
        total_expanded += result["expanded"]
        total_generated += result["generated"]
        for state in (*result["frontier"], result["partial"]):
            if state is None or state.leg is None or state.visited == index.full:
                continue
            key = (state.platform, state.visited, state.ready // 3600)
            old = archive.get(key)
            if old is None or partial_rank(state) < partial_rank(old):
                archive[key] = state
        archive = dict(sorted(archive.items(), key=lambda item: partial_rank(item[1]))[:32])
        improved = (best_complete is not None and (before is None or best_complete.elapsed < before.elapsed))
        if best_complete is None and best_partial is not None:
            improved = before_partial is None or partial_rank(best_partial) < partial_rank(before_partial)
        stagnation = 0 if improved else stagnation + 1
        last_metrics["stagnation"] = stagnation
        save()
    # Also handle cancellation during index construction before any round.
    final_metrics = {**last_metrics, "depth": last_metrics.get("depth", 0),
                     "beamSize": last_metrics.get("beamSize", 0), "score": last_metrics.get("score"),
                     "frontierCoverage": last_metrics.get("frontierCoverage", 0), "expanded": 0, "generated": 0}
    publish(final_metrics, current, best_complete, final=True)
    save()
    return {"partial": best_partial, "complete": best_complete,
            "reason": "cancelled" if cancelled() else "time_limit"}
