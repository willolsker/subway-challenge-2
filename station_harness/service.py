"""Dated MTA GTFS inventory. Service rows carry no physical topology."""
import csv
import io
import json
from collections import defaultdict
from datetime import date
from zipfile import ZipFile

from artifacts import digest


def rows(archive, name, required=False):
    try:
        handle = archive.open(name + ".txt")
    except KeyError:
        if required:
            raise ValueError(f"GTFS archive needs {name}.txt") from None
        return
    with io.TextIOWrapper(handle, encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def seconds(value):
    if not value:
        return None
    hour, minute, second = (int(part) for part in value.split(":"))
    if hour < 0 or not (0 <= minute < 60 and 0 <= second < 60):
        raise ValueError(f"Invalid GTFS time {value}")
    return 3600 * hour + 60 * minute + second


def feed_date(value):
    return date(int(value[:4]), int(value[4:6]), int(value[6:8]))


def visit_targets(parents):
    """A single MTA station can be represented by several GTFS parents."""
    targets = {}
    for row in parents:
        key = row["stationId"] or "gtfs:" + row["id"]
        item = targets.setdefault(key, {"id": key, "stationId": row["stationId"],
                                        "parentIds": [], "directionIds": [] if row["directionIds"] is not None else None})
        item["parentIds"].append(row["id"])
        if item["directionIds"] is not None:
            item["directionIds"].extend(row["directionIds"])
    return [targets[key] for key in sorted(targets)]


def dated_service(path, day, local, route_filter, include_sir, kind):
    """Read one service day, preserving overnight times, stop roles and trip patterns."""
    out = {"status": "dated_schedule", "feedKind": kind, "date": day.isoformat(),
           "directions": [], "required": [], "trips": [], "patterns": [], "issues": [],
           "transfers": [], "frequencies": [], "exclusions": []}
    with ZipFile(path) as archive:
        calendars = list(rows(archive, "calendar"))
        exceptions = list(rows(archive, "calendar_dates"))
        if not calendars and not exceptions:
            raise ValueError("GTFS archive needs a service calendar or calendar exceptions")
        out["feedInfo"] = list(rows(archive, "feed_info"))
        archive_dates = [feed_date(row[key]) for row in calendars for key in ("start_date", "end_date")]
        archive_dates.extend(feed_date(row["date"]) for row in exceptions)
        out["calendarSpan"] = [min(archive_dates).isoformat(), max(archive_dates).isoformat()]
        if not min(archive_dates) <= day <= max(archive_dates):
            out["status"] = "date_outside_feed_calendar"
            return out
        weekday = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[day.weekday()]
        active = {row["service_id"] for row in calendars if row[weekday] == "1"
                  and feed_date(row["start_date"]) <= day <= feed_date(row["end_date"])}
        day_rules = defaultdict(set)
        for row in exceptions:
            if feed_date(row["date"]) == day:
                day_rules[row["service_id"]].add(row["exception_type"])
        for service_id, types in sorted(day_rules.items()):
            if types == {"1"}:
                active.add(service_id)
            elif types == {"2"}:
                active.discard(service_id)
            else:
                active.discard(service_id)
                out["issues"].append({"kind": "conflicting_calendar_exception", "id": service_id,
                                      "values": sorted(types)})
        out["activeServiceIds"] = sorted(active)
        route_rows = {row["route_id"]: row for row in rows(archive, "routes", True)}
        # NYCT static GTFS uses route_type=1 for subway and 2 for SIR.
        all_routes = {key for key, row in route_rows.items()
                      if row["route_type"] == "1" or row["route_short_name"] == "SIR" or key == "SI"}
        eligible = {key for key in all_routes
                    if include_sir or (key != "SI" and route_rows[key]["route_short_name"] != "SIR")}
        routes = {key for key in eligible if not route_filter
                  or route_filter in (key, route_rows[key]["route_short_name"])}
        active_trips = {row["trip_id"]: row for row in rows(archive, "trips", True)
                        if row["service_id"] in active and row["route_id"] in routes}
        if not active_trips:
            out["status"] = "no_active_trips_in_scope"
            return out
        stops = defaultdict(list)
        for row in rows(archive, "stops", True):
            stops[row["stop_id"]].append(row)

        def join(stop_id):
            matches = stops.get(stop_id, [])
            parents = {row.get("parent_station") or stop_id for row in matches}
            if len(matches) != 1:
                return None, None, "missing_gtfs_stop" if not matches else "ambiguous_gtfs_stop", sorted(parents)
            row = matches[0]
            parent, = parents
            candidates = local.get(parent, [])
            if len(candidates) != 1:
                return parent, None, "unmatched_parent" if not candidates else "ambiguous_parent", [
                    [item["stationId"], item["complexId"]] for item in candidates
                ]
            if row.get("location_type", "") not in ("", "0"):
                return parent, None, "stop_time_is_not_a_boarding_stop", []
            if parent != stop_id and (len(stops.get(parent, [])) != 1
                                      or stops[parent][0].get("location_type") != "1"):
                return parent, None, "missing_or_invalid_gtfs_parent", []
            if candidates[0]["division"] == "SIR" and not include_sir:
                return parent, None, "excluded_sir", []
            return parent, candidates[0], None, []

        by_trip = defaultdict(list)
        for row in rows(archive, "stop_times", True):
            if row["trip_id"] in active_trips:
                by_trip[row["trip_id"]].append(row)
        physical = {}
        required = defaultdict(set)
        directions, patterns = {}, {}
        for trip_id, trip in sorted(active_trips.items()):
            calls = sorted(by_trip[trip_id], key=lambda row: int(row["stop_sequence"]))
            if not calls or len({row["stop_sequence"] for row in calls}) != len(calls):
                out["issues"].append({"kind": "missing_or_duplicate_stop_sequence", "id": trip_id})
                continue
            pattern_calls, times = [], []
            route, direction, headsign = (trip.get(key) or None for key in ("route_id", "direction_id", "trip_headsign"))
            for row in calls:
                stop_id = row["stop_id"]
                if stop_id not in physical:
                    physical[stop_id] = join(stop_id)
                parent, match, issue, options = physical[stop_id]
                # Keep the raw GTFS pickup/drop-off type. 1 means prohibited, 2/3 need coordination.
                pickup = int(row.get("pickup_type") or 0)
                dropoff = int(row.get("drop_off_type") or 0)
                pattern_calls.append([stop_id, pickup, dropoff, row.get("stop_headsign") or None])
                times.append([seconds(row.get("arrival_time")), seconds(row.get("departure_time"))])
                if (pickup != 0 and dropoff != 0) or issue == "excluded_sir":
                    continue
                item = directions.setdefault(stop_id, {
                    "id": stop_id, "parent": parent, "stationId": match["stationId"] if match else None,
                    "complexId": match["complexId"] if match else None, "canBoard": False,
                    "canAlight": False, "services": set(),
                })
                item["canBoard"] |= pickup == 0
                item["canAlight"] |= dropoff == 0
                item["services"].add((route, direction, headsign))
                required[parent or stop_id].add(stop_id)
            pattern = {"routeId": route, "directionId": direction, "headsign": headsign,
                       "calls": pattern_calls}
            key = "pattern." + digest(json.dumps(pattern, sort_keys=True))[:24]
            patterns[key] = dict(pattern, id=key)
            out["trips"].append({"id": trip_id, "pattern": key, "serviceId": trip["service_id"], "times": times})

        for stop_id, (parent, _, issue, options) in sorted(physical.items()):
            if issue and issue != "excluded_sir":
                out["issues"].append({"kind": issue, "id": stop_id, "parent": parent, "candidates": options})
        for item in directions.values():
            item["services"] = sorted(item["services"], key=lambda value: tuple(part or "" for part in value))
        out["directions"] = [directions[key] for key in sorted(directions)]
        out["parents"] = [{"id": parent, "stationId": next(iter(ids)) if len(ids) == 1 else None,
                            "directionIds": sorted(ids_for_parent)}
                           for parent, ids_for_parent in sorted(required.items())
                           for ids in [{directions[item]["stationId"] for item in ids_for_parent}]]
        out["required"] = visit_targets(out["parents"])
        out["patterns"] = [patterns[key] for key in sorted(patterns)]
        out["frequencies"] = sorted((row for row in rows(archive, "frequencies")
                                     if row["trip_id"] in active_trips),
                                    key=lambda row: (row["trip_id"], row["start_time"]))
        # Transfers stay scheduling constraints. Stop/route/trip selectors are retained.
        parents = {item["id"] for item in out["parents"]}
        present = parents | directions.keys()
        selected_transfers = (row for row in rows(archive, "transfers")
                              if row.get("from_stop_id") in present or row.get("to_stop_id") in present)
        out["transfers"] = sorted(selected_transfers, key=lambda row: sorted(row.items()))
        out["exclusions"] = sorted(set(all_routes) - eligible)
    return out


def fallback(local, day, route, include_sir, kind, reason):
    stops = [stop for values in local.values() for stop in values
             if (include_sir or stop["division"] != "SIR") and
             (route is None or route in stop["daytimeRoutes"])]
    parents = [{"id": stop["id"], "stationId": stop["stationId"], "directionIds": None}
               for stop in sorted(stops, key=lambda item: (item["id"], item["stationId"]))]
    return {"status": "provisional", "feedKind": kind, "date": day.isoformat(), "issues": [reason],
            "parents": parents, "required": visit_targets(parents),
            "directions": [], "trips": [], "patterns": [], "transfers": [], "frequencies": []}
