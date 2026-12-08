from __future__ import annotations

from collections import Counter
import math
from pathlib import Path
from typing import Any, Iterable
import xml.etree.ElementTree as ET



def _extract_teacher_junction_model(root: ET.Element, net_file: Path, junction_id: str) -> dict[str, Any]:
    junction = next((node for node in root.findall("junction") if node.attrib.get("id") == junction_id), None)
    if junction is None:
        raise ValueError(f"junction not found: {junction_id}")

    edges = {edge.attrib["id"]: edge for edge in root.findall("edge") if edge.attrib.get("id")}
    lane_to_edge: dict[str, tuple[str, ET.Element, ET.Element]] = {}
    for edge_id, edge in edges.items():
        for lane in edge.findall("lane"):
            lane_id = lane.attrib.get("id")
            if lane_id:
                lane_to_edge[lane_id] = (edge_id, edge, lane)

    internal_prefix = f":{junction_id}_"
    incoming_edges = sorted(
        {
            edge_id
            for lane_id in _split(junction.attrib.get("incLanes", ""))
            if (lane_entry := lane_to_edge.get(lane_id))
            for edge_id, _edge, _lane in [lane_entry]
            if not edge_id.startswith(":")
            and _edge_allows_non_pedestrian(_edge)
        }
    )
    outgoing_edges = {
        edge_id
        for edge_id, edge in edges.items()
        if not edge_id.startswith(":")
        and edge.attrib.get("from") == junction_id
        and _edge_allows_non_pedestrian(edge)
    }
    for connection in root.findall("connection"):
        source = connection.attrib.get("from", "")
        target = connection.attrib.get("to", "")
        target_edge = edges.get(target)
        if source in incoming_edges and target_edge is not None and not target.startswith(":"):
            if _edge_allows_non_pedestrian(target_edge):
                outgoing_edges.add(target)

    crossings = [
        _internal_edge_record(edge, crossing=True)
        for edge in edges.values()
        if edge.attrib.get("id", "").startswith(internal_prefix) and edge.attrib.get("function") == "crossing"
    ]
    walking_areas = [
        _internal_edge_record(edge)
        for edge in edges.values()
        if edge.attrib.get("id", "").startswith(internal_prefix) and edge.attrib.get("function") == "walkingarea"
    ]
    internal_edges = [
        _internal_edge_record(edge)
        for edge in edges.values()
        if edge.attrib.get("id", "").startswith(internal_prefix)
        and edge.attrib.get("function") not in {"crossing", "walkingarea"}
    ]
    internal_junctions = [
        _junction_record(node)
        for node in root.findall("junction")
        if node.attrib.get("id", "").startswith(internal_prefix)
    ]
    outgoing_edges_sorted = sorted(outgoing_edges)

    vehicle_connections = []
    pedestrian_connections = []
    internal_connections = []
    for connection in root.findall("connection"):
        source = connection.attrib.get("from", "")
        target = connection.attrib.get("to", "")
        if source in incoming_edges and target in outgoing_edges_sorted:
            vehicle_connections.append(_connection_record(connection))
        elif _is_pedestrian_connection(connection, edges, internal_prefix):
            pedestrian_connections.append(_connection_record(connection))
        elif source.startswith(internal_prefix) or target.startswith(internal_prefix):
            internal_connections.append(_connection_record(connection))

    controlled_tl_ids = sorted(
        {
            connection["tl"]
            for connection in vehicle_connections + pedestrian_connections
            if connection.get("tl") and connection.get("linkIndex")
        }
    )
    tl_logic = next((tl for tl in root.findall("tlLogic") if tl.attrib.get("id") == junction_id), None)
    if tl_logic is None and controlled_tl_ids:
        tl_logic = next((tl for tl in root.findall("tlLogic") if tl.attrib.get("id") == controlled_tl_ids[0]), None)
    phases = [dict(phase.attrib) for phase in tl_logic.findall("phase")] if tl_logic is not None else []
    requests = [dict(request.attrib) for request in junction.findall("request")]

    return {
        "net_file": str(net_file),
        "junction_id": junction_id,
        "junction": dict(junction.attrib),
        "requests": requests,
        "approaches": {
            "incoming": [_edge_record(edges[edge_id]) for edge_id in incoming_edges],
            "outgoing": [_edge_record(edges[edge_id]) for edge_id in outgoing_edges_sorted],
        },
        "vehicle_connections": vehicle_connections,
        "internal_connections": internal_connections,
        "internal_edges": internal_edges,
        "internal_junctions": internal_junctions,
        "crossings": crossings,
        "walking_areas": walking_areas,
        "pedestrian_connections": pedestrian_connections,
        "traffic_light": {"attributes": dict(tl_logic.attrib) if tl_logic is not None else {}, "phases": phases},
        "summary": {
            "junction_type": junction.attrib.get("type", ""),
            "incoming_vehicle_edge_count": len(incoming_edges),
            "outgoing_vehicle_edge_count": len(outgoing_edges_sorted),
            "vehicle_connection_count": len(vehicle_connections),
            "internal_edge_count": len(internal_edges),
            "internal_junction_count": len(internal_junctions),
            "internal_connection_count": len(internal_connections),
            "pedestrian_connection_count": len(pedestrian_connections),
            "crossing_count": len(crossings),
            "walkingarea_count": len(walking_areas),
            "request_count": len(requests),
            "tl_phase_count": len(phases),
            "vehicle_connection_dirs": dict(Counter(record["dir"] or "blank" for record in vehicle_connections)),
            "internal_mode_counts": _internal_mode_counts(edges.values(), internal_prefix),
        },
    }


