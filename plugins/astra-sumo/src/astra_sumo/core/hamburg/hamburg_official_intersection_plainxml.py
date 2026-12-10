"""Materialize one Hamburg official MAP/OCIT-C intersection as SUMO PlainXML.

This is a deliberately narrow, OSM-free topology core.  Hamburg's MAP XML
provides lane and connection identities, the matching MAP KML provides lane
centre-lines and drive-line geometry, and OCIT-C decides which lane-to-lane
vehicle movements and primary/secondary control expressions are admissible.

Only vehicle lanes are materialized in v1.  Bicycle and pedestrian lanes and
movements remain explicit exclusions in the manifest.  The emitted traffic
light program is a one-step all-red structural placeholder: it proves the
controller/link-index topology can be compiled, but it is not field timing and
must not be used as a calibrated simulation program.
"""

from __future__ import annotations

import math
from collections.abc import Sequence




class HamburgOfficialIntersectionPlainXmlError(ValueError):
    """Raised when official evidence cannot support a deterministic candidate."""


def _distance(left: tuple[float, float], right: tuple[float, float]) -> float:
    return math.hypot(left[0] - right[0], left[1] - right[1])


def _angular_endpoint_polygon(
    points: Sequence[tuple[float, float]],
    *,
    center: tuple[float, float],
    tolerance_m: float,
) -> list[tuple[float, float]]:
    unique: list[tuple[float, float]] = []
    for point in points:
        if not any(_distance(point, existing) <= tolerance_m for existing in unique):
            unique.append(point)
    if len(unique) < 3:
        raise HamburgOfficialIntersectionPlainXmlError(
            "official vehicle-lane B endpoints cannot define a junction polygon"
        )
    ordered = sorted(
        unique,
        key=lambda point: math.atan2(point[1] - center[1], point[0] - center[0]),
    )
    area_twice = sum(
        left[0] * right[1] - right[0] * left[1]
        for left, right in zip(ordered, [*ordered[1:], ordered[0]])
    )
    if abs(area_twice) <= tolerance_m * tolerance_m:
        raise HamburgOfficialIntersectionPlainXmlError(
            "official vehicle-lane B endpoint polygon is degenerate"
        )
    if _polygon_has_self_intersection(ordered, tolerance_m=tolerance_m):
        raise HamburgOfficialIntersectionPlainXmlError(
            "official vehicle-lane B endpoint polygon is self-intersecting"
        )
    return ordered


def _polygon_has_self_intersection(
    polygon: Sequence[tuple[float, float]],
    *,
    tolerance_m: float,
) -> bool:
    segments = list(zip(polygon, [*polygon[1:], polygon[0]]))
    count = len(segments)
    for left_index, (left_a, left_b) in enumerate(segments):
        for right_index in range(left_index + 1, count):
            if right_index in {left_index, (left_index + 1) % count}:
                continue
            if left_index == 0 and right_index == count - 1:
                continue
            right_a, right_b = segments[right_index]
            if _proper_segments_intersect(
                left_a,
                left_b,
                right_a,
                right_b,
                tolerance_m=tolerance_m,
            ):
                return True
    return False


def _proper_segments_intersect(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
    *,
    tolerance_m: float,
) -> bool:
    def cross(
        origin: tuple[float, float],
        first: tuple[float, float],
        second: tuple[float, float],
    ) -> float:
        return (first[0] - origin[0]) * (second[1] - origin[1]) - (
            first[1] - origin[1]
        ) * (second[0] - origin[0])

    scale = max(_distance(a, b), _distance(c, d), 1.0)
    threshold = tolerance_m * scale
    ab_c = cross(a, b, c)
    ab_d = cross(a, b, d)
    cd_a = cross(c, d, a)
    cd_b = cross(c, d, b)
    return (
        ab_c * ab_d < -(threshold * threshold)
        and cd_a * cd_b < -(threshold * threshold)
    )
