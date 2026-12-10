from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

from .local_network_conversion import loaded_turn_permissions


def find_removable_corridor_geometry_nodes(
    net_file: Path,
    *,
    reference_net_file: Path | None = None,
    max_micro_edge_length_m: float = 1.0,
) -> list[dict[str, Any]]:
    """Find locally provable geometry-only corridor nodes.

    A supplied reference must omit the candidate. Without a reference, its
    absence remains unknown. A candidate must be a priority node and have
    exactly one straight lane-preserving continuation per incoming lane, and
    connect edges with identical type, lane semantics, OSM params, and a
    non-empty road name. At least one incident edge must be a micro segment.
    """
    if max_micro_edge_length_m <= 0:
        raise ValueError("max_micro_edge_length_m must be positive")
    root = ET.parse(net_file).getroot()
    reference_node_ids = _reference_node_ids(reference_net_file)
    edges = {
        edge.attrib["id"]: edge
        for edge in root.findall("edge")
        if edge.attrib.get("id")
        and not edge.attrib["id"].startswith(":")
        and edge.attrib.get("from")
        and edge.attrib.get("to")
    }
    incident: dict[str, list[ET.Element]] = defaultdict(list)
    for edge in edges.values():
        incident[edge.attrib["from"]].append(edge)
        incident[edge.attrib["to"]].append(edge)

    local_connections: dict[str, list[ET.Element]] = defaultdict(list)
    for connection in root.findall("connection"):
        from_edge = edges.get(connection.attrib.get("from", ""))
        to_edge = edges.get(connection.attrib.get("to", ""))
        if from_edge is None or to_edge is None:
            continue
        node_id = from_edge.attrib.get("to", "")
        if node_id and node_id == to_edge.attrib.get("from", ""):
            local_connections[node_id].append(connection)
    modal_internal_node_ids = {
        _internal_owner_id(edge.attrib.get("id", ""))
        for edge in root.findall("edge")
        if edge.attrib.get("function") in {"crossing", "walkingarea"}
    }
    crossing_protected_edge_ids = {
        edge_id
        for edge in root.findall("edge")
        if edge.attrib.get("function") == "crossing"
        for edge_id in edge.attrib.get("crossingEdges", "").split()
        if edge_id
    }

    candidates: list[dict[str, Any]] = []
    permissions = None
    for junction in root.findall("junction"):
        node_id = junction.attrib.get("id", "")
        node_edges = incident.get(node_id, [])
        if not node_id or node_id.startswith(":") or junction.attrib.get("type") != "priority":
            continue
        if node_id in modal_internal_node_ids:
            continue
        if reference_node_ids is not None and node_id in reference_node_ids:
            continue
        if len(node_edges) not in {2, 4} or any(edge.attrib.get("function") for edge in node_edges):
            continue
        if any(edge.attrib.get("id", "") in crossing_protected_edge_ids for edge in node_edges):
            continue
        edge_lengths = [_edge_length(edge) for edge in node_edges]
        if not edge_lengths or min(edge_lengths) > max_micro_edge_length_m:
            continue
        names = {_edge_name(edge) for edge in node_edges}
        if len(names) != 1 or not next(iter(names), ""):
            continue
        if len({_edge_params(edge) for edge in node_edges}) != 1:
            continue
        if len({edge.attrib.get("type", "") for edge in node_edges}) != 1:
            continue
        if len({_lane_semantic_signature(edge) for edge in node_edges}) != 1:
            continue

        incoming = [edge for edge in node_edges if edge.attrib.get("to") == node_id]
        outgoing = [edge for edge in node_edges if edge.attrib.get("from") == node_id]
        external_nodes = {
            edge.attrib.get("from") if edge.attrib.get("to") == node_id else edge.attrib.get("to")
            for edge in node_edges
        }
        connections = local_connections.get(node_id, [])
        expected_connection_count = sum(len(edge.findall("lane")) for edge in incoming)
        if len(incoming) != len(outgoing) or len(external_nodes) != 2:
            continue
        if len(connections) != expected_connection_count or any(connection.attrib.get("tl") for connection in connections):
            continue
        if not _connections_are_lane_preserving_straights(connections, edges):
            continue
        if permissions is None:
            permissions = loaded_turn_permissions(root)
        if not _connections_preserve_access(connections, edges, permissions, root.get("version", "0.0")):
            continue

        params = dict(_edge_params(node_edges[0]))
        candidates.append(
            {
                "node_id": node_id,
                "corridor_name": next(iter(names)),
                "corridor_ref": params.get("ref", ""),
                "edge_type": node_edges[0].attrib.get("type", ""),
                "incident_edge_ids": sorted(edge.attrib["id"] for edge in node_edges),
                "incoming_edge_count": len(incoming),
                "outgoing_edge_count": len(outgoing),
                "lane_count_per_edge": len(node_edges[0].findall("lane")),
                "minimum_incident_edge_length_m": round(min(edge_lengths), 3),
                "reference_node_absent": True if reference_node_ids is not None else None,
                "proof": "same_corridor_same_semantics_lane_preserving_micro_segment",
            }
        )
    return sorted(candidates, key=lambda item: str(item["node_id"]))


