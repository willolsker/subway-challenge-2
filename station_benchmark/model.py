"""Validation and compilation for proposed graphs, independent of the reference."""
from collections import defaultdict
from itertools import product
from math import isfinite

from routing import StationRouter, validate_cost
from export import signature


def check(condition, message):
    if not condition:
        raise ValueError(message)


def number(x):
    return type(x) in (int, float) and isfinite(x)


def string(x):
    return isinstance(x, str) and bool(x.strip())


# Required and optional fields of the v1 contract in task.md.
FIELDS = {
    "layouts": ("parent kind", ""),
    "nodes": ("id kind", "level xy"),
    "faces": ("direction platform", "track route"),
    "links": ("from to mode travel fare", "asset riseM distanceM timeS"),
    "separate": ("a b", ""),
}


def validate(bundle, prediction):
    check(isinstance(prediction, dict) and set(prediction) == set(FIELDS) | {"notes", "complex", "bundle", "v"},
          "Unexpected or missing prediction fields")
    check(type(prediction["v"]) is int and prediction["v"] == bundle["v"] == 1 and
          prediction["complex"] == bundle["complex"] and
          prediction["bundle"] == bundle["bundle"] == signature(bundle), "Wrong version, complex or evidence digest")
    check(isinstance(prediction["notes"], list) and all(map(string, prediction["notes"])), "Invalid notes")
    for key, (required, optional) in FIELDS.items():
        check(isinstance(prediction[key], list), f"{key} must be an array")
        for i, row in enumerate(prediction[key]):
            fields = set(required.split()) | {"evidence", "status"}
            check(isinstance(row, dict) and fields <= set(row) <= fields | set(optional.split()) and
                  all(string(row[k]) for k in required.split()), f"Invalid {key}[{i}] fields")
            refs = row["evidence"]
            check(row["status"] in ("documented", "inferred") and isinstance(refs, list) and refs
                  and all(string(r) and r in bundle["sources"] for r in refs), f"Invalid {key}[{i}] evidence")

    parents = {p["id"]: p for p in bundle["parents"]}
    directions = {d: p for p in parents.values() for d in p["directions"]}
    portals = {p["id"]: p for p in bundle["portals"]}
    assets = {a["Equipment Code"]: a for a in bundle["equipment"]}
    layouts = {}
    for row in prediction["layouts"]:
        pid = row["parent"]
        check(pid in parents and pid not in layouts and row["kind"] in ("island", "side", "mixed", "stacked", "other"),
              f"Invalid or duplicate layout {pid}")
        layouts[pid] = row["kind"]
    nodes = {}
    for row in prediction["nodes"]:
        key, kind = row["id"], row["kind"]
        check(key not in nodes and kind in ("platform", "mezzanine", "passage", "landing", "portal", "public")
              and (kind == "portal") == (key in portals), f"Invalid or duplicate node {key}")
        if "xy" in row:
            check(isinstance(row["xy"], list) and len(row["xy"]) == 2 and all(map(number, row["xy"])), "Bad xy")
        check("level" not in row or type(row["level"]) is int, "Bad level")
        nodes[key] = kind
    seen = set()
    for face in prediction["faces"]:
        d = face["direction"]
        check(d in directions and nodes.get(face["platform"]) == "platform", f"Invalid boarding {d}")
        if "track" in face:
            check(face["track"] in [t["id"] for t in directions[d]["tracks"]], f"Unknown track for {d}")
        if "route" in face:
            check(face["route"] in [s[0] for s in directions[d]["directions"][d]["services"]], f"Unknown route for {d}")
        key = (d, face["platform"], face.get("track"), face.get("route"))
        check(key not in seen, f"Duplicate face {d}")
        seen.add(key)
    for row in prediction["separate"]:
        check(row["a"] in directions and row["b"] in directions and row["a"] != row["b"], "Invalid separation")
    for link in prediction["links"]:
        a, b, mode, fare = (link[k] for k in ("from", "to", "mode", "fare"))
        check(a != b and a in nodes and b in nodes and link["travel"] in ("both", "forward"), f"Bad link {a} → {b}")
        check(mode in ("walk", "stairs", "ramp", "escalator", "elevator", "gate", "public_walk", "passage")
              and fare in ("paid", "public", "enter", "exit", "unknown")
              and (mode == "gate") == (fare in ("enter", "exit")), f"Bad mode or fare {a} → {b}")
        if "asset" in link:
            code = link["asset"]
            check(string(code) and code in assets and code in link["evidence"] and
                  mode == assets[code]["Elevator or Escalator"].lower() and assets[code]["Revenue Machine"] != "NO",
                  f"Invalid passenger asset {code}")
        if "riseM" in link:
            check(number(link["riseM"]) and link["riseM"] > 0, "Bad rise")
        for unit in ("distanceM", "timeS"):
            if unit in link:
                cost = link[unit]
                check(isinstance(cost, dict) and set(cost) == ({"kind", "value"} if cost.get("kind") == "measured"
                                                              else {"kind", "min", "max"}), f"Invalid {unit}")
                validate_cost(cost)
        if mode == "public_walk":
            check(fare in ("public", "unknown"), "Public walk cannot be paid")
        roles = ("exit", "entry") if mode == "public_walk" else ("entry", "exit")
        for node, permission in zip((a, b), roles):
            if node in portals:
                check(portals[node][permission] is True and (link["travel"] == "forward" or
                      (portals[node]["entry"] and portals[node]["exit"])), f"Portal direction conflict at {node}")
    return nodes, layouts


