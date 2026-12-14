"""Invariants of the geometry behind the movement conflict graph (``corridor/conflict_graph.py``).

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (every case of a bounded grid), PROVED-SYMBOLIC
(z3 over the reals, a model of the formula), TESTED (hypothesis, evidence only) or REFUTED (pinned).
"""
from __future__ import annotations

import itertools
import math

import pytest
from hypothesis import given, strategies as st

from astra_sumo.corridor import conflict_graph as cg

shapely = pytest.importorskip("shapely")
from shapely.geometry import LineString, Point  # noqa: E402

GRID = [(x, y) for x in range(4) for y in range(4)]
# Half-metre steps are exact in binary floating point, so every orientation below is computed without rounding.
_COORDINATE = st.integers(0, 24).map(lambda step: step * 0.5)
_POINT = st.tuples(_COORDINATE, _COORDINATE)
_SEGMENT = st.tuples(_POINT, _POINT)
_POLYLINE = st.lists(_POINT, min_size=2, max_size=4).map(tuple)


def _shape(segment):
    return Point(segment[0]) if segment[0] == segment[1] else LineString(segment)


@st.composite
def _geometries(draw, *, polylines: int = 2):
    return cg._MovementGeometry(
        polylines=tuple(draw(st.lists(_POLYLINE, min_size=1, max_size=polylines))),
        half_width_m=draw(st.sampled_from([0.5, 1.6])),
        source_boundary_port_id=draw(st.sampled_from(["port1", "port2"])),
        source_lane_role_id=draw(st.sampled_from(["from1", "from2", "from3"])),
        destination_lane_role_id=draw(st.sampled_from(["to1", "to2", "to3"])))


# orientation --------------------------------------------------------------------------------------------------

