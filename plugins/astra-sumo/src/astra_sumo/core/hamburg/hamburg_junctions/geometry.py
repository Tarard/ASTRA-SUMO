"""Movement curves, local coordinate helpers and legacy raster envelopes."""

from __future__ import annotations

from collections.abc import Sequence


Point = tuple[float, float]


def _parse_shape(value: str) -> list[Point]:
    return [
        (float(token.split(",")[0]), float(token.split(",")[1]))
        for token in value.split()
        if "," in token
    ]


def _shape(points: Sequence[Point]) -> str:
    return " ".join(f"{x:.3f},{y:.3f}" for x, y in points)
