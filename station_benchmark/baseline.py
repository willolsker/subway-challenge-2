"""Frozen two-track heuristic from the pre-pilot exploration. No learned labels."""
from shapely.geometry import LineString

from reconstruction import METERS_PER_FOOT, parallel_spacing


def spacing(track_a, track_b):
    def longest(track):
        return max((LineString([(x / METERS_PER_FOOT, y / METERS_PER_FOOT) for x, y in pts])
                    for pts in track["segmentsM"]), key=lambda line: line.length)

    return parallel_spacing(longest(track_a), longest(track_b))


def predict(bundle):
    result = dict(v=1, complex=bundle["complex"], bundle=bundle["bundle"], layouts=[], nodes=[],
                  faces=[], links=[], separate=[], notes=[])
    for parent in bundle["parents"]:
        tracks = parent["tracks"]
        pid = parent["id"]
        bounds = spacing(*tracks) if len(tracks) == 2 else None
        if not bounds or not (bounds[1] < 6 or bounds[0] > 7):
            result["notes"].append(f"{pid} outside two-track spacing rule.")
            continue
        kind = "side" if bounds[1] < 6 else "island"
        claim = {"status": "inferred", "evidence": [pid] + [t["id"] for t in tracks]}
        result["layouts"].append(dict(parent=pid, kind=kind, **claim))
        result["notes"].append(f"{pid} spacing {bounds} m. No inference of gate locations or crossovers.")
        for d in parent["directions"]:
            key = (d if kind == "side" else pid) + ".platform"
            if not any(n["id"] == key for n in result["nodes"]):
                result["nodes"].append(dict(id=key, kind="platform", **claim))
            result["faces"].append(dict(direction=d, platform=key, **claim))
    return result