def test_orientation_changes_sign_when_two_points_swap_over_the_reals():
    """PROVED-SYMBOLIC (model): z3 proves over the reals that the cross product behind ``_orientation`` changes
    sign when any two of its points swap, keeps it under a cyclic shift and under a common translation, and is
    zero when two points are the same."""
    z3 = pytest.importorskip("z3")
    ax, ay, bx, by, cx, cy, tx, ty = z3.Reals("ax ay bx by cx cy tx ty")

    def orientation(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    a, b, c = (ax, ay), (bx, by), (cx, cy)
    moved = [(point[0] + tx, point[1] + ty) for point in (a, b, c)]
    for claim in (orientation(a, b, c) == -orientation(b, a, c), orientation(a, b, c) == -orientation(a, c, b),
                  orientation(a, b, c) == orientation(b, c, a), orientation(a, b, c) == orientation(*moved),
                  orientation(a, a, c) == 0, orientation(a, b, b) == 0):
        solver = z3.Solver()
        solver.add(z3.Not(claim))
        assert solver.check() == z3.unsat, claim


@given(a=_POINT, b=_POINT, c=_POINT)
def test_orientation_of_grid_points_is_exactly_antisymmetric(a, b, c):
    """TESTED: on half-metre coordinates the float ``_orientation`` has the exact symmetries of the model."""
    value = cg._orientation(a, b, c)
    assert value == -cg._orientation(b, a, c) == -cg._orientation(a, c, b) == cg._orientation(b, c, a)


# segment relation and distance --------------------------------------------------------------------------------

def test_segment_relation_and_distance_agree_with_shapely_on_every_pair_of_a_grid():
    """PROVED-EXHAUSTIVE (bounded): for every pair of segments between the 16 points of a 4 x 4 grid, zero-length
    segments included (65 536 pairs), ``proper`` is exactly a crossing of the two interiors,
    ``collinear-overlap`` exactly a shared stretch of positive length, the relation is the same with the
    arguments swapped and with either segment reversed, and the distance is the true distance (zero exactly when
    the segments meet)."""
    segments = [(a, b) for a in GRID for b in GRID]
    shapes = {segment: _shape(segment) for segment in segments}
    for first, second in itertools.product(segments, repeat=2):
        relation = cg._segment_relation(first, second)
        one, other = shapes[first], shapes[second]
        shared = one.intersection(other)
        assert (relation == "proper") == bool(one.crosses(other)), (first, second)
        assert (relation == "collinear-overlap") == (shared.length > 0), (first, second)
        assert relation == cg._segment_relation(second, first) == cg._segment_relation(first[::-1], second)
        distance = cg._segment_distance(first, second)
        assert distance == pytest.approx(one.distance(other), abs=1e-12), (first, second)
        assert (distance == 0.0) == (not shared.is_empty), (first, second)
        assert distance == cg._segment_distance(second, first)


@given(first=_SEGMENT, second=_SEGMENT)
def test_segment_distance_is_the_true_distance_on_a_finer_grid(first, second):
    """TESTED: the same agreement with shapely on half-metre coordinates up to 12 m."""
    distance = cg._segment_distance(first, second)
    assert distance == pytest.approx(_shape(first).distance(_shape(second)), abs=1e-9)
    assert distance == cg._segment_distance(second, first)
    assert distance == pytest.approx(cg._segment_distance(first[::-1], second[::-1]), abs=1e-12)
    assert cg._segment_relation(first, second) == cg._segment_relation(second, first)


@given(point=_POINT, segment=_SEGMENT)
def test_point_segment_distance_is_at_most_the_distance_to_either_end(point, segment):
    """TESTED: the distance to a segment is not negative, not larger than the distance to either end, zero at
    the ends, and that to the one point of a zero-length segment."""
    distance = cg._point_segment_distance(point, segment)
    assert 0.0 <= distance <= min(math.dist(point, segment[0]), math.dist(point, segment[1])) + 1e-12
    assert cg._point_segment_distance(segment[0], segment) == 0.0 == cg._point_segment_distance(segment[1], segment)
    assert cg._point_segment_distance(point, (point, point)) == 0.0


def test_crossing_angle_on_every_pair_of_a_grid():
    """PROVED-EXHAUSTIVE (bounded, the same 65 536 pairs): the angle is None exactly when a segment has no
    length, else within 0..90 degrees, the same with the arguments swapped and with either segment reversed,
    0 exactly for parallel segments and 90 exactly for perpendicular ones."""
    segments = [(a, b) for a in GRID for b in GRID]
    for first, second in itertools.product(segments, repeat=2):
        angle = cg._crossing_angle(first, second)
        if first[0] == first[1] or second[0] == second[1]:
            assert angle is None
            continue
        u = (first[1][0] - first[0][0], first[1][1] - first[0][1])
        v = (second[1][0] - second[0][0], second[1][1] - second[0][1])
        assert 0.0 <= angle <= 90.0
        assert angle == cg._crossing_angle(second, first)
        assert angle == cg._crossing_angle(first[::-1], second) == cg._crossing_angle(first, second[::-1])
        assert (angle == 0.0) == (u[0] * v[1] - u[1] * v[0] == 0)
        assert (angle == 90.0) == (u[0] * v[0] + u[1] * v[1] == 0)


def test_parallel_diagonal_segments_have_no_angle_between_them():
    """REFUTED, fixed: the angle of two exactly parallel diagonal segments was 1.2e-6 degrees (the arc cosine of
    a rounded quotient), above the 1e-6 degrees ``_interior_vertex_crossing_angle`` takes for a crossing. Two
    paths that only touch at a shared inner vertex were a confirmed centerline crossing when they ran diagonally
    and a potential proximity conflict when the same figure ran along an axis. The angle is now exactly 0."""
    assert cg._crossing_angle(((0.0, 0.0), (2.0, 2.0)), ((0.0, 1.0), (2.0, 3.0))) == 0.0

    def touching(points_a, points_b):
        def movement(points, name):
            return cg._MovementGeometry(polylines=(tuple(points),), half_width_m=1.6,
                                        source_boundary_port_id=f"port{name}", source_lane_role_id=f"from{name}",
                                        destination_lane_role_id=f"to{name}")
        return cg._geometry_conflict(movement(points_a, "a"), movement(points_b, "b"), envelope_margin_m=0.25)

    diagonal = touching([(0.0, 0.0), (1.0, 1.0), (2.0, 2.0)], [(0.0, 1.0), (1.0, 1.0), (2.0, 3.0)])
    along_axis = touching([(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)], [(0.0, 1.0), (1.0, 0.0), (2.0, 1.0)])
    assert diagonal[0] == along_axis[0] == "lane-envelope-proximity"


def test_paths_that_share_a_stretch_along_an_axis_overlap():
    """REFUTED, fixed: ``_segment_relation`` asked for an overlap of the extents along both axes, which a
    vertical or horizontal line never has, so two movements sharing such a stretch were no conflict at all while
    the same paths drawn diagonally were a confirmed ``collinear-path-overlap``. An overlap along either axis now
    counts."""
    assert cg._segment_relation(((0, 0), (0, 1)), ((0, 0), (0, 1))) == "collinear-overlap"

    def conflict(points_a, points_b):
        def movement(points, name):
            return cg._MovementGeometry(polylines=(tuple(points),), half_width_m=1.6,
                                        source_boundary_port_id=f"port{name}", source_lane_role_id=f"from{name}",
                                        destination_lane_role_id=f"to{name}")
        return cg._geometry_conflict(movement(points_a, "a"), movement(points_b, "b"), envelope_margin_m=0.25)

    expected = ("collinear-path-overlap", 0.0, 0.0)
    assert conflict([(0.0, 0.0), (0.0, 10.0)], [(0.0, 2.0), (0.0, 8.0)]) == expected
    assert conflict([(0.0, 0.0), (10.0, 0.0)], [(2.0, 0.0), (8.0, 0.0)]) == expected
    assert conflict([(0.0, 0.0), (10.0, 10.0)], [(2.0, 2.0), (8.0, 8.0)]) == expected


# conflict of two movements ------------------------------------------------------------------------------------

def test_two_paths_that_touch_twice_conflict_whichever_comes_first():
    """REFUTED, fixed: ``_geometry_conflict`` was not symmetric. With two segment pairs equally close (two
    touching points) the angle of the first pair met decided, so these paths were no conflict one way round and
    a potential conflict at 81 degrees the other way. The widest angle among the closest pairs now counts."""
    first = cg._MovementGeometry(polylines=(((0.0, 0.0), (10.0, 0.0), (20.0, 5.0)),), half_width_m=1.6,
                                 source_boundary_port_id="port1", source_lane_role_id="from1",
                                 destination_lane_role_id="to1")
    second = cg._MovementGeometry(polylines=(((20.0, 5.0), (30.0, -9.0), (0.0, 0.0)),), half_width_m=1.6,
                                  source_boundary_port_id="port2", source_lane_role_id="from2",
                                  destination_lane_role_id="to2")
    one_way = cg._geometry_conflict(first, second, envelope_margin_m=0.25)
    other_way = cg._geometry_conflict(second, first, envelope_margin_m=0.25)
    assert one_way == other_way
    assert one_way[0] == "lane-envelope-proximity" and one_way[1] == 0.0 and one_way[2] == pytest.approx(81.027373)


@given(first=_geometries(polylines=1), second=_geometries(polylines=1), margin=st.sampled_from([0.0, 0.25, 1.0]))
def test_the_conflict_of_two_single_paths_does_not_depend_on_their_order(first, second, margin):
    """TESTED: reason, distance and angle are the same for (a, b) and (b, a) when each movement has one path."""
    assert cg._geometry_conflict(first, second, envelope_margin_m=margin) \
        == cg._geometry_conflict(second, first, envelope_margin_m=margin)


@given(first=_geometries(), second=_geometries(), margin=st.sampled_from([0.0, 0.25, 1.0]))
def test_the_reason_and_distance_of_a_conflict_do_not_depend_on_the_order_of_the_movements(first, second, margin):
    """TESTED: with several path variants per movement the reason and the distance are the same both ways."""
    one_way = cg._geometry_conflict(first, second, envelope_margin_m=margin)
    other_way = cg._geometry_conflict(second, first, envelope_margin_m=margin)
    assert (one_way is None) == (other_way is None)
    if one_way is not None:
        assert one_way[:2] == other_way[:2]


def _moved(geometry: cg._MovementGeometry, move) -> cg._MovementGeometry:
    return cg._MovementGeometry(
        polylines=tuple(tuple(move(point) for point in polyline) for polyline in geometry.polylines),
        half_width_m=geometry.half_width_m, source_boundary_port_id=geometry.source_boundary_port_id,
        source_lane_role_id=geometry.source_lane_role_id, destination_lane_role_id=geometry.destination_lane_role_id)


@given(first=_geometries(), second=_geometries())
def test_a_conflict_does_not_depend_on_where_or_which_way_round_the_junction_lies(first, second):
    """TESTED: the reason and the distance are the same after a quarter turn, a mirror image and a shift by whole
    half metres (all exact on half-metre coordinates)."""
    expected = cg._geometry_conflict(first, second, envelope_margin_m=0.25)
    for move in (lambda p: (-p[1], p[0]), lambda p: (p[1], p[0]), lambda p: (p[0] + 100.5, p[1] - 7.0)):
        moved = cg._geometry_conflict(_moved(first, move), _moved(second, move), envelope_margin_m=0.25)
        assert (moved is None) == (expected is None)
        if expected is not None:
            assert moved[0] == expected[0] and moved[1] == pytest.approx(expected[1], abs=1e-9)


@given(first=_geometries(), second=_geometries())
def test_a_conflict_has_a_reason_that_fits_the_two_paths(first, second):
    """TESTED: movements from one lane never conflict; a shared destination is a merge; a crossing or an overlap
    has distance zero; a proximity conflict lies within the two half widths and the margin, at 20 degrees or
    more, and never between lanes of one approach."""
    result = cg._geometry_conflict(first, second, envelope_margin_m=0.25)
    if first.source_lane_role_id == second.source_lane_role_id:
        assert result is None
        return
    if first.destination_lane_role_id == second.destination_lane_role_id:
        assert result is not None and result[0] == "shared-destination-merge"
        return
    if result is None:
        return
    reason, distance, angle = result
    assert reason in {"centerline-crossing", "collinear-path-overlap", "lane-envelope-proximity"}
    if reason == "lane-envelope-proximity":
        assert distance <= first.half_width_m + second.half_width_m + 0.25 and angle >= 20.0
        assert first.source_boundary_port_id != second.source_boundary_port_id
    else:
        assert distance == 0.0


@given(geometries=st.lists(_geometries(), min_size=2, max_size=6), margin=st.sampled_from([0.0, 0.25, 1.0]))
def test_the_broad_phase_keeps_every_pair_that_conflicts(geometries, margin):
    """TESTED: "conservatively reject pairs whose expanded boxes cannot interact": every pair of movements with a
    conflict is among the candidates; the candidates are sorted, unique, ordered pairs of different lanes."""
    named = {f"movement{index}": geometry for index, geometry in enumerate(geometries)}
    candidates = cg._candidate_geometry_pairs(named, envelope_margin_m=margin)
    assert list(candidates) == sorted(set(candidates))
    for one, other in candidates:
        assert one < other and named[one].source_lane_role_id != named[other].source_lane_role_id
    for one, other in itertools.combinations(sorted(named), 2):
        if cg._geometry_conflict(named[one], named[other], envelope_margin_m=margin) is not None:
            assert (one, other) in candidates


def test_two_movements_without_a_destination_merge_only_when_they_are_near():
    """REFUTED assumption: the broad phase and the pairwise test agree for every geometry. Two movements whose
    destination lane is the empty string count as a shared-destination merge in ``_geometry_conflict`` (equal
    strings), but the broad phase groups only non-empty destinations, so far apart they are never compared. A
    canonical snapshot always carries stable ids there, so the graph of a real network is not affected."""
    def lost(offset: float) -> cg._MovementGeometry:
        return cg._MovementGeometry(polylines=(((offset, 0.0), (offset + 5.0, 0.0)),), half_width_m=1.6,
                                    source_boundary_port_id=f"port{offset}", source_lane_role_id=f"from{offset}",
                                    destination_lane_role_id="")
    near, far = lost(0.0), lost(500.0)
    assert cg._geometry_conflict(near, far, envelope_margin_m=0.25)[0] == "shared-destination-merge"
    assert cg._candidate_geometry_pairs({"a": near, "b": far}, envelope_margin_m=0.25) == ()


def test_expanded_bounds_contain_every_point_within_the_half_width():
    """PROVED-EXHAUSTIVE (bounded: every segment of the 4 x 4 grid x two half widths x two margins): the box of a
    movement contains each of its points moved by up to the half width plus the margin along either axis."""
    for a, b in itertools.product(GRID, repeat=2):
        for half_width, margin in itertools.product([0.5, 1.6], [0.0, 0.125]):
            geometry = cg._MovementGeometry(polylines=((a, b),), half_width_m=half_width, source_boundary_port_id="p",
                                            source_lane_role_id="s", destination_lane_role_id="d")
            west, south, east, north = cg._expanded_geometry_bounds(geometry, extra_margin_m=margin)
            reach = half_width + margin
            for x, y in (a, b):
                assert west <= x - reach and x + reach <= east and south <= y - reach and y + reach <= north
