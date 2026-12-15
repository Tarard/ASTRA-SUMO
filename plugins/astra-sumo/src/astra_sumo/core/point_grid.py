"""Which points lie within a distance of each other, without comparing every pair.

The audits group junctions that are a few metres apart. Comparing every pair of a city network is millions of
distance calls for a few thousand hits; a grid of square cells as wide as the distance leaves only the points of
the neighbouring cells to compare.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

# Cell numbers up to here are whole numbers a float holds exactly, so the division is off by less than one cell.
_MAX_CELL = 2**50


def neighbours_within(points: Sequence[tuple[float, float]], distance: float) -> list[list[int]]:
    """For each point, the indices of the other points with ``math.hypot(dx, dy) <= distance``, ascending.

    The test is the one a loop over all pairs makes, so the result is that of such a loop. Two points within
    ``distance`` are at most one cell apart in exact arithmetic; the cells two away are searched as well, which
    covers the rounding of the division. A point with a coordinate that is not finite is within no distance of
    any point at a finite distance. A distance that gives no usable cell (not finite, not positive, or cells too
    small for the coordinates) falls back to the loop over all pairs.
    """
    count = len(points)
    result: list[list[int]] = [[] for _ in range(count)]
    cells: dict[tuple[int, int], list[int]] = {}
    keys: list[tuple[int, int] | None] = []
    try:
        if not (distance > 0 and math.isfinite(distance)):
            raise OverflowError
        for index, (x, y) in enumerate(points):
            if not (math.isfinite(x) and math.isfinite(y)):
                keys.append(None)
                continue
            key = (math.floor(x / distance), math.floor(y / distance))
            if abs(key[0]) > _MAX_CELL or abs(key[1]) > _MAX_CELL:
                raise OverflowError
            keys.append(key)
            cells.setdefault(key, []).append(index)
    except (OverflowError, ValueError):
        hypot = math.hypot
        for left in range(count):
            left_x, left_y = points[left]
            for right in range(left + 1, count):
                right_x, right_y = points[right]
                if hypot(left_x - right_x, left_y - right_y) <= distance:
                    result[left].append(right)
                    result[right].append(left)
        return result
    hypot = math.hypot
    for index, key in enumerate(keys):
        if key is None:
            continue
        x, y = points[index]
        cell_x, cell_y = key
        found = result[index]
        for near_x in range(cell_x - 2, cell_x + 3):
            for near_y in range(cell_y - 2, cell_y + 3):
                for other in cells.get((near_x, near_y), ()):
                    if other != index:
                        other_x, other_y = points[other]
                        if hypot(x - other_x, y - other_y) <= distance:
                            found.append(other)
        found.sort()
    return result
