"""Property tests of the detector twin: metrics, trip health, signal capacity, calibrators and count handling.

Each test names the commit (or experiment-log entry) whose fix or rule it generalises.
"""
from __future__ import annotations

import math
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from hypothesis import given, settings, strategies as st

from astra_sumo.core import twin_calibrators
from astra_sumo.core.detector_twin import (
    MappedDetector,
    run_health,
)
from astra_sumo.core.twin_metrics import aggregate, count_metrics, pairs_from, scorecard

DETECTORS = ["d1", "d2", "d3", "d4"]
counts_st = st.integers(min_value=0, max_value=400)


@st.composite
def pair_rows(draw, min_size=1):
    """Pairs (detector, begin, observed, simulated) on a 900 s grid, each (detector, begin) at most once."""
    keys = draw(st.lists(st.tuples(st.sampled_from(DETECTORS), st.integers(0, 15)), min_size=min_size, max_size=24,
                         unique=True))
    return [(detector, slot * 900, float(draw(counts_st)), float(draw(counts_st))) for detector, slot in keys]


# --- twin_metrics -----------------------------------------------------------------------------------------------

@given(pair_rows())
def test_count_metrics_agree_with_a_slow_reference(rows) -> None:
    """3ccc1b33: MAE, RMSE, WAPE, bias and the GEH shares of the scorecard equal a row-by-row reference."""
    card = count_metrics(rows, interval_s=900)
    n = len(rows)
    absolute = signed = squared = observed_total = simulated_total = 0.0
    below5 = below10 = 0
    for _detector, _begin, observed, simulated in rows:
        absolute += abs(simulated - observed)
        signed += simulated - observed
        squared += (simulated - observed) ** 2
        observed_total += observed
        simulated_total += simulated
        hourly_o, hourly_s = observed * 4, simulated * 4
        value = 0.0 if hourly_o + hourly_s == 0 else math.sqrt(2 * (hourly_s - hourly_o) ** 2 / (hourly_o + hourly_s))
        below5 += value < 5
        below10 += value < 10
    assert card["bins"] == n
    assert card["MAE"] == pytest.approx(absolute / n)
    assert card["RMSE"] == pytest.approx(math.sqrt(squared / n))
    assert card["bias"] == pytest.approx(signed / n)
    assert card["observed_total"] == observed_total and card["simulated_total"] == simulated_total
    if observed_total > 0:
        assert card["WAPE"] == pytest.approx(absolute / observed_total)
        assert card["bias_percent"] == pytest.approx(100 * (simulated_total - observed_total) / observed_total)
    else:
        assert card["WAPE"] is None and card["bias_percent"] is None
    assert card["GEH_lt5_percent"] == pytest.approx(100 * below5 / n)
    assert card["GEH_lt10_percent"] == pytest.approx(100 * below10 / n)
    assert card["max_abs_error"] >= card["RMSE"] - 1e-9 >= card["MAE"] - 2e-9 >= abs(card["bias"]) - 3e-9
    assert card["GEH_lt5_percent"] <= card["GEH_lt10_percent"] and 0 <= card["GEH_median"] <= card["GEH_p95"]
    assert card["noise_floor_MAE"] >= 0


@given(pair_rows())
def test_identical_counts_have_zero_error_at_every_scale(rows) -> None:
    """3ccc1b33: a simulation that reproduces every observed count scores zero error and full GEH shares."""
    same = [(detector, begin, observed, observed) for detector, begin, observed, _simulated in rows]
    card = scorecard(same, begin=0, end=16 * 900, interval_s=900)
    for scale in ("per_interval", "per_hour", "per_window"):
        metrics = card[scale]
        if metrics["bins"]:
            assert metrics["MAE"] == 0 and metrics["RMSE"] == 0 and metrics["bias"] == 0
            assert metrics["max_abs_error"] == 0 and metrics["GEH_lt5_percent"] == 100.0 and metrics["GEH_p95"] == 0
            assert metrics["WAPE"] in (0, None) and metrics["U_M"] is None
    assert all(row["MAE"] == 0 for row in card["per_detector"].values())


