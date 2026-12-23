"""Apply explicitly reviewed source claims represented in the original packet schema.

These deterministic utilities never call a model or load its caches.
"""
import json
from artifacts import digest


def read_packet(path, records):
    packet = json.loads(path.read_text(encoding="utf-8"))
    unique = {q["id"] for q in packet["questions"]}
    if len(unique) != len(packet["questions"]) or not unique:
        raise ValueError(f"{path.name}: expected unique question IDs")
    for line in packet["lines"].values():
        if line["source"] not in packet["sources"]:
            raise ValueError(f"{path.name}: invalid source reference")
    for q in packet["questions"]:
        if not q.get("connector") and q["record"] not in records:
            raise ValueError(f"{path.name}: invalid complex {q['record']}")
        if not set(q.get("requiredLines", [])) <= packet["lines"].keys():
            raise ValueError(f"{path.name}: invalid required evidence")
    return packet


def validate_answers(answers, packet):
    expected = {q["id"] for q in packet["questions"]}
    if not isinstance(answers, dict) or set(answers) != expected:
        raise ValueError("Kimi returned a different set of question IDs")
    for refs in answers.values():
        if not isinstance(refs, list) or any(
            not isinstance(ref, str) or ref not in packet["lines"] for ref in refs
        ):
            raise ValueError("Kimi referenced a missing evidence line")
    for question in packet["questions"]:
        refs = answers[question["id"]]
        if refs and not set(question.get("requiredLines", [])) <= set(refs):
            raise ValueError(f"Kimi omitted required evidence for {question['id']}")
    return answers


def apply_packets(records, packets, results):
    connectors, source_index = {}, {}
    for packet in packets:
        prefix = packet["id"]
        answer = results.get(prefix, {})
        for label, line in packet["lines"].items():
            source_index[f"{prefix}:{label}"] = {
                "url": packet["sources"][line["source"]],
                "locator": line["locator"],
                "excerptSha256": digest(line["text"]),
            }
        for q in packet["questions"]:
            refs = answer.get(q["id"], [])
            if not refs:
                continue
            if q.get("connector"):
                record = connectors.setdefault(q["record"], {
                    "v": 1, "id": q["record"], "nodes": [], "edges": [], "faces": [], "unknown": [],
                })
            else:
                record = records[q["record"]]
            evidence = ["documented", [f"{prefix}:{ref}" for ref in refs]]
            for field in ("nodes", "edges", "faces"):
                for row in q.get(field, []):
                    item = [*row, evidence]
                    if item not in record[field]:
                        record[field].append(item)
            for ref, field in q.get("resolves", []):
                record["unknown"] = [row for row in record["unknown"] if row[:2] != [ref, field]]
            record["unknown"].extend(row for row in q.get("unknown", []) if row not in record["unknown"])

    validate_graph(records, connectors)
    return connectors, source_index


def validate_graph(records, connectors=None):
    connectors = connectors or {}
    nodes = {}
    stops = {stop["id"] for record in records.values() for stop in record["stops"]}
    network = [*records.values(), *connectors.values()]
    for record in network:
        for node in record["nodes"]:
            node_id, kind, stop, level, coord, evidence = node
            if node_id in nodes or (stop is not None and stop not in stops):
                raise ValueError(f"Duplicate node or unknown station {node_id}")
            nodes[node_id] = kind
    for record in network:
        for face, track, direction, evidence in record["faces"]:
            if nodes.get(face) != "platform" or direction not in ("N", "S"):
                raise ValueError(f"Malformed platform face {face}")
        for start, end, mode, travel, fare, meters, evidence in record["edges"]:
            if start not in nodes or end not in nodes or start == end:
                raise ValueError(f"Invalid edge {start} → {end}")
            if travel not in ("both", "forward") or fare not in ("none", "enter_at_end"):
                raise ValueError(f"Invalid edge directions or fare {start} → {end}")
            if (mode == "gate") != (fare == "enter_at_end"):
                raise ValueError(f"Invalid fare boundary {start} → {end}")
            if mode == "gate" and (nodes[end] != "paid_gate_landing" or nodes[start].startswith("paid")):
                raise ValueError(f"Gate must point toward its paid landing {start} → {end}")
            if meters is not None and (not isinstance(meters, (int, float)) or meters < 0):
                raise ValueError(f"Invalid distance {start} → {end}")
