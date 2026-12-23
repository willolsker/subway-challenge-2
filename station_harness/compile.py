import csv
import hashlib
import re
from collections import defaultdict
from pathlib import Path

BOROUGH = {
    "M": "Manhattan", "Bk": "Brooklyn", "Q": "Queens",
    "Bx": "Bronx", "SI": "Staten Island",
}
LOCAL_SOURCES = {
    "stations": "MTA_Subway_Stations.csv",
    "portals": "MTA_Subway_Entrances*.csv",
    "equipment": "export.csv",
    "envelopes": "MTA_Subway_and_Rail_Station_Envelopes*.csv",
    "tracks": "Subways_Track_LRS.gdb",
}


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def station_key(name, borough, division):
    name = re.sub(r"\s*\([^)]*\bLine\)\s*$", "", name, flags=re.IGNORECASE)
    for long, short in (("avenue", "av"), ("street", "st"), ("boulevard", "blvd")):
        name = re.sub(rf"\b{long}\b", short, name, flags=re.IGNORECASE)
    return (re.sub(r"[^a-z0-9]", "", name.lower()), borough.casefold(), division.casefold())


def index(rows, field):
    by_key = defaultdict(list)
    for row in rows:
        by_key[row[field]].append(row)
    return by_key


def normalize_mrn(value):
    """MRNs are numeric in the MTA inventories; preserve nonnumeric identifiers."""
    value = str(value or "").strip()
    return str(int(value)) if value.isascii() and value.isdigit() else value


def prepare_spatial(paths):
    import pyogrio
    from pyproj import Transformer
    from shapely import from_wkt
    from shapely.ops import transform

    project = Transformer.from_crs(4326, 2263, always_xy=True).transform
    envelopes = defaultdict(list)
    for row in read_csv(paths["envelopes"]):
        if row["Agency"] not in ("NYCT", "NYCT/PATH") or not row["Shape"]:
            continue
        key = station_key(row["Station Name"], row["Borough"], row["Division"])
        envelopes[key].append((row["Shape ID"], transform(project, from_wkt(row["Shape"]))))

    network = pyogrio.read_dataframe(
        paths["tracks"], layer="DOS_Track_Network", columns=["RouteName", "ToDate", "GlobalID"],
    )
    network = network.loc[
        network["ToDate"].isna() & network.geometry.notna(), ["RouteName", "GlobalID", "geometry"]
    ].reset_index(drop=True)
    if network.crs is None or network.crs.to_epsg() != 2263:
        raise ValueError("Expected Track LRS in New York Long Island state-plane feet")
    return project, envelopes, network


def track_candidates(network, polygon):
    from shapely.ops import unary_union

    by_route = defaultdict(list)
    for offset in network.sindex.query(polygon, predicate="intersects"):
        row = network.iloc[offset]
        if row.RouteName:
            by_route[row.RouteName].append(row.geometry.intersection(polygon))
    lengths = [(name, round(unary_union(parts).length)) for name, parts in by_route.items()]
    return sorted([name, feet] for name, feet in lengths if feet > 0)


def sources(data):
    paths = {}
    for key, pattern in LOCAL_SOURCES.items():
        matches = sorted(data.glob(pattern))
        if len(matches) != 1:
            raise ValueError(f"Expected one input matching {pattern}, found {len(matches)}")
        paths[key] = matches[0]
    return paths


def portal_fields(stop, row):
    kind = row["Entrance Type"]
    lon_lat = [float(row["Entrance Longitude"]), float(row["Entrance Latitude"])]
    enter, leave = ({"YES": True, "NO": False}.get(row[key]) for key in ("Entry Allowed", "Exit Allowed"))
    key = repr((stop, kind, lon_lat, enter, leave))
    portal_id = f"{stop}.p{hashlib.sha256(key.encode()).hexdigest()[:12]}"
    return portal_id, kind, lon_lat, enter, leave


def compile_stations(data, progress=None, spatial_candidates=None):
    from shapely.geometry import Point

    paths = sources(data)
    project, envelopes, network = prepare_spatial(paths)
    stations = read_csv(paths["stations"])
    portals = index(read_csv(paths["portals"]), "GTFS Stop ID")
    equipment = defaultdict(list)
    for asset in read_csv(paths["equipment"]):
        mrn = normalize_mrn(asset["Station MRN"])
        if mrn:
            equipment[mrn].append(asset)
    by_mrn = defaultdict(list)
    for row in stations:
        by_mrn[normalize_mrn(row["Station ID"])].append(row)
    records = {}
    for count, row in enumerate(stations, 1):
        stop, station, complex_id = (row[k] for k in ("GTFS Stop ID", "Station ID", "Complex ID"))
        record = records.setdefault(complex_id, {
            "v": 1, "id": complex_id, "stops": [], "nodes": [], "faces": [], "edges": [],
            "equipment": [], "unknown": [],
        })
        location = Point(*project(float(row["GTFS Longitude"]), float(row["GTFS Latitude"])))
        key = station_key(row["Stop Name"], BOROUGH.get(row["Borough"], row["Borough"]), row["Division"])
        matches = [(env_id, geom) for env_id, geom in envelopes[key] if geom.distance(location) < 500]
        stop_row = {
            "id": stop, "stationId": station, "name": row["Stop Name"],
            "daytimeRoutes": row["Daytime Routes"].split(),
            "lonLat": [float(row["GTFS Longitude"]), float(row["GTFS Latitude"])],
        }
        if len(matches) == 1:
            env_id, polygon = matches[0]
            stop_row.update(envelope=env_id, trackCandidatesFt=track_candidates(network, polygon))
        else:
            record["unknown"].append([stop, "envelope", "unmatched" if not matches else "ambiguous"])

        record["stops"].append(stop_row)
        for portal in portals[stop]:
            portal_id, kind, lon_lat, enter, leave = portal_fields(stop, portal)
            item = [portal_id, "portal", stop, None, lon_lat, f"portals#{portal_id}"]
            if item not in record["nodes"]:
                record["nodes"].append(item)
            portal_row = [portal_id, kind, enter, leave]
            if portal_row not in stop_row.setdefault("portals", []):
                stop_row["portals"].append(portal_row)
        # Shared MRNs are not evidence for any particular GTFS parent. Keep
        # each asset once at complex level rather than attributing it twice.
        matches_mrn = by_mrn[normalize_mrn(station)]
        for asset in equipment[normalize_mrn(station)]:
            # Do not assign a reused identifier across distinct complexes.
            if len({r["Complex ID"] for r in matches_mrn}) != 1:
                continue
            notes = asset["Notes"].strip()
            if not notes or asset["Service Status Code"] != "IFIS":
                continue
            parent = stop if len(matches_mrn) == 1 else None
            item = [parent, asset["Equipment Code"], notes, f'equipment#{asset["Equipment Code"]}']
            if item not in record["equipment"]:
                record["equipment"].append(item)

        if spatial_candidates is not None:
            from reconstruction import reconstruct_spatial
            spatial_candidates[stop] = reconstruct_spatial(
                stop_row, row, location, matches, network, project,
                {node[0]: node[4] for node in record["nodes"]})

        record["unknown"].extend([stop, field, "needs_plan"] for field in
                                 ("platform_faces", "portal_landings", "paid_connectivity"))
        if progress:
            progress(count, len(stations), stop)
    for record in records.values():
        if len(record["stops"]) > 1:
            record["unknown"].append([record["id"], "interline_transfer_paths", "needs_plan"])
    return records, paths
