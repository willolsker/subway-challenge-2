"""Route over compiled station transitions. Scheduled trains are a separate layer."""
from collections import defaultdict, deque
from heapq import heappop, heappush
from math import isfinite


def validate_cost(value):
    if value is None:
        return
    if not isinstance(value, dict) or value.get("kind") not in ("measured", "bounded"):
        raise ValueError("Costs need a measured value or a bounded range")
    limits = [value["value"]] if value["kind"] == "measured" else [value["min"], value["max"]]
    if (any(type(limit) not in (int, float) or not isfinite(limit) or limit < 0 for limit in limits)
            or limits[0] > limits[-1]):
        raise ValueError(f"Invalid cost: {value}")


def cost_at(value, bound):
    if value is None:
        return None
    if value["kind"] == "measured":
        return value["value"]
    if bound is None:
        return None
    return value[bound]


class StationRouter:
    def __init__(self, nodes, transitions, *, step_free=False, exploratory=False):
        self.nodes = nodes
        self.arcs = defaultdict(list)
        self.reverse = defaultdict(list)
        for edge in transitions:
            if (edge["status"] != "observed" and not (exploratory and edge["status"] == "inferred")
                    or step_free and edge["stepFree"] is not True):
                continue
            self.arcs[edge["from"]].append(edge)
            self.reverse[edge["to"]].append(edge)

    def reachable(self, start, *, paid_only=False, reverse=False):
        adjacent, other = (self.reverse, "from") if reverse else (self.arcs, "to")
        pending = deque([start])
        seen = {start}
        while pending:
            node = pending.popleft()
            for edge in adjacent[node]:
                target = edge[other]
                if target not in seen and (not paid_only or edge["gateEvent"] is None):
                    pending.append(target)
                    seen.add(target)
        return seen

    def route(self, start, goal, *, paid_only=False, time=False, bound=None,
              unknown_time=None, fare_policy=None):
        """Return topology or a time estimate under explicit bounds.

        Unknown walking time on a potentially relevant edge blocks a timed result
        unless the caller supplies a labeled time range for unknown transitions.
        A fare policy may annotate physical gate events, which are always returned.
        """
        if start not in self.nodes or goal not in self.nodes:
            raise ValueError("Unknown routing node")
        if bound not in (None, "min", "max"):
            raise ValueError("bound must be min or max")
        if unknown_time is not None:
            validate_cost(unknown_time)
            if unknown_time["kind"] != "bounded" or not unknown_time.get("label") or bound is None:
                raise ValueError("Unknown time requires labeled bounds and a min/max scenario")

        def duration(edge):
            value = edge["timeS"] if edge["timeS"] is not None else unknown_time
            return cost_at(value, bound)

        if time and start != goal:
            forward = self.reachable(start, paid_only=paid_only)
            backward = self.reachable(goal, paid_only=paid_only, reverse=True)
            if goal not in forward:
                return {"status": "no_path"}
            missing = sorted(edge["id"] for node in forward for edge in self.arcs[node]
                             if node != goal and edge["to"] != start and edge["to"] in backward
                             and (not paid_only or edge["gateEvent"] is None) and duration(edge) is None)
            if missing:
                return {"status": "missing_time_or_bound", "transitions": missing}
        pending = [(0, start)]
        best = {start: 0}
        parent = {}
        while pending:
            weight, node = heappop(pending)
            if weight != best[node]:
                continue
            if node == goal:
                path = []
                while node != start:
                    edge = parent[node]
                    path.append(edge)
                    node = edge["from"]
                path.reverse()
                events = [{"transition": e["id"], "event": e["gateEvent"],
                           "fareArea": e["fareArea"]} for e in path if e["gateEvent"]]
                values = [e["distanceM"] for e in path]
                cost_status = "bounded" if all(value is not None for value in (e["timeS"] for e in path)) else "unknown"
                return {"status": "ok", "transitions": [e["id"] for e in path],
                        "gateEvents": events, "fare": fare_policy(events.copy()) if fare_policy else None,
                        "timeS": weight if time else None, "costCoverage": cost_status,
                        "distanceM": None if any(value is None for value in values) else {
                            "min": sum(cost_at(value, "min") for value in values),
                            "max": sum(cost_at(value, "max") for value in values)},
                        "scenario": {"bound": bound, "unknownTimeS": unknown_time} if time else None}
            for edge in self.arcs[node]:
                if paid_only and edge["gateEvent"]:
                    continue
                cost = duration(edge) if time else 1
                if cost is None:
                    continue
                target = edge["to"]
                total = weight + cost
                if total < best.get(target, float("inf")):
                    best[target] = total
                    parent[target] = edge
                    heappush(pending, (total, target))
        return {"status": "no_path"}
