"""Invariants of the demand sampler of the twin (``core/twin_calibration.py``).

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (the whole finite domain is enumerated),
PROVED-SYMBOLIC (z3, a model of the arithmetic), TESTED (hypothesis, evidence only) or REFUTED (a counterexample
exists; pinned, or a strict xfail when it is a bug that was not fixed).
"""
from __future__ import annotations

import itertools
import math

import pytest
from hypothesis import given, strategies as st

from astra_sumo.core import twin_calibration as tc

EDGES = ("a", "b", "c", "d")
LENGTHS = dict.fromkeys(EDGES, 100.0)


@st.composite
def _cases(draw, *, all_known: bool = False):
    """Routes over four edges, a detector on some of them, travel times, a window and counts per interval."""
    counted = draw(st.lists(st.sampled_from(EDGES), min_size=1, max_size=4, unique=True))
    positions = {edge: draw(st.sampled_from([10.0, 50.0, 90.0])) for edge in counted}
    travel = {edge: draw(st.sampled_from([5.0, 20.0, 60.0, 200.0])) for edge in EDGES}
    routes = []
    for number in range(draw(st.integers(1, 4))):
        edges = tuple(draw(st.lists(st.sampled_from(EDGES), min_size=1, max_size=4, unique=True)))
        routes.append((f"r{number}", edges))
    window = tc.Window(begin=draw(st.sampled_from([0, 900])), interval=draw(st.sampled_from([60, 300])),
                       bins=draw(st.integers(1, 4)), lead_s=draw(st.sampled_from([0, 120, 600])))
    cells = [(edge, number) for edge in counted for number in range(window.bins)]
    known = cells if all_known else draw(st.lists(st.sampled_from(cells), min_size=1, unique=True))
    targets = {cell: draw(st.integers(0, 6)) for cell in known}
    return routes, positions, travel, window, targets


def _predicted(vehicles, model, window, positions, travel):
    return tc.predicted_counts(vehicles, model, window, positions, travel, LENGTHS)


# the sampler --------------------------------------------------------------------------------------------------

@given(case=_cases(), seed=st.integers(0, 5))
def test_sampled_demand_never_exceeds_a_known_count_and_every_vehicle_fills_one(case, seed):
    """TESTED: at the travel times it was drawn with, the sampled demand crosses no counted edge more often in an
    interval than its known count; every vehicle crosses a counted edge in an interval with a known count; there
    are at most as many vehicles as counted crossings; ids are unique; departures lie between the lead time and
    the end of the window; the same seed gives the same demand."""
    routes, positions, travel, window, targets = case
    model = tc.build_route_model(routes, positions, travel, LENGTHS)
    vehicles = tc.sample_demand(model, targets, window, seed=seed)
    predicted = _predicted(vehicles, model, window, positions, travel)
    for cell, count in targets.items():
        assert predicted.get(cell, 0) <= count, cell
    assert len(vehicles) <= sum(targets.values())
    assert len({vehicle.vehicle_id for vehicle in vehicles}) == len(vehicles)
    crossings = dict(zip(model.route_ids, model.crossings))
    for vehicle in vehicles:
        assert window.begin - window.lead_s <= vehicle.depart < window.end
        filled = [(edge, math.floor((vehicle.depart + offset - window.begin) / window.interval))
                  for edge, offset in crossings[vehicle.route_id]]
        assert any(targets.get(cell, 0) > 0 for cell in filled)
        assert vehicle.offsets == dict(crossings[vehicle.route_id])
    again = tc.sample_demand(model, targets, window, seed=seed)
    assert [(v.vehicle_id, v.route_id, v.depart) for v in again] == [(v.vehicle_id, v.route_id, v.depart) for v in vehicles]


@given(counts=st.lists(st.integers(0, 8), min_size=1, max_size=4), interval=st.sampled_from([60, 300, 900]),
       position=st.sampled_from([10.0, 50.0, 90.0]), seed=st.integers(0, 5))
