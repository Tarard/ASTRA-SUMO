import math

from hypothesis import given, strategies as st

from astra_sumo.core.reference.reference_hierarchy import _edge_distance, _EdgeBoxes, _nearest_edge

# What the distance formulas raise for shapes they cannot measure: two points closer than a float can square,
# or points on opposite sides of the globe.
_NOT_MEASURABLE = (ValueError, OverflowError, ZeroDivisionError)


def _measured_in_order(edge, candidates):
    """The nearest candidate as a loop over every candidate finds it, or the error that loop raises."""
    best_edge, best_distance = None, math.inf
    try:
        for candidate in candidates:
            distance = _edge_distance(edge, candidate)
            if distance < best_distance:
                best_edge, best_distance = candidate, distance
    except _NOT_MEASURABLE as error:
        return type(error), str(error)
    return best_edge, best_distance


def _found(edge, candidates, boxes):
    try:
        found = _nearest_edge(edge, candidates, boxes)
    except _NOT_MEASURABLE as error:
        return type(error), str(error)
    return found["edge"], found["distance_m"]


def _same(found, expected) -> bool:
    return found[0] is expected[0] and found[1] == expected[1]


# Shapes on a coarse lattice give many equal distances, so the first of several nearest edges must be kept.
_odd_number = st.sampled_from([math.nan, math.inf, -math.inf, 1e300, 1e-200])
_metre = st.one_of(st.integers(-40, 40).map(lambda value: value * 25.0), st.floats(-2000, 2000))
_plane_points = st.lists(st.tuples(_metre, _metre), max_size=4)
_degree_step = st.integers(-40, 40).map(lambda value: value * 0.0005)
_latitude = st.one_of(_degree_step.map(lambda value: 48.76 + value), st.floats(48.7, 48.8))
_longitude = st.one_of(_degree_step.map(lambda value: 11.42 + value), st.floats(11.3, 11.5))
_geo_points = st.lists(st.tuples(_latitude, _longitude), max_size=4)
_any_points = st.lists(st.tuples(st.one_of(st.floats(-95, 95), _odd_number), st.one_of(st.floats(-200, 200), _odd_number)),
                       max_size=3)


@st.composite
def _edges(draw, geo=_geo_points):
    shape = draw(st.one_of(_plane_points, st.lists(st.tuples(st.one_of(_metre, _odd_number), _metre), max_size=3)))
    geo_shape = draw(st.one_of(st.just([]), geo, geo))
    return {"shape": shape, "geo_shape": geo_shape}


@given(edge=_edges(), candidates=st.lists(_edges(), max_size=25), picks=st.lists(st.integers(0, 24), max_size=12))
def test_the_nearest_edge_is_the_one_a_measure_of_every_candidate_finds(edge, candidates, picks) -> None:
    boxes = _EdgeBoxes(candidates)
    assert _same(_found(edge, candidates, boxes), _measured_in_order(edge, candidates))
    some = [candidates[index] for index in sorted(set(picks)) if index < len(candidates)]
    assert _same(_found(edge, some, boxes), _measured_in_order(edge, some))
    # A candidate the boxes do not hold is measured like every other one.
    with_stranger = [*some, dict(edge)]
    assert _same(_found(edge, with_stranger, boxes), _measured_in_order(edge, with_stranger))


@given(edge=_edges(geo=st.one_of(_geo_points, _any_points)),
       candidates=st.lists(_edges(geo=st.one_of(_geo_points, _any_points)), max_size=12))
def test_no_box_promises_more_distance_than_is_measured(edge, candidates) -> None:
    boxes = _EdgeBoxes(candidates)
    for bound, candidate in zip(boxes.least_distances(edge, candidates) if candidates else [], candidates):
        try:
            distance = _edge_distance(edge, candidate)
        except _NOT_MEASURABLE:
            assert bound < 0  # measured whatever was found before, so the error is raised as without boxes
            continue
        assert distance != distance or bound <= distance
    assert _same(_found(edge, candidates, boxes), _measured_in_order(edge, candidates))


def test_far_edges_are_not_measured(monkeypatch) -> None:
    from astra_sumo.core.reference import reference_hierarchy

    near = {"shape": [(0.0, 0.0), (10.0, 0.0)], "geo_shape": [(48.76, 11.42), (48.76, 11.4201)]}
    far = [{"shape": [(0.0, 0.0), (10.0, 0.0)], "geo_shape": [(48.76 + 0.01 * step, 11.42), (48.76 + 0.01 * step, 11.4201)]}
           for step in range(1, 40)]
    candidates = [*far, near]
    measured = []
    real = reference_hierarchy._edge_distance
    monkeypatch.setattr(reference_hierarchy, "_edge_distance",
                        lambda a, b: measured.append(b) or real(a, b))
    edge = {"shape": [(0.0, 5.0), (10.0, 5.0)], "geo_shape": [(48.76001, 11.42), (48.76001, 11.4201)]}

    found = _nearest_edge(edge, candidates, _EdgeBoxes(candidates))

    assert found["edge"] is near
    assert len(measured) == 1