def extract_junction_pattern_index(
    net_file: Path,
    *,
    min_approaches: int = 3,
    max_approaches: int = 4,
    junction_ids: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    root = ET.parse(net_file).getroot()
    allowed_junction_ids = set(junction_ids) if junction_ids is not None else None
    tl_by_id = {tl.attrib["id"]: tl for tl in root.findall("tlLogic") if tl.attrib.get("id")}
    lane_to_edge_id = {
        lane.attrib["id"]: edge.attrib["id"]
        for edge in root.findall("edge")
        if edge.attrib.get("id")
        for lane in edge.findall("lane")
        if lane.attrib.get("id")
    }
    records: list[dict[str, Any]] = []
    for junction in root.findall("junction"):
        junction_id = junction.attrib.get("id", "")
        if not junction_id or junction_id.startswith(":") or junction.attrib.get("type") == "internal":
            continue
        if allowed_junction_ids is not None and junction_id not in allowed_junction_ids:
            continue
        incoming_edge_ids = {
            edge_id
            for lane_id in _split(junction.attrib.get("incLanes", ""))
            if (edge_id := lane_to_edge_id.get(lane_id)) and not edge_id.startswith(":")
        }
        if len(incoming_edge_ids) < min_approaches:
            continue

        model = _extract_teacher_junction_model(root, net_file, junction_id)
        arm_count = _approach_arm_count(model)
        if arm_count < min_approaches or arm_count > max_approaches:
            continue

        vehicle_connections = model["vehicle_connections"]
        pedestrian_connections = model["pedestrian_connections"]
        all_connections = vehicle_connections + pedestrian_connections
        controlled_connections = [
            connection for connection in all_connections if connection["tl"] and connection["linkIndex"]
        ]
        controlled_tl_ids = {connection["tl"] for connection in controlled_connections}
        movement_signature_counts = dict(
            Counter(_movement_signature_key(connection) for connection in vehicle_connections)
        )
        tl_phase_count = sum(
            len(tl_by_id[tl_id].findall("phase")) for tl_id in controlled_tl_ids if tl_id in tl_by_id
        )
        pattern_fields = _pattern_fields(model)
        pattern_fields["tl_phase_count"] = tl_phase_count
        pattern_fields["pattern_key"] = _pattern_key(pattern_fields)
        records.append(
            {
                "junction_id": junction_id,
                **pattern_fields,
                "movement_signature_counts": dict(sorted(movement_signature_counts.items())),
            }
        )
    return records


def summarize_junction_pattern_templates(
    records: list[dict[str, Any]],
    *,
    max_examples: int = 3,
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        pattern_key = str(record.get("pattern_key", ""))
        if pattern_key:
            groups.setdefault(pattern_key, []).append(record)

    templates = []
    for pattern_key, group in groups.items():
        representative = group[0]
        examples = [
            str(record.get("junction_id", ""))
            for record in group
            if str(record.get("junction_id", ""))
        ][:max(0, max_examples)]
        templates.append(
            {
                "pattern_key": pattern_key,
                "pattern_family": representative.get("pattern_family", ""),
                "arm_count": representative.get("arm_count", 0),
                "count": len(group),
                "example_junction_ids": examples,
                "control_type": representative.get("control_type", ""),
                "has_tls": representative.get("has_tls", False),
                "internal_function_counts": dict(representative.get("internal_function_counts", {}) or {}),
                "dir_counts": dict(representative.get("dir_counts", {}) or {}),
                "movement_signature_counts": dict(representative.get("movement_signature_counts", {}) or {}),
                "request_count": representative.get("request_count", 0),
                "request_bit_lengths_ok": representative.get("request_bit_lengths_ok", False),
                "tl_phase_count": representative.get("tl_phase_count", 0),
                "controlled_link_count": representative.get("controlled_link_count", 0),
                "vehicle_connection_count": representative.get("vehicle_connection_count", 0),
            }
        )
    templates.sort(key=lambda item: (-int(item["count"]), str(item["pattern_family"]), str(item["pattern_key"])))
    return templates


def summarize_junction_pattern_policy(records: list[dict[str, Any]]) -> dict[str, Any]:
    family_counts = Counter(
        str(record.get("pattern_family", ""))
        for record in records
        if str(record.get("pattern_family", ""))
    )
    control_counts = Counter(
        "|".join(
            [
                str(record.get("pattern_family", "")),
                str(record.get("control_type", "")),
                "tls" if bool(record.get("has_tls", False)) else "no_tls",
            ]
        )
        for record in records
    )
    return {
        "record_count": len(records),
        "family_counts": dict(sorted(family_counts.items())),
        "control_counts": dict(sorted(control_counts.items())),
    }


def _pattern_fields(model: dict[str, Any]) -> dict[str, Any]:
    summary = model["summary"]
    in_edge_count = int(summary["incoming_vehicle_edge_count"])
    out_edge_count = int(summary["outgoing_vehicle_edge_count"])
    arm_count = _approach_arm_count(model)
    dir_counts = dict(sorted(dict(summary["vehicle_connection_dirs"]).items()))
    all_connections = [
        connection
        for connection in (model.get("vehicle_connections", []) or []) + (model.get("pedestrian_connections", []) or [])
        if isinstance(connection, dict)
    ]
    controlled_link_count = sum(1 for connection in all_connections if connection.get("tl") and connection.get("linkIndex"))
    approach_edge_ids = sorted(
        str(edge.get("edge_id", ""))
        for edge in model.get("approaches", {}).get("incoming", [])
        if isinstance(edge, dict) and edge.get("edge_id")
    )
    internal_function_counts = {
        "crossing": int(summary["crossing_count"]),
        "internal": int(summary.get("internal_edge_count", 0)),
        "walkingarea": int(summary["walkingarea_count"]),
    }
    request_bit_lengths_ok = _request_bit_lengths_ok(model.get("requests", []), int(summary["request_count"]))
    fields = {
        "pattern_family": _pattern_family(arm_count),
        "arm_count": arm_count,
        "control_type": summary.get("junction_type", ""),
        "has_tls": bool(controlled_link_count or int(summary["tl_phase_count"])),
        "approach_edge_ids": approach_edge_ids,
        "in_edge_count": in_edge_count,
        "out_edge_count": out_edge_count,
        "vehicle_connection_count": int(summary["vehicle_connection_count"]),
        "internal_edge_count": int(summary.get("internal_edge_count", 0)),
        "internal_connection_count": int(summary["internal_connection_count"]),
        "internal_function_counts": internal_function_counts,
        "dir_counts": dir_counts,
        "crossing_count": int(summary["crossing_count"]),
        "walkingarea_count": int(summary["walkingarea_count"]),
        "request_count": int(summary["request_count"]),
        "request_bit_lengths_ok": request_bit_lengths_ok,
        "tl_phase_count": int(summary["tl_phase_count"]),
        "controlled_link_count": controlled_link_count,
    }
    return {"pattern_key": _pattern_key(fields), **fields}


def _approach_arm_count(model: dict[str, Any]) -> int:
    approaches = model.get("approaches", {}) if isinstance(model.get("approaches"), dict) else {}
    incoming = _bearing_group_count(approaches.get("incoming", []) or [])
    outgoing = _bearing_group_count(approaches.get("outgoing", []) or [])
    if incoming and outgoing:
        return min(incoming, outgoing)
    return incoming or outgoing


def _bearing_group_count(edges: list[dict[str, Any]], max_delta: float = 20.0) -> int:
    groups: list[float] = []
    unknown = 0
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        try:
            bearing = float(edge["bearing"])
        except (KeyError, TypeError, ValueError):
            unknown += 1
            continue
        if any(_bearing_delta(bearing, group) <= max_delta for group in groups):
            continue
        groups.append(bearing)
    return len(groups) + unknown


def compare_junction_pattern_records(
    teacher: dict[str, Any],
    candidate: dict[str, Any],
    equivalent_approach_edge_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    fields = [
        "approach_edge_ids",
        "control_type",
        "has_tls",
        "internal_function_counts",
        "movement_signature_counts",
        "request_bit_lengths_ok",
    ]
    equivalent_approach_edge_map = equivalent_approach_edge_map or {}
    approach_edge_equivalence_applied = False
    mismatches = []
    for field in fields:
        if field == "approach_edge_ids" and equivalent_approach_edge_map:
            teacher_edges = sorted(equivalent_approach_edge_map.get(edge_id, edge_id) for edge_id in teacher.get(field, []) or [])
            candidate_edges = sorted(candidate.get(field, []) or [])
            if teacher_edges == candidate_edges:
                approach_edge_equivalence_applied = teacher.get(field) != candidate.get(field)
                continue
        if teacher.get(field) != candidate.get(field):
            mismatches.append(field)
    return {
        "status": "fail" if mismatches else "pass",
        "mismatch_fields": mismatches,
        "teacher": {field: teacher.get(field) for field in fields},
        "candidate": {field: candidate.get(field) for field in fields},
        "approach_edge_equivalence_applied": approach_edge_equivalence_applied,
    }


def _pattern_family(arm_count: int) -> str:
    if arm_count == 3:
        return "three_way"
    if arm_count == 4:
        return "four_way"
    return f"{arm_count}_arm"


def _pattern_key(fields: dict[str, Any]) -> str:
    dir_counts = fields.get("dir_counts", {})
    dirs = ",".join(f"{key}:{dir_counts[key]}" for key in sorted(dir_counts)) if isinstance(dir_counts, dict) else ""
    return (
        f"{fields['pattern_family']}|control={fields['control_type'] or 'none'}|dir={dirs or 'none'}|"
        f"veh={fields['vehicle_connection_count']}|tls={fields['controlled_link_count']}/{fields['tl_phase_count']}|"
        f"ped={fields['crossing_count']}/{fields['walkingarea_count']}|"
        f"internal={fields['internal_edge_count']}/{fields['internal_connection_count']}|"
        f"requests={fields['request_count']}"
    )


def _request_bit_lengths_ok(requests: Any, request_count: int) -> bool:
    if not isinstance(requests, list):
        return False
    for request in requests:
        if not isinstance(request, dict):
            return False
        for key in ("response", "foes"):
            value = str(request.get(key, ""))
            if value and len(value) != request_count:
                return False
        cont = str(request.get("cont", ""))
        if cont and len(cont) != 1:
            return False
    return True


def _split(value: str) -> list[str]:
    return [part for part in value.split() if part]


def _lane_allows_non_pedestrian(lane: ET.Element) -> bool:
    allow = set(_split(lane.attrib.get("allow", "")))
    return not allow or allow != {"pedestrian"}


def _edge_allows_non_pedestrian(edge: ET.Element) -> bool:
    lanes = edge.findall("lane")
    return not lanes or any(_lane_allows_non_pedestrian(lane) for lane in lanes)


def _edge_record(edge: ET.Element) -> dict[str, Any]:
    lanes = [_lane_record(lane) for lane in edge.findall("lane")]
    return {
        "edge_id": edge.attrib.get("id", ""),
        "from": edge.attrib.get("from", ""),
        "to": edge.attrib.get("to", ""),
        "type": edge.attrib.get("type", ""),
        "function": edge.attrib.get("function", ""),
        "bearing": _shape_bearing(lanes[0]["shape"] if lanes else ""),
        "lane_count": len(lanes),
        "lanes": lanes,
    }


def _internal_edge_record(edge: ET.Element, crossing: bool = False) -> dict[str, Any]:
    record = _edge_record(edge)
    if crossing:
        record["crossingEdges"] = _split(edge.attrib.get("crossingEdges", ""))
    return record


def _junction_record(junction: ET.Element) -> dict[str, str]:
    return {
        "junction_id": junction.attrib.get("id", ""),
        "type": junction.attrib.get("type", ""),
        "x": junction.attrib.get("x", ""),
        "y": junction.attrib.get("y", ""),
        "incLanes": junction.attrib.get("incLanes", ""),
        "intLanes": junction.attrib.get("intLanes", ""),
        "shape": junction.attrib.get("shape", ""),
        "customShape": junction.attrib.get("customShape", ""),
    }


def _lane_record(lane: ET.Element) -> dict[str, str]:
    return {
        "id": lane.attrib.get("id", ""),
        "index": lane.attrib.get("index", ""),
        "allow": lane.attrib.get("allow", ""),
        "disallow": lane.attrib.get("disallow", ""),
        "speed": lane.attrib.get("speed", ""),
        "length": lane.attrib.get("length", ""),
        "width": lane.attrib.get("width", ""),
        "shape": lane.attrib.get("shape", ""),
        "outlineShape": lane.attrib.get("outlineShape", ""),
    }


def _connection_record(connection: ET.Element) -> dict[str, str]:
    return {
        "from": connection.attrib.get("from", ""),
        "to": connection.attrib.get("to", ""),
        "fromLane": connection.attrib.get("fromLane", ""),
        "toLane": connection.attrib.get("toLane", ""),
        "via": connection.attrib.get("via", ""),
        "tl": connection.attrib.get("tl", ""),
        "linkIndex": connection.attrib.get("linkIndex", ""),
        "dir": connection.attrib.get("dir", ""),
        "state": connection.attrib.get("state", ""),
        "pass": connection.attrib.get("pass", ""),
        "uncontrolled": connection.attrib.get("uncontrolled", ""),
        "allow": connection.attrib.get("allow", ""),
        "disallow": connection.attrib.get("disallow", ""),
        "keepClear": connection.attrib.get("keepClear", ""),
        "contPos": connection.attrib.get("contPos", ""),
        "linkIndex2": connection.attrib.get("linkIndex2", ""),
        "shape": connection.attrib.get("shape", ""),
    }


def _movement_signature_key(connection: dict[str, str]) -> str:
    controlled = str(bool(connection.get("tl") and connection.get("linkIndex"))).lower()
    via = str(bool(connection.get("via"))).lower()
    return (
        f"dir={connection.get('dir') or 'blank'}|state={connection.get('state') or 'blank'}|"
        f"fromLane={connection.get('fromLane') or 'blank'}|toLane={connection.get('toLane') or 'blank'}|"
        f"controlled={controlled}|via={via}"
    )


def _is_pedestrian_connection(
    connection: ET.Element,
    edges: dict[str, ET.Element],
    internal_prefix: str,
) -> bool:
    source = connection.attrib.get("from", "")
    target = connection.attrib.get("to", "")
    if not (source.startswith(internal_prefix) or target.startswith(internal_prefix)):
        return False
    return any(_is_pedestrian_edge(edges.get(edge_id)) for edge_id in (source, target))


def _is_pedestrian_edge(edge: ET.Element | None) -> bool:
    if edge is None:
        return False
    if edge.attrib.get("function") in {"crossing", "walkingarea"}:
        return True
    return not _edge_allows_non_pedestrian(edge)


def _internal_mode_counts(edges: Any, internal_prefix: str) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for edge in edges:
        if not edge.attrib.get("id", "").startswith(internal_prefix):
            continue
        for lane in edge.findall("lane"):
            modes = _split(lane.attrib.get("allow", "")) or ["all"]
            counts.update(modes)
    return dict(counts)


def _bearing_delta(left: Any, right: Any) -> float | None:
    if left is None or right is None:
        return None
    delta = abs(float(left) - float(right)) % 360.0
    return min(delta, 360.0 - delta)


def _shape_bearing(shape: str) -> float | None:
    points = []
    for point in _split(shape):
        parts = point.split(",")
        if len(parts) < 2:
            continue
        points.append((float(parts[0]), float(parts[1])))
    if len(points) < 2:
        return None
    x0, y0 = points[0]
    x1, y1 = points[-1]
    return round(math.degrees(math.atan2(y1 - y0, x1 - x0)) % 360.0, 6)