def _connections_are_lane_preserving_straights(
    connections: list[ET.Element], edges: dict[str, ET.Element]
) -> bool:
    seen_from_lanes: set[tuple[str, str]] = set()
    for connection in connections:
        from_edge = edges[connection.attrib["from"]]
        to_edge = edges[connection.attrib["to"]]
        if from_edge.attrib.get("from") == to_edge.attrib.get("to"):
            return False
        if connection.attrib.get("fromLane") != connection.attrib.get("toLane"):
            return False
        if connection.attrib.get("dir") not in {"s", ""}:
            return False
        signature = (connection.attrib["from"], connection.attrib.get("fromLane", ""))
        if signature in seen_from_lanes:
            return False
        seen_from_lanes.add(signature)
    return True


def _connections_preserve_access(connections, edges, permissions, network_version):
    from .osm_access import _permission_set
    for row in connections:
        key = (row.get("from"), int(row.get("fromLane")), row.get("to"), int(row.get("toLane")))
        allowed = [_permission_set(edges[edge].findall("lane")[index].attrib, network_version=network_version)
                   for edge, index in (key[:2], key[2:])]
        if permissions.get(key) != allowed[0] & allowed[1]:
            return False
    return True


def validate_merged_road_access(source_root, candidate_root, aliases, *, target_ids=None):
    """A geometry merge must retain lane access and every absorbed continuation."""
    if target_ids is not None and set(target_ids) != set(aliases):
        raise ValueError("The requested geometry merge was not fully realized on its declared source roads.")
    if not aliases:
        return
    from .osm_access import _permission_set
    before = {row.get("id"): row for row in source_root.findall("edge")}
    after = {row.get("id"): row for row in candidate_root.findall("edge")}
    collapsed = [row for row in source_root.findall("connection")
                 if row.get("from") in aliases and row.get("to") in aliases
                 and aliases[row.get("from")] == aliases[row.get("to")]]
    required = {(first, str(index), last, str(index)) for first in aliases for last in aliases
                if aliases[first] == aliases[last] and before[first].get("to") == before[last].get("from")
                for index in range(len(before[first].findall("lane")))}
    observed = {tuple(row.get(key) for key in ("from", "fromLane", "to", "toLane")) for row in collapsed}
    if required != observed or not _connections_preserve_access(collapsed, before,
            loaded_turn_permissions(source_root), source_root.get("version", "0.0")):
        raise ValueError("A geometry merge would lose source interior lane access restrictions or continuations.")
    for merged in set(aliases.values()):
        allowed = [_permission_set(lane.attrib, network_version=candidate_root.get("version", "0.0"))
                   for lane in after[merged].findall("lane")]
        if any([_permission_set(lane.attrib, network_version=source_root.get("version", "0.0"))
                for lane in before[member].findall("lane")] != allowed
                for member, target in aliases.items() if target == merged):
            raise ValueError("A geometry merge changed source lane permissions or lane count.")


