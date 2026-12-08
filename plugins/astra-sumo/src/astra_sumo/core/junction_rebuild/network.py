"""Read and identify SUMO network elements used by junction reconstruction."""

from __future__ import annotations

import xml.etree.ElementTree as ET


GEOMETRY_RESTORE_LANE_ATTRS = (
    "speed",
    "shape",
    "length",
    "width",
    "endOffset",
    "customShape",
    "outlineShape",
)


def _split(value: str) -> list[str]:
    return [part for part in value.split() if part]


def _net_lane_counts(root: ET.Element) -> dict[str, int]:
    counts: dict[str, int] = {}
    for edge in root.findall("edge"):
        edge_id = edge.attrib.get("id")
        if edge_id:
            counts[edge_id] = max(1, len(edge.findall("lane")))
    return counts


def _connection_lane_indices_valid(connection: ET.Element, lane_counts: dict[str, int]) -> bool:
    def _valid(edge_id: str, lane_index: str) -> bool:
        try:
            index = int(lane_index or "0")
        except ValueError:
            return False
        return 0 <= index < lane_counts.get(edge_id, 0)

    return _valid(connection.attrib.get("from", ""), connection.attrib.get("fromLane", "0")) and _valid(
        connection.attrib.get("to", ""),
        connection.attrib.get("toLane", "0"),
    )


def _first_junction_index(root: ET.Element) -> int:
    for index, child in enumerate(list(root)):
        if child.tag == "junction":
            return index
    return len(list(root))
