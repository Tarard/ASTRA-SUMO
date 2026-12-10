"""Left-hand traffic regions from bundled country boundaries, so the driving side needs no network request.

``data/world/traffic_side_regions.wkb.gz`` holds two multipolygons in WGS84 degrees, made by ``build_regions``
from the Natural Earth 1:10m country boundaries (public domain): the land of the left-hand countries, and the
right-hand land within ``NEIGHBOUR_DEGREES`` of it. An area further than ``MARGIN_DEGREES`` from left-hand land is
right-hand; an area on or near left-hand land and further than the margin from right-hand land is left-hand. An
area within the margin of both is next to a border between the two and is not decided here.
"""
from __future__ import annotations

import gzip
from functools import lru_cache
from importlib import resources
from typing import Any

import shapely
from shapely.geometry import box, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

# About 5.5 km of latitude: wider than the error of the 1:10m boundaries and their simplification.
MARGIN_DEGREES = 0.05
NEIGHBOUR_DEGREES = 1.0
SIMPLIFY_DEGREES = 0.002
DATA_SOURCE = "Natural Earth 1:10m Admin 0 - Countries 5.1.2 (public domain)"
# Natural Earth units without an ISO code that drive on the left: the British bases and the north of Cyprus.
LEFT_HAND_UNITS_WITHOUT_CODE = frozenset({
    "Dhekelia Sovereign Base Area", "Akrotiri Sovereign Base Area", "Northern Cyprus", "Cyprus No Mans Area",
    "Indian Ocean Territories",
})
# Tokelau (TK) is not in the Natural Earth countries: west, south, east, north of its three atolls.
EXTRA_LEFT_HAND_BOXES = ((-172.6, -9.5, -171.1, -8.4),)


def build_regions(features: list[dict[str, Any]], left_hand_codes: frozenset[str]) -> bytes:
    """The gzip-compressed WKB of (left-hand land, right-hand land near it) from Natural Earth country features."""
    left, right = [box(*extra) for extra in EXTRA_LEFT_HAND_BOXES], []
    for feature in features:
        properties = feature["properties"]
        code = str(properties.get("ISO_A2_EH") or "").upper()
        is_left = code in left_hand_codes or properties.get("ADMIN") in LEFT_HAND_UNITS_WITHOUT_CODE
        (left if is_left else right).append(shape(feature["geometry"]).buffer(0))
    left_land = unary_union(left)
    right_land = unary_union(right).intersection(left_land.buffer(NEIGHBOUR_DEGREES))
    regions = shapely.GeometryCollection([
        left_land.simplify(SIMPLIFY_DEGREES, preserve_topology=True),
        right_land.simplify(SIMPLIFY_DEGREES, preserve_topology=True),
    ])
    return gzip.compress(shapely.to_wkb(shapely.set_precision(regions, 1e-4), output_dimension=2), mtime=0)


@lru_cache(maxsize=1)
def _regions() -> tuple[BaseGeometry, BaseGeometry]:
    data = resources.files("astra_sumo").joinpath("data/world/traffic_side_regions.wkb.gz").read_bytes()
    left_land, right_land = shapely.from_wkb(gzip.decompress(data)).geoms
    shapely.prepare(left_land)
    shapely.prepare(right_land)
    return left_land, right_land


def side_of_area(west: float, south: float, east: float, north: float) -> dict[str, Any]:
    """``traffic_side`` of a WGS84 box: left, right, or None when it lies within the margin of both kinds of land."""
    left_land, right_land = _regions()
    area = box(west, south, east, north)
    to_left = float(area.distance(left_land))
    to_right = float(area.distance(right_land)) if to_left <= NEIGHBOUR_DEGREES else None
    # Right-hand land is only stored near left-hand land, so a larger distance is not a measurement.
    near_right = to_right is not None and to_right <= NEIGHBOUR_DEGREES
    report: dict[str, Any] = {"data": DATA_SOURCE, "margin_degrees": MARGIN_DEGREES,
                              "degrees_to_left_hand_land": round(to_left, 4),
                              "degrees_to_right_hand_land": round(to_right, 4) if near_right else None}
    if to_left > MARGIN_DEGREES:
        return {**report, "traffic_side": "right"}
    if to_right is not None and to_right > MARGIN_DEGREES:
        return {**report, "traffic_side": "left"}
    return {**report, "traffic_side": None}