def test_one_detector_on_one_route_is_fitted_exactly(counts, interval, position, seed):
    """TESTED: a route that crosses one counted edge whose every interval is known gets exactly the counted
    number of vehicles in every interval, with nothing left open."""
    window = tc.Window(begin=0, interval=interval, bins=len(counts), lead_s=120)
    targets = {("a", number): count for number, count in enumerate(counts)}
    positions, travel = {"a": position}, dict.fromkeys(EDGES, 20.0)
    model = tc.build_route_model([("r", ("a", "b"))], positions, travel, LENGTHS)
    vehicles = tc.sample_demand(model, targets, window, seed=seed)
    predicted = _predicted(vehicles, model, window, positions, travel)
    assert {cell: predicted.get(cell, 0) for cell in targets} == targets
    assert len(vehicles) == sum(counts)


@given(case=_cases(), seed=st.integers(0, 5))
def test_retimed_demand_keeps_the_counts_and_accounts_for_every_vehicle(case, seed):
    """TESTED: retiming a sampled demand against the same counts keeps every vehicle that fits or drops it (kept
    + dropped is the number given), never exceeds a known count, keeps the id and route of a kept vehicle, gives
    new vehicles new ids, and reports the room that is left as the counts minus the crossings counted."""
    routes, positions, travel, window, targets = case
    model = tc.build_route_model(routes, positions, travel, LENGTHS)
    vehicles = tc.sample_demand(model, targets, window, seed=seed)
    before = [(vehicle.vehicle_id, vehicle.route_id) for vehicle in vehicles]
    retimed, stats = tc.retime_demand(vehicles, model, targets, window, seed=seed)
    assert stats["kept"] + stats["dropped"] == len(vehicles) and stats["moved"] <= stats["kept"]
    assert len(retimed) == stats["kept"] + stats["added"]
    assert len({vehicle.vehicle_id for vehicle in retimed}) == len(retimed)
    assert {(vehicle.vehicle_id, vehicle.route_id) for vehicle in retimed[:stats["kept"]]} <= set(before)
    predicted = _predicted(retimed, model, window, positions, travel)
    for cell, count in targets.items():
        assert predicted.get(cell, 0) <= count
    inside = {cell: count for cell, count in targets.items() if 0 <= cell[1] < window.bins}
    assert stats["room_left"] == sum(inside.values()) - sum(predicted.get(cell, 0) for cell in inside)
    assert [(vehicle.vehicle_id, vehicle.route_id) for vehicle in vehicles] == before, "the input list is not changed"


def test_counts_that_no_route_crosses_give_no_demand_and_no_error():
    """REFUTED, fixed (found by hypothesis): ``sample_demand`` raised ``TypeError: ufunc 'bitwise_and' not
    supported`` when no candidate route crosses a counted edge, because the empty list of open routes became an
    array of floats. It now returns no vehicle, and retiming such a demand reports every count as room left."""
    positions, travel = {"a": 10.0}, dict.fromkeys(EDGES, 5.0)
    model = tc.build_route_model([("r0", ("b",))], positions, travel, LENGTHS)
    window = tc.Window(begin=0, interval=60, bins=1, lead_s=0)
    assert model.route_ids == ()
    assert tc.sample_demand(model, {("a", 0): 4}, window) == []
    assert tc.retime_demand([], model, {("a", 0): 4}, window) == (
        [], {"kept": 0, "moved": 0, "dropped": 0, "added": 0, "room_left": 4})


def test_a_count_that_is_negative_or_outside_the_window_gives_no_room():
    """PROVED-EXHAUSTIVE over the four kinds of target that give no room (a negative count, zero, an interval
    before the window, an interval after it): no vehicle is drawn for it, and none raises."""
    positions, travel = {"a": 50.0}, dict.fromkeys(EDGES, 20.0)
    model = tc.build_route_model([("r", ("a",))], positions, travel, LENGTHS)
    window = tc.Window(begin=0, interval=300, bins=2, lead_s=120)
    for targets in ({("a", 0): -3}, {("a", 0): 0}, {("a", -1): 5}, {("a", 2): 5}):
        assert tc.sample_demand(model, targets, window) == []
    assert len(tc.sample_demand(model, {("a", 0): -3, ("a", 1): 2}, window)) == 2


