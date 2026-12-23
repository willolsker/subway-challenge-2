"""Build queries only from reviewed records. No negative labels from missing arcs."""
from collections import defaultdict
from itertools import combinations, permutations
import json

from export import read_rows, take
from model import Proposal, check
from routing import StationRouter


class Reference:
    def __init__(self, compiled):
        self.graph = json.loads((compiled / "graph.json").read_text())
        self.parents = {r["id"]: r for r in read_rows(compiled / "reconstruction.jsonl")}
        self.by_complex = defaultdict(set)
        for pid, r in self.parents.items():
            self.by_complex[r["complexId"]].add(pid)
        self.edges = read_rows(compiled / "transitions.jsonl")
        self.router = StationRouter({}, self.edges)
        self.inside = StationRouter({}, [e for e in self.edges if e["mode"] != "public_walk"])

    def queries(self, bundle):
        members = self.by_complex[bundle["complex"]]
        check(members == {p["id"] for p in bundle["parents"]} and
              bundle["date"] == self.graph["scope"]["serviceDate"], "Reference scope mismatch")
        faces = self.graph["boardingFaces"]
        bindings = self.graph["serviceBindings"]
        directions = {}
        for pid in sorted(members):
            row = self.parents[pid]
            if row["reviewedLayout"]:
                yield ("layout", pid), row["reviewedLayout"]
            for d in row["directionCandidates"]:
                if bindings.get(d):
                    directions[d] = pid
        for a, b in combinations(directions, 2):
            if directions[a] == directions[b]:
                yield ("shared", a, b), faces[a]["physicalPlatform"] == faces[b]["physicalPlatform"]
        for a, b in permutations(directions, 2):
            if bindings[b] in self.router.reachable(bindings[a], paid_only=True):
                yield ("paid", a, b), True
            elif directions[a] == directions[b]:
                review = self.parents[directions[a]]["reviewedFare"]
                if review and review["fare"] == "separate":
                    yield ("paid", a, b), False
                    if bindings[b] in self.router.reachable(bindings[a]):
                        yield ("reentry", a, b), True
        for p in bundle["portals"]:
            for d in directions:
                if bindings[d] in self.inside.reachable(p["id"]):
                    yield ("portal", p["id"], d), True
                if p["id"] in self.inside.reachable(bindings[d]):
                    yield ("portal", d, p["id"]), True


def summarize(rows):
    metrics = {}
    for r in rows:
        m = metrics.setdefault(r["query"][0], dict(total=0, correct=0, wrong=0, abstained=0,
                                                   falsePositive=0, falseNegative=0))
        m["total"] += 1
        if r["answer"] is None:
            m["abstained"] += 1
        elif r["answer"] == r["expected"]:
            m["correct"] += 1
        else:
            m["wrong"] += 1
            m["falsePositive"] += int(r["answer"] is True)
            m["falseNegative"] += int(r["answer"] is False)
    return metrics


def evaluate(reference, bundles, submissions):
    check(len(bundles) == len(submissions), "Missing submission")
    rows, graphs, inventory = [], {}, {}
    for bundle, submission in zip(bundles, submissions):
        cid = bundle["complex"]
        proposal = Proposal(bundle, submission)
        graphs[cid] = {"transitions": proposal.edges, **take(submission, "nodes faces layouts bundle separate")}
        cases = list(reference.queries(bundle))
        for query, expected in cases:
            rows.append({"complex": cid, "query": query, "expected": expected, "answer": proposal.answer(*query)})
        # A positive-only reference cannot reveal invented shortcuts outside its coverage.
        known = {query for query, _ in cases}
        directions = [d for p in bundle["parents"] for d in p["directions"]]
        unscored_paid = [("paid", a, b) for a, b in permutations(directions, 2)
                         if ("paid", a, b) not in known and proposal.answer("paid", a, b)]
        unscored_access = [("portal", a, b) for d in directions for p in bundle["portals"]
                           for a, b in ((p["id"], d), (d, p["id"]))
                           if ("portal", a, b) not in known and proposal.answer("portal", a, b)]
        assets = sorted({link["asset"] for link in submission["links"] if "asset" in link})
        inventory[cid] = {"parents": [p["id"] for p in bundle["parents"]], "queries": len(cases),
                          "directionsMapped": len([d for d, f in proposal.faces.items() if f]),
                          "assetsUsed": assets, "links": len(submission["links"]),
                          "unscoredPaidPaths": unscored_paid, "unscoredPortalPaths": unscored_access,
                          "linksWithTimes": sum("timeS" in e for e in submission["links"]),
                          "linksWithDistance": sum("distanceM" in e for e in submission["links"])}
    return {"metrics": summarize(rows), "inventory": inventory, "queries": rows}, graphs
