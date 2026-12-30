"""Calendar-equivalent launch scenarios on one bounded historical timeline."""
from collections import defaultdict
from datetime import date, timedelta
from hashlib import sha256
import json
from zipfile import ZipFile

from graph import TemporalGraph, read_jsonl
from service import rows, feed_date, dated_service

DAY = 86400
WEEK = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def calendar(path):
    with ZipFile(path) as archive:
        regular = list(rows(archive, "calendar"))
        exceptions = list(rows(archive, "calendar_dates"))
    bounds = [feed_date(r[k]) for r in regular for k in ("start_date", "end_date")]
    bounds += [feed_date(r["date"]) for r in exceptions]
    if not bounds:
        raise ValueError("GTFS has no service calendar")
    rules = defaultdict(dict)
    for r in exceptions:
        day, key, kind = feed_date(r["date"]), r["service_id"], r["exception_type"]
        if kind not in ("1", "2") or (key in rules[day] and rules[day][key] != kind):
            raise ValueError("Conflicting GTFS calendar exceptions")
        rules[day][key] = kind
    result = {}
    day = min(bounds)
    while day <= max(bounds):
        active = {r["service_id"] for r in regular if r[WEEK[day.weekday()]] == "1"
                  and feed_date(r["start_date"]) <= day <= feed_date(r["end_date"])}
        for key, kind in rules[day].items():
            (active.add if kind == "1" else active.discard)(key)
        result[day] = tuple(sorted(active))
        day += timedelta(days=1)
    return result


def scenarios(path):
    """Deduplicate prior-day + three-day signatures; minimize loaded date span.

    Prior-day service can supply boardings after midnight. Ignore launch dates
    without the full horizon rather than silently truncating the timetable.
    """
    days = calendar(path)
    groups = defaultdict(list)
    signatures = {}
    for day in days:
        horizon = [day + timedelta(days=i) for i in (-1, 0, 1, 2)]
        if any(d not in days for d in horizon) or not days[day]:
            continue
        signature = tuple(days[d] for d in horizon)
        groups[signature].append(day)
        signatures[day] = signature
    if not groups:
        raise ValueError("GTFS has no complete launch horizons")
    # Smallest contiguous interval containing one representative of each signature.
    best = None
    for start in signatures:
        found = {}
        for day, signature in signatures.items():
            if day < start:
                continue
            found.setdefault(signature, day)
            if len(found) == len(groups):
                score = ((day - start).days, start)
                if best is None or score < best[0]:
                    best = score, found
                break
    selected = best[1]
    base = min(selected.values()) - timedelta(days=1)
    end = max(selected.values()) + timedelta(days=2)
    # Pinned feed is entirely in daylight saving time; support other feeds
    # only after implementing service-day/DST-aware offsets throughout the UI.
    from datetime import datetime, time
    from zoneinfo import ZoneInfo
    ny = ZoneInfo("America/New_York")
    if datetime.combine(base, time(), ny).utcoffset() != datetime.combine(end + timedelta(days=1), time(), ny).utcoffset():
        raise ValueError("Multi-date timeline crosses a DST transition")
    out = []
    for signature, day in sorted(selected.items(), key=lambda item: item[1]):
        offset = (day - base).days * DAY
        out.append({"id": day.isoformat(), "date": day.isoformat(),
                    "offset": offset, "end": offset + 3 * DAY,
                    "services": [list(s) for s in signature],
                    "equivalentDates": [d.isoformat() for d in groups[signature]]})
    return base, end, out, days


def load_multidate(compiled, feed, scope, *, use_gtfs_floors=True, max_street_walk_m=0, walk_speed_mps=1.4):
    """Reuse the compiled physical inventory; derive scheduled calls from GTFS.

    All scenarios share the fixed challenge target set and conservative union
    of route/platform services. No geometry compilation per date is necessary.
    """
    read = lambda name: json.loads((compiled / name).read_text())
    baseline = read("service.json")
    sources = read("sources.json")
    digest = sha256(feed.read_bytes()).hexdigest()
    if sources["local"]["gtfs"]["sha256"] != digest:
        raise ValueError("Multi-date GTFS differs from compiled physical reference feed")
    records = read_jsonl(compiled / "stations.jsonl") + read_jsonl(compiled / "connectors.jsonl")
    local = defaultdict(list)
    for record in records:
        for stop in record.get("stops", []):
            local[stop["id"]].append(stop)
    base, end, launch, calendar_days = scenarios(feed)
    templates = {}
    directions = {r["id"]: dict(r) for r in baseline["directions"]}
    target_map = {d: r["id"] for r in baseline["required"] for d in r["directionIds"]}
    patterns, transfers = {}, {}
    service = {**baseline, "date": base.isoformat(), "physicalReferenceDate": baseline["date"],
               "trips": [], "patterns": [], "frequencies": [], "scenarios": launch}
    days = []
    day = base
    while day <= end:
        active = calendar_days[day]
        days.append(day.isoformat())
        if not active:
            day += timedelta(days=1)
            continue
        if active not in templates:
            template = dated_service(feed, day, local, None if scope == "city" else scope, False, baseline["feedKind"])
            if template["status"] != "dated_schedule" or template["frequencies"]:
                raise ValueError("Unsupported service schedule: " + day.isoformat())
            for target in template["required"]:
                for d in target["directionIds"]:
                    if target_map.get(d) != target["id"]:
                        raise ValueError("Service uses a direction outside the compiled challenge: " + d)
            for row in template["directions"]:
                target = directions[row["id"]]
                target["canBoard"] |= row["canBoard"]
                target["canAlight"] |= row["canAlight"]
                target["services"] = [list(s) for s in sorted({tuple(s) for s in target["services"] + row["services"]},
                                      key=lambda s: tuple(x or "" for x in s))]
            patterns.update((p["id"], p) for p in template["patterns"])
            transfers.update((json.dumps(r, sort_keys=True), r) for r in template["transfers"])
            templates[active] = template
        offset = (day - base).days * DAY
        for trip in templates[active]["trips"]:
            service["trips"].append({**trip, "id": day.isoformat() + "/" + trip["id"],
                "times": [[x + offset if x is not None else None for x in pair] for pair in trip["times"]]})
        day += timedelta(days=1)
    service.update(directions=list(directions.values()), patterns=list(patterns.values()),
                   transfers=list(transfers.values()))
    graph = TemporalGraph(service, read("graph.json"), records, read_jsonl(compiled / "transitions.jsonl"),
                          use_gtfs_floors=use_gtfs_floors, max_street_walk_m=max_street_walk_m,
                          walk_speed_mps=walk_speed_mps)
    # TemporalGraph retains its raw service; the immutable Trip objects now
    # contain all timetable data, so release the duplicate raw trip arrays.
    service["trips"] = []
    return graph, {"days": days, "timelineBase": base.isoformat(), "scenarios": launch,
                   "physicalReferenceDate": baseline["date"], "coverage": read("coverage.json"),
                   "inputs": sources["local"]}