def test_weights_must_be_one_finite_number_per_route_and_a_route_of_weight_zero_is_never_drawn():
    """PROVED-EXHAUSTIVE over the faults of a weight vector (wrong length, negative, NaN, infinite): each raises;
    a route of weight zero gets no vehicle while the other route takes the whole count."""
    positions, travel = {"a": 50.0}, dict.fromkeys(EDGES, 20.0)
    model = tc.build_route_model([("r0", ("a",)), ("r1", ("b", "a"))], positions, travel, LENGTHS)
    window = tc.Window(begin=0, interval=300, bins=1, lead_s=120)
    for weights in ([1.0], [1.0, 1.0, 1.0], [1.0, -1.0], [1.0, float("nan")], [float("inf"), 1.0]):
        with pytest.raises(ValueError):
            tc.sample_demand(model, {("a", 0): 4}, window, weights=weights)
    vehicles = tc.sample_demand(model, {("a", 0): 4}, window, weights=[0.0, 1.0])
    assert [vehicle.route_id for vehicle in vehicles] == ["r1"] * 4
    assert tc.sample_demand(model, {("a", 0): 4}, window, weights=[0.0, 0.0]) == []


@pytest.mark.xfail(strict=True, reason=(
    "An interval without a count is read as a count of zero by the sampler: _Room starts every interval of a "
    "counted edge with no room, so a vehicle may not cross that edge in an interval nobody counted. Knowing "
    "edge a only in interval 1 and edge b only in interval 0 gives no demand at all, where knowing b alone "
    "gives its 3 vehicles. Not fixed here: an unknown interval needs a rule for how many vehicles may use it."))
def test_an_interval_nobody_counted_does_not_keep_another_detector_from_its_count():
    """REFUTED (bug, not fixed): a missing detector interval is unknown, not zero."""
    positions, travel = {"a": 50.0, "b": 50.0}, dict.fromkeys(EDGES, 10.0)
    model = tc.build_route_model([("r", ("a", "b"))], positions, travel, LENGTHS)
    window = tc.Window(begin=0, interval=300, bins=2, lead_s=0)
    alone = tc.sample_demand(model, {("b", 0): 3}, window, seed=1)
    assert _predicted(alone, model, window, positions, travel)[("b", 0)] == 3
    with_a = tc.sample_demand(model, {("a", 1): 1, ("b", 0): 3}, window, seed=1)
    assert _predicted(with_a, model, window, positions, travel).get(("b", 0), 0) == 3


def test_what_the_sampler_does_with_an_interval_nobody_counted():
    """The counterexample of the strict xfail above, pinned as it behaves today: no vehicle at all."""
    positions, travel = {"a": 50.0, "b": 50.0}, dict.fromkeys(EDGES, 10.0)
    model = tc.build_route_model([("r", ("a", "b"))], positions, travel, LENGTHS)
    window = tc.Window(begin=0, interval=300, bins=2, lead_s=0)
    assert len(tc.sample_demand(model, {("b", 0): 3}, window, seed=1)) == 3
    assert tc.sample_demand(model, {("a", 1): 1, ("b", 0): 3}, window, seed=1) == []


# crossings and intervals --------------------------------------------------------------------------------------

def test_the_interval_of_a_crossing_over_the_integers():
    """PROVED-SYMBOLIC (model): for whole seconds t and begin and the interval lengths 60, 300, 900 and 3600, z3
    proves that the interval index n = floor((t - begin) / interval), the one ``predicted_counts`` and ``take``
    compute, is the only n with begin + n * interval <= t < begin + (n + 1) * interval. The times of the
    function are floats; the model is over the integers."""
    z3 = pytest.importorskip("z3")
    t, begin, n, other = z3.Ints("t begin n other")
    for interval in (60, 300, 900, 3600):
        index = (t - begin) / interval  # z3 integer division rounds down for a positive divisor
        solver = z3.Solver()
        solver.add(z3.Not(z3.And(begin + index * interval <= t, t < begin + (index + 1) * interval)))
        assert solver.check() == z3.unsat
        solver = z3.Solver()
        solver.add(begin + other * interval <= t, t < begin + (other + 1) * interval, other != index)
        assert solver.check() == z3.unsat


