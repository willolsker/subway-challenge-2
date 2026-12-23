"""Compact ambiguity-resolution packets and a constrained hypothesis contract.

Model hypotheses are never graph transitions; the compiler's reviewed paths
and fare decisions are authoritative. A worker may abstain on every question.
"""
from collections import defaultdict

from artifacts import compact, digest


def packet_id(kind, subject):
    return f"{kind}:{subject}"


def build_packets(reconstructed, assets, transfers, observed_transitions):
    """One packet per parent or unresolved transfer, with scoped option IDs."""
    by_parent = defaultdict(list)
    for asset in assets:
        for stop in asset["joinCandidates"]:
            by_parent[stop].append(asset)
    known_portals = {endpoint for e in observed_transitions if e["status"] == "observed"
                     and e["mode"] != "public_walk" for endpoint in (e["from"], e["to"])}
    for row in reconstructed:
        questions, evidence = [], {}
        parent = row["id"]
        track_names = [t["id"] for t in row["tracks"]]

        def add_evidence(kind, status, data, sources):
            ref = "e" + str(len(evidence))
            evidence[ref] = {"kind": kind, "status": status, "data": data, "sources": sources}
            return ref

        def ask(kind, subject, options, refs):
            if options:
                questions.append({"id": packet_id(kind, subject), "kind": kind, "subject": subject,
                                  "options": options, "evidence": list(dict.fromkeys(refs))})

        # Compact plan geometry: endpoints and up to five sampled vertices from
        # each clip. Full precision source clips remain in reconstruction.jsonl.
        def sample(segment):
            return [segment[i] for i in sorted({round((len(segment) - 1) * k / 4) for k in range(5)})]

        geometry = add_evidence("track_geometry", "inferred", {
            "method": row["geometryMethod"], "structure": row["structure"],
            "tracks": [{"id": t["id"], "lengthM": t["clipLengthM"], "offsetM": t["stationPointOffsetM"],
                        "segmentsM": [sample(segment) for segment in t["segmentsM"]]}
                       for t in row["tracks"]],
            "parallelPairs": [[p["tracks"], p["spacingSampleRangeM"]] for p in row["parallelTrackPairs"]],
        }, row["evidence"])
        reviewed = add_evidence("reviewed_topology", "reviewed", {
            "layout": row["reviewedLayout"], "fare": row["reviewedFare"],
            "faces": {d: {"face": x["reviewedFace"], "track": x["selectedTrack"]}
                      for d, x in row["directionCandidates"].items()},
        }, [])
        equipment = []
        for asset in sorted(by_parent[parent], key=lambda x: x["id"]):
            flags = asset["flags"]
            equipment.append(add_evidence("equipment_inventory", "observed_source_record", {
                "id": asset["id"], "parentCandidates": asset["joinCandidates"],
                "kind": asset["kind"], "serviceStatus": asset["serviceStatus"],
                "flags": {k: flags.get(k) for k in
                          ("Street Access", "Elevator Direction Serviced", "Elevator Number of Landings",
                           "Elevator Platform Access", "Elevator Mezzanine 1 Access",
                           "Elevator Mezzanine 2 Access", "Notes", "Alternative Route")},
                "portalMatch": asset.get("portalMatch"),
            }, [asset["evidence"]]))
        portals = {}
        for portal in row["portals"]:
            portals[portal["id"]] = add_evidence("entrance_and_plan_offsets", "mixed_source_and_inference", {
                "id": portal["id"], "kind": portal["kind"], "entry": portal["entry"], "exit": portal["exit"],
                "positionM": portal["positionM"],
                "trackOffsetsM": [[t["track"], t["planOffsetM"]] for t in portal["trackProjections"]],
            }, portal["evidence"])
        complex_context = add_evidence("complex_entrance_context", "observed_source_records",
                                       row["complexPortalCandidates"],
                                       [ref for p in row["complexPortalCandidates"] for ref in p["evidence"]])
        base = [geometry, reviewed, complex_context, *equipment, *portals.values()]
        if not row["reviewedLayout"]:
            ask("platform_layout", parent, ["side", "island", "mixed", "other"], base)
        for direction, d in sorted(row["directionCandidates"].items()):
            directional = add_evidence("directional_service", "schedule_and_candidate_name_support", {
                "id": direction, "label": row["directionLabels"].get(direction[-1:]),
                "canBoard": d["canBoard"], "canAlight": d["canAlight"], "services": d["services"],
                "trackSupportByRoute": d["trackNameSupportByRoute"],
                "equipmentAccessCandidates": d["equipmentAccessCandidates"],
            }, ["gtfs:stop_times/trips"] if d["services"] else ["stations#" + row["stationId"]])
            if not d["selectedTrack"]:
                ask("boarding_track", direction, track_names, [*base, directional])
        direction_ids = sorted(row["directionCandidates"])
        for portal, ref in portals.items():
            if portal not in known_portals:
                ask("entrance_direction_access", portal, direction_ids, [geometry, reviewed, ref, *equipment])
        if not row["reviewedFare"]:
            ask("reversal_fare", parent, ["shared_paid_area", "separate_fare_areas", "mixed_or_other"], base)
        if questions:
            yield {"v": 1, "id": packet_id("parent", parent), "complexIds": [row["complexId"]],
                   "parentIds": [parent], "name": row["name"], "evidence": evidence, "questions": questions}

    by_id = {row["id"]: row for row in reconstructed}
    for row in transfers:
        # A known fare relationship should not be reopened by a model guessing
        # from distances. Keep missing-parent relations explicitly unresolved.
        if row["reviewedFare"] is not None or row["status"] == "unknown":
            continue
        complex_ids = sorted({by_id[parent]["complexId"] for parent in row["parents"] if parent in by_id})
        evidence = {"e0": {"kind": "transfer_geometry_and_relation", "status": "inferred",
                            "data": row, "sources": row["evidence"]}}
        yield {"v": 1, "id": packet_id("transfer", row["id"]), "complexIds": complex_ids,
               "parentIds": row["parents"], "name": " / ".join(by_id[p]["name"] for p in row["parents"]),
               "evidence": evidence, "questions": [
                   {"id": packet_id("transfer_fare", row["id"]), "kind": "transfer_fare",
                    "subject": row["id"], "options": ["in_fare", "out_of_fare", "no_confirmed_connection"],
                    "evidence": ["e0"]}]}


def validate_hypotheses(result, packet):
    expected = {q["id"]: q for q in packet["questions"]}
    if not isinstance(result, dict) or set(result) != set(expected):
        raise ValueError("expected exactly the supplied question IDs")
    for key, hypotheses in result.items():
        q = expected[key]
        if not isinstance(hypotheses, list) or len(hypotheses) > 3:
            raise ValueError("expected up to three hypotheses, or [] for abstention")
        seen = set()
        for item in hypotheses:
            if not isinstance(item, dict) or set(item) != {"option", "evidence", "reason"}:
                raise ValueError("invalid hypothesis fields")
            option, refs, reason = item["option"], item["evidence"], item["reason"]
            if not isinstance(option, str) or option not in q["options"] or option in seen:
                raise ValueError("invalid or duplicate option")
            if (not isinstance(refs, list) or not refs or any(not isinstance(r, str) or
                    r not in q["evidence"] or r not in packet["evidence"] for r in refs)):
                raise ValueError("hypothesis needs scoped evidence references")
            if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
                raise ValueError("expected a concise reason")
            seen.add(option)
    return result


def resolution_key(packet, model, thinking, system, agent):
    return digest(compact(["topology-hypothesis-v1", model, thinking, system, agent, packet]))