def audit_alias_normalized_connections(source_file: Path, candidate_file: Path, *, source_lane_indices=None) -> dict[str, Any]:
    source_root = ET.parse(source_file).getroot()
    candidate_root = ET.parse(candidate_file).getroot()
    aliases = _corridor_edge_aliases(source_root, candidate_root)
    access = {"status": "pass"}
    try:
        validate_merged_road_access(source_root, candidate_root, aliases)
    except ValueError as error:
        access = {"status": "fail", "error": str(error)}
    source_all, source_controlled, collapsed, removed = _connection_counters(source_root, aliases, source_lane_indices)
    candidate_all, candidate_controlled, _, _ = _connection_counters(candidate_root, {})
    controlled_removed = Counter({key: count for key, count in removed.items() if key[4]})
    all_missing = (source_all - candidate_all) + removed
    all_extra = candidate_all - source_all
    retained_controlled_missing = source_controlled - candidate_controlled
    controlled_missing = retained_controlled_missing + controlled_removed
    controlled_extra = candidate_controlled - source_controlled
    return {
        "status": "pass" if not controlled_missing and not controlled_extra and access["status"] == "pass" else "fail",
        "merged_road_access_preservation": access,
        "edge_alias_count": len(aliases),
        "edge_aliases": dict(sorted(aliases.items())),
        "source_lane_indices": source_lane_indices or {},
        "collapsed_source_connection_count": collapsed,
        "normal_missing_count": sum(all_missing.values()),
        "normal_extra_count": sum(all_extra.values()),
        "controlled_missing_count": sum(controlled_missing.values()),
        "controlled_extra_count": sum(controlled_extra.values()),
        "retained_controlled_missing_count": sum(retained_controlled_missing.values()),
        "declared_removed_count": sum(removed.values()),
        "declared_controlled_removed_count": sum(controlled_removed.values()),
        "declared_removed_sample": _counter_sample(removed),
        "normal_missing_sample": _counter_sample(all_missing),
        "normal_extra_sample": _counter_sample(all_extra),
        "controlled_missing_sample": _counter_sample(controlled_missing),
        "controlled_extra_sample": _counter_sample(controlled_extra),
    }


def _corridor_edge_aliases(source_root: ET.Element, candidate_root: ET.Element) -> dict[str, str]:
    source_edges = {
        edge.attrib["id"]: edge
        for edge in source_root.findall("edge")
        if edge.attrib.get("id") and not edge.attrib["id"].startswith(":")
    }
    aliases: dict[str, str] = {}
    for candidate in candidate_root.findall("edge"):
        candidate_id = candidate.attrib.get("id", "")
        if not candidate_id or candidate_id.startswith(":"):
            continue
        removed_nodes = {
            node_id
            for param in candidate.findall("param")
            if param.attrib.get("key") == "removedNodeIds"
            for node_id in param.attrib.get("value", "").split()
            if node_id
        }
        if not removed_nodes:
            continue
        start = candidate.attrib.get("from", "")
        target = candidate.attrib.get("to", "")
        allowed_nodes = {start, target, *removed_nodes}
        current = start
        previous = ""
        path_ids: list[str] = []
        seen_nodes: set[str] = set()
        while current and current != target and current not in seen_nodes:
            seen_nodes.add(current)
            choices = [
                edge
                for edge in source_edges.values()
                if edge.attrib.get("from") == current
                and edge.attrib.get("to") in allowed_nodes
                and edge.attrib.get("to") != previous
                and edge.attrib.get("type", "") == candidate.attrib.get("type", "")
            ]
            if len(choices) != 1:
                path_ids = []
                break
            edge = choices[0]
            path_ids.append(edge.attrib["id"])
            previous = current
            current = edge.attrib.get("to", "")
        if current == target and len(path_ids) >= 2:
            aliases.update({edge_id: candidate_id for edge_id in path_ids})
    return aliases