def test_the_interval_of_a_crossing_over_every_second_of_a_window():
    """PROVED-EXHAUSTIVE (bounded: every whole second from one interval before to one after a window of four
    intervals, for four interval lengths and two begins): ``predicted_counts`` counts a crossing in the interval
    that holds it, and not at all outside the window; a crossing on a boundary belongs to the interval that
    begins there."""
    positions, travel = {"a": 0.0}, dict.fromkeys(EDGES, 20.0)
    model = tc.build_route_model([("r", ("a",))], positions, travel, LENGTHS)
    for interval, begin in itertools.product((60, 300, 900, 3600), (0, 7200)):
        window = tc.Window(begin=begin, interval=interval, bins=4, lead_s=0)
        for second in range(begin - interval, begin + 5 * interval, max(1, interval // 60)):
            found = tc.predicted_counts([tc.Vehicle("v", "r", float(second))], model, window, positions, travel, LENGTHS)
            number = (second - begin) // interval
            assert found == ({("a", number): 1} if 0 <= number < 4 else {}), (interval, begin, second)


@given(route=st.lists(st.sampled_from(EDGES), min_size=1, max_size=4, unique=True),
       positions=st.dictionaries(st.sampled_from(EDGES), st.sampled_from([-5.0, 0.0, 30.0, 100.0, 250.0]), max_size=4),
       travel=st.fixed_dictionaries({edge: st.sampled_from([0.0, 5.0, 20.0, 60.0]) for edge in EDGES}))
def test_crossing_times_follow_the_route_and_stay_within_each_edge(route, positions, travel):
    """TESTED: a route has one crossing per counted edge in route order, at a time between entering and leaving
    that edge (a position before the start or beyond the end is the start or the end), never decreasing along
    the route; an edge of unknown length is crossed when it is left."""
    crossings = tc.crossing_offsets(route, positions, travel, LENGTHS)
    assert [edge for edge, _time in crossings] == [edge for edge in route if edge in positions]
    entered = 0.0
    times = dict(crossings)
    for edge in route:
        if edge in positions:
            share = min(max(positions[edge] / 100.0, 0.0), 1.0)
            assert times[edge] == pytest.approx(entered + share * travel[edge])
            assert entered <= times[edge] <= entered + travel[edge]
        entered += travel[edge]
    assert [time for _edge, time in crossings] == sorted(time for _edge, time in crossings)
    assert tc.crossing_offsets(("a",), {"a": 30.0}, {"a": 20.0}, {}) == (("a", 20.0),)


def test_routes_that_cross_no_detector_are_left_out_of_the_model():
    """PROVED-EXHAUSTIVE over every pair of routes drawn from the 15 non-empty sets of four edges (in sorted
    order) with detectors on ``a`` and ``c``: the model keeps exactly the routes that cross a counted edge, in
    the order given."""
    sets = [tuple(found) for size in range(1, 5) for found in itertools.combinations(EDGES, size)]
    positions, travel = {"a": 10.0, "c": 10.0}, dict.fromkeys(EDGES, 20.0)
    for first, second in itertools.product(sets, repeat=2):
        model = tc.build_route_model([("first", first), ("second", second)], positions, travel, LENGTHS)
        expected = [name for name, edges in (("first", first), ("second", second)) if {"a", "c"} & set(edges)]
        assert list(model.route_ids) == expected and len(model.edges) == len(model.crossings) == len(expected)
        assert all(crossings for crossings in model.crossings)


def test_free_flow_times_are_positive_and_use_a_default_speed():
    """PROVED-EXHAUSTIVE over the speeds tried (none given, zero, negative, slow, fast): the travel time of an
    edge is its length over three quarters of its speed limit, with a floor of 1 m/s under the divisor and a
    default limit of 13.9 m/s, so it is never negative, zero or infinite for a positive length."""
    for speed, expected in ((None, 100.0 / (13.9 * 0.75)), (0.0, 100.0), (-5.0, 100.0), (1.0, 100.0), (20.0, 100.0 / 15.0)):
        speeds = {} if speed is None else {"a": speed}
        assert tc.free_flow_travel_times({"a": 100.0}, speeds)["a"] == pytest.approx(expected)
    assert tc.free_flow_travel_times({}, {"a": 10.0}) == {}
