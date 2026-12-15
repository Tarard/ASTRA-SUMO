import math

from hypothesis import given, strategies as st

from astra_sumo.core.point_grid import neighbours_within


def _all_pairs(points, distance):
    result = [[] for _ in points]
    for left in range(len(points)):
        for right in range(left + 1, len(points)):
            if math.hypot(points[left][0] - points[right][0], points[left][1] - points[right][1]) <= distance:
                result[left].append(right)
                result[right].append(left)
    return result


# Coordinates on a coarse lattice put many points exactly one distance apart and on cell borders.
_lattice = st.integers(-40, 40).map(lambda value: value * 0.5)
_any_float = st.floats(allow_nan=True, allow_infinity=True, width=64)
_coordinate = st.one_of(_lattice, _lattice, st.floats(-1e3, 1e3), _any_float)
_points = st.lists(st.tuples(_coordinate, _coordinate), max_size=40)
_distance = st.one_of(st.sampled_from([0.5, 1.0, 12.0, 30.0]), st.floats(1e-3, 1e4),
                      st.sampled_from([0.0, -1.0, math.inf, math.nan, 5e-324, 1e-300]))


@given(points=_points, distance=_distance)
def test_the_neighbours_are_those_of_a_loop_over_all_pairs(points, distance) -> None:
    assert neighbours_within(points, distance) == _all_pairs(points, distance)


def test_points_far_from_the_origin_and_tiny_cells_are_still_found() -> None:
    points = [(1e15, -1e15), (1e15 + 2.0, -1e15), (1e15 + 4.0, -1e15 + 2.0), (0.0, 0.0), (3e-9, 4e-9)]
    for distance in (2.0, 3.0, 5e-9, 1e-12):
        assert neighbours_within(points, distance) == _all_pairs(points, distance)
