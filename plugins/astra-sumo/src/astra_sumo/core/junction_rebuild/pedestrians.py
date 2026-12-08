"""Rebuild and restore pedestrian rings, crossings and walking areas."""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
from pathlib import Path
from .artifacts import _failure


def restore_scoped_pedestrian_internal_semantics_after_normalize(
    *,
    source_net_file: Path,
    target_net_file: Path,
    junction_id: str,
    edge_map: dict[str, str] | None = None,
) -> dict[str, object]:
    """Restore scoped crossing/walkingarea edges dropped by netconvert.

    SUMO may discard a crossing whose OSM-side boundary edge was remapped or
    whose geometry is not reconstructible from plain vehicle links.  The
    teacher replay already contains the audited pedestrian layer, so this
    function overlays only the target cell's crossing/walkingarea edges and
    their connections, then verifies that every source element is represented.
    It never copies pedestrian infrastructure outside the target prefix.
    """

    if not source_net_file.exists() or not target_net_file.exists():
        return _failure("source or target normalized net file is missing")
    try:
        source_root = ET.parse(source_net_file).getroot()
        target_tree = ET.parse(target_net_file)
        target_root = target_tree.getroot()
    except (ET.ParseError, OSError, ValueError) as exc:
        return _failure(f"pedestrian semantic restore parse failed: {type(exc).__name__}: {exc}")

    edge_map = {str(key): str(value) for key, value in (edge_map or {}).items() if str(key) and str(value)}
    internal_prefix = f":{junction_id}_"
    pedestrian_functions = {"crossing", "walkingarea"}
    source_pedestrian_edges = {
        edge.attrib.get("id", ""): edge
        for edge in source_root.findall("edge")
        if edge.attrib.get("id", "").startswith(internal_prefix)
        and edge.attrib.get("function") in pedestrian_functions
    }
    target_edges = {
        edge.attrib.get("id", ""): edge
        for edge in target_root.findall("edge")
        if edge.attrib.get("id")
    }
    replaced_edge_ids: list[str] = []
    added_edge_ids: list[str] = []

    def mapped_pedestrian_edge(source_edge: ET.Element) -> ET.Element:
        clone = copy.deepcopy(source_edge)
        if clone.attrib.get("crossingEdges"):
            clone.set(
                "crossingEdges",
                " ".join(
                    edge_map.get(value, value)
                    for value in clone.attrib.get("crossingEdges", "").split()
                    if value
                ),
            )
        return clone

    for edge_id, source_edge in sorted(source_pedestrian_edges.items()):
        replacement = mapped_pedestrian_edge(source_edge)
        existing = target_edges.get(edge_id)
        if existing is None:
            target_root.append(replacement)
            target_edges[edge_id] = replacement
            added_edge_ids.append(edge_id)
            continue
        index = list(target_root).index(existing)
        target_root.remove(existing)
        target_root.insert(index, replacement)
        target_edges[edge_id] = replacement
        replaced_edge_ids.append(edge_id)

    source_pedestrian_connections = [
        connection
        for connection in source_root.findall("connection")
        if connection.attrib.get("from", "") in source_pedestrian_edges
        or connection.attrib.get("to", "") in source_pedestrian_edges
    ]

    def mapped_connection(source_connection: ET.Element) -> ET.Element:
        attrs = dict(source_connection.attrib)
        for attr in ("from", "to"):
            value = attrs.get(attr, "")
            if value and not value.startswith(":"):
                attrs[attr] = edge_map.get(value, value)
        return ET.Element("connection", attrs)

    def connection_key(connection: ET.Element) -> tuple[str, ...]:
        return tuple(
            connection.attrib.get(attr, "")
            for attr in ("from", "to", "fromLane", "toLane", "via", "tl", "linkIndex")
        )

    target_connections = {connection_key(connection): connection for connection in target_root.findall("connection")}
    added_connection_count = 0
    updated_connection_count = 0
    for source_connection in source_pedestrian_connections:
        mapped = mapped_connection(source_connection)
        key = connection_key(mapped)
        existing = target_connections.get(key)
        if existing is None:
            target_root.append(mapped)
            target_connections[key] = mapped
            added_connection_count += 1
            continue
        before = dict(existing.attrib)
        existing.attrib.clear()
        existing.attrib.update(mapped.attrib)
        if before != existing.attrib:
            updated_connection_count += 1

    missing_edge_ids = sorted(set(source_pedestrian_edges) - set(target_edges))
    missing_connection_keys = sorted(
        set(connection_key(mapped_connection(connection)) for connection in source_pedestrian_connections)
        - set(target_connections)
    )
    missing_crossing_edge_refs = []
    target_edge_ids = set(target_edges)
    for edge in target_edges.values():
        if edge.attrib.get("id") not in source_pedestrian_edges or not edge.attrib.get("crossingEdges"):
            continue
        for referenced_edge_id in edge.attrib.get("crossingEdges", "").split():
            if referenced_edge_id not in target_edge_ids:
                missing_crossing_edge_refs.append(
                    {"crossing_edge_id": edge.attrib.get("id", ""), "referenced_edge_id": referenced_edge_id}
                )
    status = "pass" if not missing_edge_ids and not missing_connection_keys and not missing_crossing_edge_refs else "blocked"
    if source_pedestrian_edges or source_pedestrian_connections:
        ET.indent(target_root, space="    ")
        target_tree.write(target_net_file, encoding="utf-8", xml_declaration=True)
    return {
        "status": status,
        "claim_status": "diagnostic-demo",
        "source_net_file": str(source_net_file),
        "target_net_file": str(target_net_file),
        "junction_id": junction_id,
        "source_pedestrian_edge_count": len(source_pedestrian_edges),
        "source_pedestrian_connection_count": len(source_pedestrian_connections),
        "replaced_pedestrian_edge_count": len(replaced_edge_ids),
        "replaced_pedestrian_edge_ids": replaced_edge_ids,
        "added_pedestrian_edge_count": len(added_edge_ids),
        "added_pedestrian_edge_ids": added_edge_ids,
        "added_pedestrian_connection_count": added_connection_count,
        "updated_pedestrian_connection_count": updated_connection_count,
        "missing_pedestrian_edge_ids": missing_edge_ids,
        "missing_pedestrian_connection_keys": missing_connection_keys,
        "missing_crossing_edge_refs": missing_crossing_edge_refs,
        "policy": "scoped teacher crossing/walkingarea overlay; no outside-cell pedestrian copy",
    }