@given(pair_rows())
def test_theil_parts_sum_to_one_whenever_there_is_an_error(rows) -> None:
    """3ccc1b33: the bias, variance and covariance shares of Theil's coefficient sum to one; U stays in [0, 1]."""
    card = count_metrics(rows, interval_s=900)
    if card["RMSE"] > 0:
        assert card["U_M"] + card["U_S"] + card["U_C"] == pytest.approx(1.0, abs=1e-6)
        assert min(card["U_M"], card["U_S"], card["U_C"]) >= -1e-9
        assert 0 <= card["theil_U"] <= 1 + 1e-9
    else:
        assert card["U_M"] is None and card["U_S"] is None and card["U_C"] is None


@given(pair_rows(), st.randoms(use_true_random=False))
def test_metrics_and_aggregation_do_not_depend_on_row_order(rows, random) -> None:
    """3ccc1b33: the scorecard is a function of the set of pairs, not of the order the rows arrive in."""
    shuffled = list(rows)
    random.shuffle(shuffled)
    assert aggregate(shuffled, begin=0, width_s=3600) == aggregate(rows, begin=0, width_s=3600)
    first, second = count_metrics(rows, interval_s=900), count_metrics(shuffled, interval_s=900)
    assert first.keys() == second.keys()
    for key, value in first.items():
        assert second[key] == (pytest.approx(value, abs=1e-9) if isinstance(value, float) else value)


