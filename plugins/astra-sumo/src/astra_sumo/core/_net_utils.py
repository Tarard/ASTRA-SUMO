"""Shared internal helpers for SUMO network geometry, projection, and display-only review overlays."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .artifact_io import write_text_atomic


def parse_shape_points(
    value: str | None,
    *,
    strict_dim: bool = False,
) -> list[tuple[float, float]]:
    """Parse a SUMO space-separated ``x,y[,z]`` shape string into finite 2D points."""
    if not value:
        return []
    points: list[tuple[float, float]] = []
    for raw_point in value.split():
        parts = raw_point.split(",")
        if strict_dim:
            if len(parts) not in (2, 3):
                continue
        elif len(parts) < 2:
            continue
        try:
            x = float(parts[0])
            y = float(parts[1])
            if strict_dim and len(parts) == 3 and not math.isfinite(float(parts[2])):
                continue
        except ValueError:
            continue
        if math.isfinite(x) and math.isfinite(y):
            points.append((x, y))
    return points


def utm_converter_from_root(
    root: ET.Element,
    *,
    require_utm_tag: bool = False,
) -> Callable[[float, float], tuple[float, float]] | None:
    """Return a fast pure-Python UTM-to-WGS84 converter from ``<location>``, or ``None``."""
    from .osm_network import _parse_utm_zone, _utm_to_latlon

    location = root.find("location")
    if location is None:
        return None
    offset_value = location.attrib.get("netOffset", "")
    proj_parameter = location.attrib.get("projParameter", "")
    if not offset_value or (require_utm_tag and "+proj=utm" not in proj_parameter):
        return None
    try:
        x_offset, y_offset = (float(v) for v in offset_value.split(",", 1))
        zone = _parse_utm_zone(proj_parameter)
    except (KeyError, TypeError, ValueError):
        return None
    northern = not any(tok == "+south" or tok.lower() in {"+south=true", "+south=1"} for tok in proj_parameter.split())
    return lambda x, y: _utm_to_latlon(x - x_offset, y - y_offset, zone=zone, northern=northern)


def write_display_overlay_pois(
    path: Path,
    entries: Iterable[tuple[Mapping[str, str], Iterable[tuple[str, Any]]]],
) -> None:
    """Write a display-only SUMO additional overlay (``additional``/``poi``/``param`` only)."""
    root = ET.Element("additional")
    for attrib, params in entries:
        poi = ET.SubElement(root, "poi", {str(k): str(v) for k, v in attrib.items()})
        for key, value in params:
            ET.SubElement(poi, "param", {"key": str(key), "value": str(value)})
    ET.indent(root, space="    ")
    write_text_atomic(path, ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8"))