class Proposal:
    """All arcs are inferred. Only explicitly paid segments enter paid reachability."""

    def __init__(self, bundle, prediction):
        nodes, self.layouts = validate(bundle, prediction)
        self.faces = defaultdict(set)
        for f in prediction["faces"]:
            self.faces[f["direction"]].add(f["platform"])
        self.separate = set()
        self.edges = []
        sides = {k: "paid" if kind == "platform" else "public" for k, kind in nodes.items()
                 if kind in ("platform", "portal", "public")}
        for i, link in enumerate(prediction["links"]):
            a, b, fare = link["from"], link["to"], link["fare"]
            if fare != "unknown":
                endpoints = {"enter": ("public", "paid"), "exit": ("paid", "public")}.get(fare, (fare, fare))
                for node, side in zip((a, b), endpoints):
                    check(sides.setdefault(node, side) == side, f"Fare conflict at {node}, split paid/public landings")
            event = fare if fare in ("enter", "exit") else None
            for j in range(2 if link["travel"] == "both" else 1):
                self.edges.append({"id": f"proposal.{bundle['complex']}.{i}.{j}", "record": bundle["complex"],
                                   "from": a, "to": b, "mode": link["mode"], "gateEvent": event,
                                   "fareArea": None, "stepFree": None, "status": "inferred", "fare": fare,
                                   "evidence": link["evidence"], "asset": link.get("asset"),
                                   "timeS": link.get("timeS"), "distanceM": link.get("distanceM")})
                a, b = b, a
                event = {"enter": "exit", "exit": "enter"}.get(event)
                fare = event or fare
        self.paid = StationRouter(nodes, [e for e in self.edges if e["fare"] == "paid"], exploratory=True)
        self.portals = {key for key, kind in nodes.items() if kind == "portal"}
        self.known = StationRouter(nodes, [e for e in self.edges if e["fare"] != "unknown"], exploratory=True)
        for row in prediction["separate"]:
            a, b = row["a"], row["b"]
            for x, y in product(self.faces[a], self.faces[b]):
                check(y not in self.paid.reachable(x) and x not in self.paid.reachable(y),
                      f"Separation contradicted by paid path {a}–{b}")
            self.separate.update(((a, b), (b, a)))

    def follows(self, start, end, events, inside):
        # Keep alternative routes with different gate sequences distinct.
        pending = [(start, 0)]
        seen = set()
        while pending:
            node, index = pending.pop()
            if node == end and index == len(events):
                return True
            if (node, index) in seen:
                continue
            seen.add((node, index))
            for edge in self.known.arcs[node]:
                if inside and edge["mode"] == "public_walk":
                    continue
                event = edge["gateEvent"]
                if event is None:
                    pending.append((edge["to"], index))
                elif index < len(events) and events[index] == event:
                    pending.append((edge["to"], index + 1))
        return False

    def answer(self, kind, a, b=None):
        if kind == "layout":
            return self.layouts.get(a)
        if kind == "paid" and (a, b) in self.separate:
            return False
        if kind in ("portal", "reentry"):
            start = {a} if a in self.portals else self.faces.get(a)
            end = {b} if b in self.portals else self.faces.get(b)
            events = ("exit", "enter") if kind == "reentry" else (("enter",) if a in self.portals else ("exit",))
            if start and end and all(self.follows(x, y, events, kind == "portal") for x, y in product(start, end)):
                return True
            return None
        combos = list(product(self.faces.get(a, ()), self.faces.get(b, ())))
        if not combos:
            return None
        if kind == "shared":
            values = {x == y for x, y in combos}
            return values.pop() if len(values) == 1 else None
        if kind == "paid" and all(y in self.paid.reachable(x) for x, y in combos):
            return True
        return None