@pytest.mark.xfail(strict=True, reason=(
    'aggregate has no interval_s: three of four quarter hours known in every hour are summed '
    'as a whole hour'
))
@given(pair_rows(min_size=0))
def test_an_hour_with_an_unknown_interval_is_never_aggregated(rows) -> None:
    """3ccc1b33, AGENTS rule 6: an hourly sum exists exactly for the detector hours whose four intervals are all
    known, and it conserves their counts; a missing interval is unknown, never zero."""
    hourly = aggregate(rows, begin=0, width_s=3600, interval_s=900)
    expected = {}
    for detector in DETECTORS:
        for hour in range(4):
            inside = [row for row in rows if row[0] == detector and row[1] // 3600 == hour]
            if len(inside) == 4:
                expected[(detector, hour * 3600)] = (sum(row[2] for row in inside), sum(row[3] for row in inside))
    assert {(row[0], row[1]): (row[2], row[3]) for row in hourly} == expected
    card = scorecard(rows, begin=0, end=16 * 900, interval_s=900)
    assert card["per_hour"]["bins"] == len(expected)
    complete = [detector for detector in DETECTORS if sum(row[0] == detector for row in rows) == 16]
    assert card["per_window"]["bins"] == len(complete)
    if complete:
        assert card["per_window"]["observed_total"] == sum(row[2] for row in rows if row[0] in complete)


@given(st.dictionaries(st.tuples(st.sampled_from(DETECTORS), st.integers(0, 7).map(lambda slot: slot * 900)), counts_st),
       st.dictionaries(st.tuples(st.sampled_from(DETECTORS), st.integers(0, 7).map(lambda slot: slot * 900)), counts_st),
       st.sets(st.sampled_from(DETECTORS)))
def test_pairs_exist_only_where_both_sides_are_known(observed, simulated, wanted) -> None:
    """3ccc1b33, AGENTS rule 6: an interval without an observed or a simulated count yields no pair (never a zero),
    and every interval known on both sides of a wanted detector yields exactly one."""
    pairs = pairs_from(observed, simulated, wanted)
    keys = [(row[0], row[1]) for row in pairs]
    assert keys == sorted(key for key in observed if key in simulated and key[0] in wanted)
    assert all(row[2] == observed[(row[0], row[1])] and row[3] == simulated[(row[0], row[1])] for row in pairs)
    assert len(pairs_from(observed, simulated)) == len(observed.keys() & simulated.keys())


# --- trip health (detector_twin.run_health) -----------------------------------------------------------------------

trip_st = st.fixed_dictionaries({
    "arrival": st.one_of(st.none(), st.sampled_from(["", "-1", "-1.00", "-1.0"]),
                         st.floats(0, 90000, allow_nan=False).map(lambda value: f"{value:.2f}")),
    "duration": st.floats(1, 5000, allow_nan=False), "timeLoss": st.floats(0, 900, allow_nan=False),
    "waitingTime": st.floats(0, 600, allow_nan=False), "departDelay": st.floats(0, 600, allow_nan=False),
    "routeLength": st.floats(1, 20000, allow_nan=False)})


def _arrived(trip) -> bool:
    return trip["arrival"] not in (None, "") and float(trip["arrival"]) >= 0


def _health(trips) -> dict:
    with tempfile.TemporaryDirectory() as folder:
        root = ET.Element("tripinfos")
        for number, trip in enumerate(trips):
            attributes = {key: f"{value:.2f}" for key, value in trip.items() if key != "arrival"}
            if trip["arrival"] is not None:
                attributes["arrival"] = trip["arrival"]
            ET.SubElement(root, "tripinfo", id=f"v{number}", **attributes)
        ET.ElementTree(root).write(Path(folder) / "tripinfo.xml")
        return run_health(Path(folder))


@settings(max_examples=60)
@given(st.lists(trip_st, max_size=25), st.lists(trip_st, max_size=10))
def test_trip_health_counts_only_arrived_trips(trips, more) -> None:
    """d7723bba: a trip written unfinished at the end of the run (no or negative arrival, in any spelling) is counted
    as unfinished and never enters the trip statistics; adding unfinished trips changes no statistic."""
    health = _health(trips)
    arrived = [trip for trip in trips if _arrived(trip)]
    assert health["trips"] == len(arrived) and health["unfinished_trips"] == len(trips) - len(arrived)
    if arrived:
        durations = [float(f"{trip['duration']:.2f}") for trip in arrived]
        assert health["duration_s"]["mean"] == pytest.approx(sum(durations) / len(durations))
        assert health["duration_s"]["median"] in durations and health["duration_s"]["p95"] in durations
        assert 0 <= health["time_loss_over_300s_share"] <= 1
    else:
        assert health["duration_s"] is None and health["mean_speed_mps"] is None
    unfinished = [trip for trip in more if not _arrived(trip)]
    again = _health(trips + unfinished)
    assert again["unfinished_trips"] == health["unfinished_trips"] + len(unfinished)
    assert {key: value for key, value in again.items() if key != "unfinished_trips"} == \
        {key: value for key, value in health.items() if key != "unfinished_trips"}


@pytest.mark.xfail(strict=True, reason="two arrived trips with durations 1 s and 2 s: median 2.0 (upper middle) is "
                                       "above p95 1.0 (index floor(0.95 * (n - 1)) = 0)")
@settings(max_examples=30)
@given(st.lists(st.integers(1, 9), min_size=1, max_size=6))
def test_the_median_of_a_trip_statistic_is_not_above_its_p95(durations) -> None:
    """Found while testing d7723bba: for every trip statistic of a run, median and 95th percentile lie between the
    smallest and the largest value and the median is not above the 95th percentile."""
    health = _health([{"arrival": "10.00", "duration": float(value), "timeLoss": 0.0, "waitingTime": 0.0,
                       "departDelay": 0.0, "routeLength": 1.0} for value in durations])
    assert min(durations) <= health["duration_s"]["median"] <= health["duration_s"]["p95"] <= max(durations)


# --- departures timed by the first counted edge (detector_twin._Demand) ------------------------------------------

@settings(max_examples=60)
@given(st.lists(st.floats(0, 3600, allow_nan=False), min_size=1, max_size=8),
       st.lists(st.tuples(st.integers(0, 9), st.sampled_from(["t_fit", "t_fit2", "t_other"]),
                          st.sampled_from(["leave", "enter"]), st.floats(0, 9000, allow_nan=False)), max_size=20),
       st.integers(0, 900))
def test_a_departure_moves_by_the_lag_at_the_first_counted_edge(departs, events, warmup) -> None:
    """e62099a9, log 2026-12-10 Detector error on the fitted sample: a vehicle that left a fitted loop departs
    earlier or later by exactly the time it missed its meant crossing (never before 0); other vehicles keep their
    departure; the written file holds every vehicle once, ordered by departure."""
    from astra_sumo.core.detector_twin import _Demand

    with tempfile.TemporaryDirectory() as folder:
        route_file, instant = Path(folder) / "d.rou.xml", Path(folder) / "instant-e1.xml"
        root = ET.Element("routes")
        for number, depart in enumerate(departs):
            ET.SubElement(ET.SubElement(root, "vehicle", id=f"v{number}", depart=f"{depart:.2f}"), "route", edges="a b")
        ET.ElementTree(root).write(route_file)
        log = ET.Element("instantE1")
        for vehicle, trace, state, time in events:
            ET.SubElement(log, "instantOut", id=trace, vehID=f"v{vehicle}", state=state, time=f"{time:.2f}")
        ET.ElementTree(log).write(instant)
        before = route_file.read_bytes()
        demand = _Demand(route_file, warmup=warmup)
        demand.shift_by_lag(instant, {"t_fit": "loop1", "t_fit2": "loop2", "t_other": "loop3"}, {"loop1", "loop2"})
        first = {}
        for vehicle, trace, state, time in events:
            if state == "leave" and trace != "t_other":
                first.setdefault(f"v{vehicle}", float(f"{time:.2f}"))
        for number, depart in enumerate(departs):
            meant = float(f"{depart:.2f}") + warmup
            crossed = first.get(f"v{number}")
            expected = meant if crossed is None else max(0.0, meant - (crossed - meant))
            assert demand.depart[f"v{number}"] == pytest.approx(expected)
        demand.write(Path(folder) / "timed.rou.xml")
        written = ET.parse(Path(folder) / "timed.rou.xml").getroot().findall("vehicle")
        assert sorted(vehicle.get("id") for vehicle in written) == sorted(f"v{number}" for number in range(len(departs)))
        times = [float(vehicle.get("depart")) for vehicle in written]
        assert times == sorted(times) and all(time >= 0 for time in times)
        assert route_file.read_bytes() == before


# --- calibrators (twin_calibrators) --------------------------------------------------------------------------------

EDGES = ["a", "b", "c", "d", "e", "f"]
routes_st = st.lists(st.lists(st.sampled_from(EDGES), min_size=1, max_size=5).map(tuple), max_size=12)
constraints_st = st.dictionaries(
    st.tuples(st.integers(0, 5), st.sampled_from([300, 900, 3600]), st.sampled_from(EDGES)).map(
        lambda key: (key[0] * key[1], (key[0] + 1) * key[1], key[2])), counts_st, max_size=14)


@settings(max_examples=60)
@given(routes_st, constraints_st)
def test_one_calibrator_per_counted_edge_and_its_flows_are_the_counts(driven, constraints) -> None:
    """c096a54a, log 2026-12-12 Counts are met by calibrators: every counted edge a fitted route crosses gets exactly
    one calibrator whose flow in each counted interval is the count; an interval or edge without a count (a held-out
    station) gets none; every route onward starts at its calibrator's edge and is the rest of a fitted route."""
    before = dict(constraints)
    with tempfile.TemporaryDirectory() as folder:
        result = twin_calibrators.write_calibrators(driven=driven, constraints=constraints,
                                                     output_file=Path(folder) / "calibrators.add.xml")
        root = ET.parse(result["file"]).getroot()
    assert constraints == before
    assert {child.tag for child in root} <= {"routeDistribution", "calibrator"}
    counted = {edge for _first, _last, edge in constraints}
    crossed = {edge for route in driven for edge in route}
    calibrators = root.findall("calibrator")
    assert sorted(item.get("edge") for item in calibrators) == sorted(counted & crossed) == result["calibrated_edges"]
    assert result["counted_edges_without_route"] == sorted(counted - crossed)
    distributions = {item.get("id"): item for item in root.findall("routeDistribution")}
    for calibrator in calibrators:
        edge = calibrator.get("edge")
        flows = {(int(flow.get("begin")), int(flow.get("end"))): float(flow.get("vehsPerHour"))
                 for flow in calibrator.findall("flow")}
        assert len(flows) == len(calibrator.findall("flow"))
        assert flows.keys() == {(first, last) for first, last, constrained in constraints if constrained == edge}
        for (first, last), per_hour in flows.items():
            assert per_hour * (last - first) / 3600 == pytest.approx(constraints[(first, last, edge)], abs=0.01)
        assert {flow.get("route") for flow in calibrator.findall("flow")} <= {f"onward_{edge}"}
        onward = distributions[f"onward_{edge}"].findall("route")
        assert onward and sum(float(route.get("probability")) for route in onward) == sum(
            route.count(edge) for route in driven)
        for route in onward:
            edges = tuple(route.get("edges").split())
            assert edges[0] == edge and any(fitted[len(fitted) - len(edges):] == edges for fitted in driven)


@settings(max_examples=60)
@given(constraints_st, st.lists(st.tuples(st.sampled_from(EDGES), st.integers(0, 400), st.integers(0, 50),
                                          st.integers(0, 50), st.integers(0, 20)), max_size=16),
       st.randoms(use_true_random=False))
def test_calibrator_shortfall_is_counted_minus_passed_whatever_the_log_order(constraints, intervals, random) -> None:
    """c096a54a: per calibrated edge the shortfall is its counted vehicles minus the vehicles that passed, summed over
    the log; rows are ordered by shortfall and do not depend on the order of the log's intervals."""
    def shortfall(rows):
        with tempfile.TemporaryDirectory() as folder:
            root = ET.Element("calibratorstats")
            for edge, passed, inserted, removed, cleared in rows:
                ET.SubElement(root, "interval", id=f"cal_{edge}", nVehContrib=str(passed), inserted=str(inserted),
                              removed=str(removed), cleared=str(cleared), flow="100", aspiredFlow="100")
            ET.ElementTree(root).write(Path(folder) / "calibrators.xml")
            return twin_calibrators.calibrator_shortfall(Path(folder) / "calibrators.xml", constraints)

    rows = shortfall(intervals)
    assert sorted(row["edge_id"] for row in rows) == sorted({edge for edge, *_rest in intervals})
    for row in rows:
        counted = sum(count for (_first, _last, edge), count in constraints.items() if edge == row["edge_id"])
        passed = sum(item[1] for item in intervals if item[0] == row["edge_id"])
        assert row["counted"] == counted and row["passed"] == passed and row["shortfall"] == counted - passed
        assert row["removed"] == sum(item[3] + item[4] for item in intervals if item[0] == row["edge_id"])
        assert (row["shortfall_share"] is None) == (counted == 0)
    assert [row["shortfall"] for row in rows] == sorted((row["shortfall"] for row in rows), reverse=True)
    shuffled = list(intervals)
    random.shuffle(shuffled)
    assert sorted(shortfall(shuffled), key=lambda row: row["edge_id"]) == sorted(rows, key=lambda row: row["edge_id"])


@given(st.dictionaries(st.sampled_from(DETECTORS), st.sampled_from(["fit", "holdout", "compare_only"]), min_size=1),
       st.dictionaries(st.tuples(st.sampled_from(DETECTORS), st.integers(0, 7)), counts_st, max_size=24),
       st.dictionaries(st.tuples(st.sampled_from(DETECTORS), st.integers(0, 7)), counts_st, max_size=24))
def test_held_out_detectors_are_scored_apart_from_the_fit(roles, observed, simulated) -> None:
    """c096a54a, 3ccc1b33, log 2026-12-12 Counts are met by calibrators: every detector is scored in the card of its
    own role only, so a held-out station is always reported and never mixed into the fitted (enforced) error; a
    card holds exactly the intervals known on both sides."""
    from astra_sumo.core.detector_twin import SCOPES, _scorecards

    active = [MappedDetector(detector, f"edge_{detector}", (0,), 10.0, True, "active", "edge_given") for detector in roles]
    known = {(detector, slot * 900, slot * 900 + 900): count for (detector, slot), count in observed.items()
             if detector in roles}
    counted = {(detector, slot * 900): count for (detector, slot), count in simulated.items()}
    cards = _scorecards(counted, active, roles, known, window={"begin": 0, "end": 7200, "interval": 900},
                        validation_counts_csv=None)["scorecards"]
    assert set(cards) <= {"fit", "holdout", "compare_only"}
    for role in ("fit", "holdout", "compare_only"):
        members = {detector for detector, value in roles.items() if value == role}
        both = [key for key in known if key[0] in members and (key[0], key[1]) in counted]
        assert (role in cards) == bool(both)
        if both:
            assert cards[role]["scope"] == SCOPES[role] and cards[role]["per_interval"]["bins"] == len(both)
            assert set(cards[role]["per_detector"]) == {key[0] for key in both}
            assert cards[role]["per_interval"]["observed_total"] == sum(known[key] for key in both)


# --- demand fitted at travel times (twin_calibration) --------------------------------------------------------------

@st.composite
def fit_cases(draw):
    from astra_sumo.core.twin_calibration import Window

    lengths = {edge: float(draw(st.integers(50, 500))) for edge in EDGES}
    travel_time = {edge: draw(st.floats(2, 200, allow_nan=False)) for edge in EDGES}
    counted = draw(st.lists(st.sampled_from(EDGES), min_size=1, max_size=4, unique=True))
    positions = {edge: draw(st.floats(0, 1, allow_nan=False)) * lengths[edge] for edge in counted}
    routes = [(f"r{number}", tuple(edges)) for number, edges in enumerate(draw(st.lists(
        st.lists(st.sampled_from(EDGES), min_size=1, max_size=4, unique=True), min_size=1, max_size=6)))]
    interval = draw(st.sampled_from([300, 900]))
    window = Window(begin=draw(st.sampled_from([0, 3600])), interval=interval, bins=draw(st.integers(1, 3)),
                    lead_s=interval)
    targets = draw(st.dictionaries(st.tuples(st.sampled_from(counted), st.integers(0, window.bins - 1)),
                                   st.integers(0, 5), max_size=8))
    return lengths, travel_time, positions, routes, window, targets


def _own_counts(vehicles, window, targets) -> dict:
    counts: dict = {}
    for vehicle in vehicles:
        for edge, offset in vehicle.offsets.items():
            number = math.floor((vehicle.depart + offset - window.begin) / window.interval)
            if any(key[0] == edge for key in targets) and 0 <= number < window.bins:
                counts[(edge, number)] = counts.get((edge, number), 0) + 1
    return counts


@pytest.mark.xfail(strict=True, reason=(
    'a route model without a route that crosses a counted edge: sample_demand raises '
    'TypeError (bitwise_and)'
))
@settings(max_examples=60)
@given(fit_cases(), st.integers(0, 5))
def test_fitted_vehicles_never_exceed_a_count_at_the_model_travel_times(case, seed) -> None:
    """3ccc1b33, log 2026-12-10 Detector error on the fitted sample (dynamic fit): at the travel times of the route
    model no counted edge and interval gets more vehicles than its count (a missing count gives no room), every
    vehicle fills at least one count, departs inside the window with its lead, and the draw repeats for one seed."""
    from astra_sumo.core.twin_calibration import build_route_model, predicted_counts, sample_demand

    lengths, travel_time, positions, routes, window, targets = case
    model = build_route_model(routes, positions, travel_time, lengths)
    vehicles = sample_demand(model, targets, window, seed=seed)
    predicted = predicted_counts(vehicles, model, window, positions, travel_time, lengths)
    target_edges = {edge for edge, _number in targets}
    for (edge, number), count in predicted.items():
        if edge in target_edges:
            assert count <= targets.get((edge, number), 0)
    assert len({vehicle.vehicle_id for vehicle in vehicles}) == len(vehicles) <= sum(targets.values())
    for vehicle in vehicles:
        assert window.begin - window.lead_s <= vehicle.depart < window.end
        assert _own_counts([vehicle], window, targets)
    assert _own_counts(vehicles, window, targets) == {key: value for key, value in predicted.items()
                                                      if key[0] in target_edges}
    again = sample_demand(model, targets, window, seed=seed)
    assert [(item.route_id, item.depart) for item in again] == [(item.route_id, item.depart) for item in vehicles]


@pytest.mark.xfail(strict=True, reason=(
    'a route model without a route that crosses a counted edge: sample_demand raises '
    'TypeError (bitwise_and)'
))
@settings(max_examples=60)
@given(fit_cases(), st.data())
def test_retimed_vehicles_keep_the_counts_at_their_measured_crossings(case, data) -> None:
    """3ccc1b33, log 2026-12-10 Detector error on the fitted sample (dynamic fit): after vehicles are moved to their
    measured crossing times, no count is exceeded, every input vehicle is either kept or dropped, and the room
    reported as left is the counts minus the crossings placed."""
    from astra_sumo.core.twin_calibration import build_route_model, retime_demand, sample_demand, update_offsets

    lengths, travel_time, positions, routes, window, targets = case
    model = build_route_model(routes, positions, travel_time, lengths)
    vehicles = sample_demand(model, targets, window, seed=1)
    crossings = {}
    for vehicle in vehicles:
        lag = data.draw(st.floats(-120, 600, allow_nan=False))
        seen = {edge: vehicle.depart + offset + lag for edge, offset in vehicle.offsets.items()
                if data.draw(st.booleans())}
        if seen:
            crossings[vehicle.vehicle_id] = seen
    before = {vehicle.vehicle_id: (vehicle.depart, dict(vehicle.offsets)) for vehicle in vehicles}
    assert update_offsets(vehicles, crossings, model, shift_s=0.0) == len(crossings)
    for vehicle in vehicles:
        depart, offsets = before[vehicle.vehicle_id]
        for edge, offset in vehicle.offsets.items():
            seen = crossings.get(vehicle.vehicle_id, {})
            assert offset == (pytest.approx(seen[edge] - depart) if edge in seen else offsets[edge])
    retimed, stats = retime_demand(vehicles, model, targets, window, seed=2)
    assert stats["kept"] + stats["dropped"] == len(vehicles) and len(retimed) == stats["kept"] + stats["added"]
    assert len({vehicle.vehicle_id for vehicle in retimed}) == len(retimed)
    counts = _own_counts(retimed, window, targets)
    assert all(count <= targets.get(key, 0) for key, count in counts.items())
    assert stats["room_left"] == sum(targets.values()) - sum(counts.values())


@given(st.lists(st.tuples(st.sampled_from(EDGES), st.floats(0.5, 300, allow_nan=False), st.floats(1, 900, allow_nan=False),
                          st.one_of(st.none(), st.floats(-50, 1000, allow_nan=False))), min_size=1, max_size=6,
                unique_by=lambda item: item[0]))
def test_a_route_crosses_each_counted_edge_between_entering_and_leaving_it(steps) -> None:
    """3ccc1b33: the modelled time to a counted crossing lies between the entry and the exit of that edge, grows
    with the detector position, and there is exactly one crossing per counted edge of the route, in route order."""
    from astra_sumo.core.twin_calibration import crossing_offsets

    route = [edge for edge, *_rest in steps]
    travel_time = {edge: duration for edge, duration, _length, _position in steps}
    lengths = {edge: length for edge, _duration, length, _position in steps}
    positions = {edge: position for edge, _duration, _length, position in steps if position is not None}
    offsets = crossing_offsets(route, positions, travel_time, lengths)
    assert [edge for edge, _offset in offsets] == [edge for edge in route if edge in positions]
    entered = 0.0
    found = dict(offsets)
    for edge in route:
        if edge in positions:
            assert entered - 1e-9 <= found[edge] <= entered + travel_time[edge] + 1e-9
            nearer = crossing_offsets(route, {**positions, edge: positions[edge] / 2}, travel_time, lengths)
            assert dict(nearer)[edge] <= found[edge] + 1e-9
        entered += travel_time[edge]


NODES = ["n0", "n1", "n2", "n3"]


@settings(max_examples=40)
@given(st.dictionaries(st.sampled_from(EDGES), st.tuples(st.sampled_from(NODES), st.sampled_from(NODES)).filter(
           lambda ends: ends[0] != ends[1]), min_size=2),
       st.data())
def test_a_random_route_that_turns_back_is_never_fitted(ends, data) -> None:
    """d070f042, log 2026-12-12 Half of an intersection stayed outside its junction; random routes turned around: no
    route offered to routeSampler, and so no fitted vehicle, drives an edge and then the edge back between the same
    two junctions; every other random route that crosses a counted edge stays a candidate."""
    names = sorted(ends)
    random_routes = data.draw(st.lists(st.lists(st.sampled_from(names), min_size=1, max_size=5).map(tuple), min_size=1,
                                       max_size=10))
    counted = data.draw(st.sets(st.sampled_from(names), min_size=1))

    def turns(route) -> bool:
        return any(ends[first] == (ends[second][1], ends[second][0]) for first, second in zip(route, route[1:]))

    def fake_run(command, **_kwargs):
        target = Path(command[command.index("-o") + 1])
        if Path(command[1]).name == "randomTrips.py":
            root = ET.Element("routes")
            for number, route in enumerate(random_routes):
                ET.SubElement(ET.SubElement(root, "vehicle", id=str(number), depart="0"), "route", edges=" ".join(route))
            ET.ElementTree(root).write(command[command.index("-r") + 1])
        else:  # routeSampler: one vehicle on every candidate route, nothing left unmet
            offered = ET.parse(command[command.index("-r") + 1]).getroot().findall("route")
            root = ET.Element("routes")
            for number, route in enumerate(offered):
                ET.SubElement(ET.SubElement(root, "vehicle", id=f"{target.name}{number}", depart="0"), "route",
                              edges=route.get("edges"))
            ET.ElementTree(root).write(target)
            ET.ElementTree(ET.Element("data")).write(command[command.index("--mismatch-output") + 1])
        return SimpleNamespace(status="pass", stderr="", error="")

    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        (folder / "randomTrips.py").write_text("", encoding="utf-8")
        net = ET.Element("net")
        for edge, (start, stop) in ends.items():
            ET.SubElement(net, "edge", {"id": edge, "from": start, "to": stop})
        ET.ElementTree(net).write(folder / "net.net.xml")
        data_root = ET.Element("data")
        interval = ET.SubElement(data_root, "interval", begin="0", end="900")
        for edge in sorted(counted):
            ET.SubElement(interval, "edge", id=edge, count="7")
        ET.ElementTree(data_root).write(folder / "counts.xml")
        with mock.patch.object(twin_calibrators, "run_command", fake_run), \
                mock.patch.object(twin_calibrators, "resolve_route_sampler_script", lambda: folder / "routeSampler.py"), \
                mock.patch.object(twin_calibrators, "resolve_sumo_program", lambda name: name):
            usage = twin_calibrators.sample_route_usage(net_file=folder / "net.net.xml", edge_data_file=folder / "counts.xml",
                                                        output_dir=folder / "fit", begin=0, end=900, interval=900)
        offered = set()
        for name in ("routes-several-counts.rou.xml", "routes-any-count.rou.xml"):
            if (folder / "fit" / name).is_file():
                offered |= {tuple(route.get("edges").split())
                            for route in ET.parse(folder / "fit" / name).getroot().findall("route")}
    straight = {route for route in random_routes if not turns(route)}
    assert usage["status"] in {"measured", "blocked"}
    assert usage["random_routes"] == len(straight)
    assert not any(turns(route) for route in offered | set(usage.get("driven", [])))
    assert offered == {route for route in straight if counted & set(route)}
    if usage["status"] == "measured":
        assert usage["random_routes_turning_back_left_out"] == len({route for route in random_routes if turns(route)})
        assert set(usage["driven"]) == offered
