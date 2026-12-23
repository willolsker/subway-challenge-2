"""Run the station reconstruction benchmark outside the published network."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "station_harness"))

from artifacts import compact, digest, write_text
from baseline import predict
from evaluate import Reference, evaluate
from export import export
from model import Proposal, check


def load(path):
    return json.loads(path.read_text())


def save(path, obj):
    write_text(path, json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def compare(args):
    ids = sorted(set(args.ids) or {p.parent.name for p in args.bundles.glob("*/evidence.json")})
    check(ids, "No bundles selected")
    bundles = [load(args.bundles / cid / "evidence.json") for cid in ids]
    check([b["complex"] for b in bundles] == ids, "Directory and complex ID differ")
    reference = Reference(args.compiled)
    report = {"v": 1, "bundles": {b["complex"]: b["bundle"] for b in bundles},
              "reference": {f: digest((args.compiled / f).read_text())
                            for f in ("graph.json", "transitions.jsonl", "reconstruction.jsonl")},
              "arms": {}}
    arms = {"spacing": [predict(b) for b in bundles]}
    for name, folder in args.arm:
        check(name.isidentifier() and name not in arms, "Use unique arm names other than spacing")
        arms[name] = [load(Path(folder) / cid / "prediction.json") for cid in ids]
    graphs = {}
    for name, submissions in arms.items():
        result, graphs[name] = evaluate(reference, bundles, submissions)
        result["predictions"] = {cid: digest(compact(sub)) for cid, sub in zip(ids, submissions)}
        report["arms"][name] = result
        print(name, "correct / wrong / abstain")
        for kind, m in result["metrics"].items():
            print(f"  {kind:10} {m['correct']:4} / {m['wrong']:4} / {m['abstained']:4}")
    for name, records in graphs.items():
        for cid, graph in records.items():
            save(args.out / name / cid / "proposal-graph.json", graph)
    for cid, result in zip(ids, arms["spacing"]):
        save(args.out / "spacing" / cid / "prediction.json", result)
    save(args.out / "report.json", report)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="cmd", required=True)
    make = sub.add_parser("export", help="Create isolated directories with no review labels")
    make.add_argument("--data", type=Path, default=ROOT / "data/raw")
    make.add_argument("--amenities", type=Path, help="Optional unpinned amenity snapshot, changes bundle digests")
    verify = sub.add_parser("validate", help="Check one graph without access to reference labels")
    verify.add_argument("bundle", type=Path)
    verify.add_argument("prediction", type=Path)
    score = sub.add_parser("compare", help="Score the spacing baseline and zero or more agent arms")
    score.add_argument("bundles", type=Path)
    score.add_argument("--arm", nargs=2, action="append", default=[], metavar=("NAME", "PREDICTION_ROOT"))
    for parser in (make, score):
        parser.add_argument("compiled", type=Path)
        parser.add_argument("--ids", nargs="+", default=[], help="Complex IDs, default all")
        parser.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    try:
        for cid in getattr(args, "ids", []):
            check(cid.isdecimal(), "Expected numeric complex ID")
        if args.cmd == "export":
            export(args.compiled, args.data, args.out, args.ids, args.amenities)
        elif args.cmd == "validate":
            proposal = Proposal(load(args.bundle / "evidence.json"), load(args.prediction))
            print(f"Valid proposal with {len(proposal.edges)} directed transitions")
        else:
            compare(args)
    except (ValueError, OSError, KeyError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
