"""Export blind evidence with an explicit input allowlist and a single spatial frame."""
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from pyproj import Transformer
from shapely import from_wkt
from shapely.ops import transform

from artifacts import compact, digest, write_text
from compile import normalize_mrn, read_csv

HERE = Path(__file__).resolve().parent
METERS_PER_FOOT = 1200 / 3937


def read_rows(path):
    with path.open() as stream:
        return [json.loads(line) for line in stream]


def take(row, fields):
    return {key: row[key] for key in fields.split()}


def signature(bundle):
    body = {k: v for k, v in bundle.items() if k != "bundle"}
    return digest(json.dumps(body, sort_keys=True, ensure_ascii=False, allow_nan=False))


def draw(bundle):
    shapes, labels, xs, ys = [], [], [], []

    def line(points, color, width):
        for x, y in points:
            xs.append(x)
            ys.append(-y)
        pts = " ".join(f"{x},{-y}" for x, y in points)
        shapes.append(f'<polyline points="{pts}" stroke="{color}" stroke-width="{width}" fill="none"/>')

    def label(point, text):
        x, y = point
        labels.append(f'<text x="{x+2}" y="{-y-2}">{escape(text)}</text>')

    for ring in bundle["envelopes"].values():
        for pts in ring:
            line(pts, "#9ca9b5", .6)
    for i, parent in enumerate(bundle["parents"]):
        for track in parent["tracks"]:
            for pts in track["segmentsM"]:
                line(pts, ["#205792", "#a14e16", "#08795c", "#70439c"][i % 4], .8)
                label(pts[0], track["id"])
    for i, portal in enumerate(bundle["portals"], 1):
        x, y = portal["positionM"]
        xs.append(x)
        ys.append(-y)
        shapes.append(f'<circle cx="{x}" cy="{-y}" r="1.6" fill="#dc2847"/>')
        label((x, y), str(i))
    xs, ys = xs or [0], ys or [0]
    box = f"{min(xs)-12} {min(ys)-12} {max(xs)-min(xs)+85} {max(ys)-min(ys)+24}"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="900" viewBox="{box}">'
            '<rect x="-100%" y="-100%" width="300%" height="300%" fill="white"/>'
            + "".join(shapes) + '<g font-family="sans-serif" font-size="3.6" fill="#162032" '
            'stroke="white" stroke-width=".8" paint-order="stroke">' + "".join(labels) + '</g></svg>')


def load_bundles(compiled, data, ids=(), amenities=None):
    pinned = json.loads((compiled / "sources.json").read_text())["local"]
    service = json.loads((compiled / "service.json").read_text())
    return build_bundles(read_rows(compiled / "reconstruction.jsonl"), service, pinned, data, ids, amenities)


def build_bundles(reconstructions, service, pinned, data, ids=(), amenities=None):
    if service["status"] != "dated_schedule":
        raise ValueError("Use a dated schedule")
    groups = defaultdict(list)
    for row in reconstructions:
        groups[row["complexId"]].append(row)
    selected = sorted(set(ids) or groups.keys())
    if set(selected) - groups.keys():
        raise ValueError(f"Unknown complexes: {set(selected) - groups.keys()}")

    def raw(name):
        path = data / pinned[name]["name"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != pinned[name]["sha256"]:
            raise ValueError(f"Changed source: {name}")
        return read_csv(path)

    by_code = defaultdict(list)
    for i, row in enumerate(raw("equipment"), 2):
        by_code[normalize_mrn(row["Station MRN"])].append((i, row))
    env = {row["Shape ID"]: row["Shape"] for row in raw("envelopes")}
    counts = defaultdict(Counter)
    month = None
    if amenities:
        rows = read_csv(amenities)
        from datetime import datetime
        month = max({r["Month"] for r in rows}, key=lambda m: datetime.strptime(m, "%m/%d/%Y %I:%M:%S %p"))
        for r in rows:
            if r["Month"] == month:
                counts[normalize_mrn(r["Station MRN"])][r["Amenity Type"]] += 1
    project = Transformer.from_crs(4326, 2263, always_xy=True).transform
    for cid in selected:
        if not cid.isdecimal():
            raise ValueError(f"Invalid complex ID {cid}")
        members = sorted(groups[cid], key=lambda r: r["id"])
        origin = members[0]["originStatePlaneFt"]

        def xy(point):
            return [round((x - base) * METERS_PER_FOOT, 2) for x, base in zip(point, origin)]

        def offset(point):
            return [round(x + shift, 2) for x, shift in zip(point, delta)]

        sources = {"gtfs": "Public calls, adjacent stops and transfer constraints on " + service["date"]}
        bundle = {"v": 1, "complex": cid, "date": service["date"], "originEPSG2263Ft": origin,
                  "parents": [], "portals": [], "equipment": [], "envelopes": {}, "sources": sources}
        stops = set()
        for r in members:
            pid = r["id"]
            stops.add(pid)
            sources[pid] = "Station MRN " + r["stationId"]
            delta = xy(r["originStatePlaneFt"])
            parent = take(r, "id stationId name structure originLonLat directionLabels daytimeRoutes geometryMethod")
            parent.update(positionM=delta, tracks=[], directions={})
            for t in r["tracks"]:
                sources[t["id"]] = "Track LRS RouteName " + t["id"]
                parent["tracks"].append(dict(take(t, "id sourceGlobalIds"), segmentsM=[
                    [offset(pt) for pt in segment] for segment in t["segmentsM"]]))
            for direction, info in r["directionCandidates"].items():
                stops.add(direction)
                parent["directions"][direction] = take(info, "services canBoard canAlight neighborHints")
            for p in r["portals"]:
                sources[p["id"]] = "Entrance inventory for " + pid
                bundle["portals"].append(dict(take(p, "id kind entry exit"), parent=pid,
                                              positionM=offset(p["positionM"])))
            envelope = r["matchedEnvelope"]
            if envelope:
                key = "envelope#" + envelope
                sources[key] = "Station envelope Shape ID " + envelope
                parent["envelope"] = key
                poly = transform(project, from_wkt(env[envelope]))
                pieces = poly.geoms if poly.geom_type == "MultiPolygon" else [poly]
                bundle["envelopes"][key] = [[xy(pt) for pt in part.exterior.coords] for part in pieces]
            bundle["parents"].append(parent)
        mrns = sorted({r["stationId"] for r in members})
        for mrn in mrns:
            for i, row in by_code[mrn]:
                sources[row["Equipment Code"]] = f"Equipment row {i}"
                bundle["equipment"].append({k: v for k, v in row.items() if v})
        if month:
            sources["amenities"] = "Amenity counts at " + month
            bundle["amenities"] = {mrn: counts[mrn] for mrn in mrns}
        bundle["transfers"] = [r for r in service["transfers"]
                               if r["from_stop_id"] in stops and r["to_stop_id"] in stops]
        bundle["bundle"] = signature(bundle)
        yield bundle


def bundle_files(bundle):
    return {"evidence.json": compact(bundle) + "\n", "plan.svg": draw(bundle),
            "task.md": (HERE / "task.md").read_text()}


def write_bundle(target, files):
    if target.exists() and any(target.iterdir()):
        raise ValueError(f"Use an empty directory for blind runs: {target}")
    for name, content in files.items():
        write_text(target / name, content)


def export(compiled, data, out, ids, amenities=None):
    count = 0
    for bundle in load_bundles(compiled, data, ids, amenities):
        write_bundle(out / bundle["complex"], bundle_files(bundle))
        count += 1
    print(f"Exported {count} complexes to {out}")