def _connection_counters(
    root: ET.Element, aliases: dict[str, str], lane_indices=None
) -> tuple[Counter[tuple[str, ...]], Counter[tuple[str, ...]], int, Counter[tuple[str, ...]]]:
    all_connections: Counter[tuple[str, ...]] = Counter()
    controlled_connections: Counter[tuple[str, ...]] = Counter()
    removed: Counter[tuple[str, ...]] = Counter()
    collapsed = 0
    for connection in root.findall("connection"):
        from_edge = connection.attrib.get("from", "")
        to_edge = connection.attrib.get("to", "")
        if not from_edge or not to_edge or from_edge.startswith(":") or to_edge.startswith(":"):
            continue
        mapped_from = aliases.get(from_edge, from_edge)
        mapped_to = aliases.get(to_edge, to_edge)
        if mapped_from == mapped_to:
            collapsed += 1
            continue
        mapped_lanes = [(lane_indices or {}).get(edge, {}).get(connection.get(key, ""), connection.get(key, ""))
                        for edge, key in ((from_edge, "fromLane"), (to_edge, "toLane"))]
        signature = (
            mapped_from,
            mapped_to,
            mapped_lanes[0] if mapped_lanes[0] is not None else connection.get("fromLane", ""),
            mapped_lanes[1] if mapped_lanes[1] is not None else connection.get("toLane", ""),
            connection.attrib.get("tl", ""),
            connection.attrib.get("linkIndex", ""),
            connection.attrib.get("linkIndex2", ""),
            connection.attrib.get("dir", ""),
        )
        if None in mapped_lanes:
            removed[signature] += 1
            continue
        all_connections[signature] += 1
        if connection.attrib.get("tl"):
            controlled_connections[signature] += 1
    return all_connections, controlled_connections, collapsed, removed


def _counter_sample(counter: Counter[tuple[str, ...]], limit: int = 20) -> list[dict[str, Any]]:
    fields = ("from", "to", "fromLane", "toLane", "tl", "linkIndex", "linkIndex2", "dir")
    return [
        {**dict(zip(fields, signature)), "count": count}
        for signature, count in sorted(counter.items())[:limit]
    ]


def _edge_name(edge: ET.Element) -> str:
    if edge.attrib.get("name"):
        return " ".join(edge.attrib["name"].casefold().split())
    params = dict(_edge_params(edge))
    return " ".join(params.get("name", "").casefold().split())


def _edge_params(edge: ET.Element) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((param.attrib.get("key", ""), param.attrib.get("value", "")) for param in edge.findall("param")))


def _edge_length(edge: ET.Element) -> float:
    values = []
    for lane in edge.findall("lane"):
        try:
            values.append(float(lane.attrib.get("length", "0") or 0))
        except ValueError:
            continue
    return min(values, default=float("inf"))


def _lane_semantic_signature(edge: ET.Element) -> tuple[tuple[str, ...], ...]:
    return tuple(
        (
            lane.attrib.get("index", ""),
            lane.attrib.get("speed", ""),
            lane.attrib.get("allow", ""),
            lane.attrib.get("disallow", ""),
            lane.attrib.get("width", ""),
        )
        for lane in edge.findall("lane")
    )


def _reference_node_ids(reference_net_file: Path | None) -> set[str] | None:
    if reference_net_file is None:
        return None
    root = ET.parse(reference_net_file).getroot()
    return {junction.attrib["id"] for junction in root.findall("junction") if junction.attrib.get("id")}


def _internal_owner_id(edge_id: str) -> str:
    if not edge_id.startswith(":"):
        return ""
    value = edge_id[1:]
    if "_" not in value:
        return value
    return value.rsplit("_", 1)[0]
