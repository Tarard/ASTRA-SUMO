"""Property tests of count handling: intervals, constraints, strict detector output, recovery, stall and lane hold.

Each test names the commit whose fix or rule it generalises. A missing detector interval is unknown, never zero.
"""
from __future__ import annotations

import csv
import json
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from astra_sumo.core.detector_demand import (
    EdgeInfo,
    aggregate_edge_counts_by_interval,
    compare_expected_to_e1_strict,
    e1_counts_by_detector_interval_strict,
    read_declared_boundaries,
    sum_e1_counts_by_group,
    write_interval_edge_data,
)
from astra_sumo.core.detector_demand_replay import recover_point_detector_measurements, run_point_detector_demand
from astra_sumo.core.detector_twin import MappedDetector, edge_constraints, mean_counts, read_counts
from astra_sumo.tools.demand_tools import sumo_detector_count_constraints

EDGES = ["a", "b", "c"]
DETECTORS = ["d1", "d2", "d3", "d4"]
counts_st = st.integers(min_value=0, max_value=500)
count_rows_st = st.lists(st.fixed_dictionaries({
    "detector_id": st.sampled_from(DETECTORS), "edge_id": st.sampled_from(EDGES),
    "slot": st.integers(0, 5), "width": st.sampled_from([300, 900]), "count": counts_st}), max_size=20)


def _rows(rows) -> list[dict[str, str]]:
    return [{"detector_id": row["detector_id"], "edge_id": row["edge_id"], "begin": str(row["slot"] * row["width"]),
             "end": str((row["slot"] + 1) * row["width"]), "expected_total": str(row["count"])} for row in rows]


def _write_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]) if rows else ["detector_id", "begin", "end"])
        writer.writeheader()
        writer.writerows(rows)
    return path


# --- count constraints keep every time bin -------------------------------------------------------------------------

@given(count_rows_st, st.randoms(use_true_random=False))
def test_edge_counts_keep_every_time_bin_and_conserve_the_total(rows, random) -> None:
    """bdeecb65: counts are summed per (begin, end, edge) and never across time bins; the total is conserved and the
    result does not depend on the order of the rows."""
    source = _rows(rows)
    counts = aggregate_edge_counts_by_interval(source)
    expected: dict[tuple[float, float, str], int] = {}
    for row in source:
        key = (float(row["begin"]), float(row["end"]), row["edge_id"])
        expected[key] = expected.get(key, 0) + int(row["expected_total"])
    assert {(item.begin, item.end, item.edge_id): item.entered for item in counts} == expected
    assert len(counts) == len(expected) and sum(item.entered for item in counts) == sum(row["count"] for row in rows)
    shuffled = list(source)
    random.shuffle(shuffled)
    assert aggregate_edge_counts_by_interval(shuffled) == counts


@given(count_rows_st, st.integers(0, 3), st.integers(1, 6))
def test_a_window_keeps_exactly_the_bins_that_lie_inside_it(rows, first, bins) -> None:
    """bdeecb65: with a window only rows whose whole interval lies inside it are counted, so a bin that reaches out
    of the window adds nothing (it is not cut and not read as zero)."""
    begin, end = first * 300.0, (first + bins) * 300.0
    source = _rows(rows)
    inside = [row for row in source if float(row["begin"]) >= begin and float(row["end"]) <= end]
    assert aggregate_edge_counts_by_interval(source, begin=begin, end=end) == aggregate_edge_counts_by_interval(inside)


@settings(max_examples=50)
@given(count_rows_st)
def test_edge_data_round_trips_the_counts_of_every_bin(rows) -> None:
    """bdeecb65: the routeSampler edgeData written from the constraints holds one ``count`` per (interval, edge) with
    the summed value, and nothing else."""
    counts = aggregate_edge_counts_by_interval(_rows(rows))
    with tempfile.TemporaryDirectory() as folder:
        write_interval_edge_data(Path(folder) / "counts.xml", counts)
        root = ET.parse(Path(folder) / "counts.xml").getroot()
    read = {(float(interval.get("begin")), float(interval.get("end")), edge.get("id")): int(edge.get("count"))
            for interval in root.findall("interval") for edge in interval.findall("edge")}
    assert read == {(item.begin, item.end, item.edge_id): item.entered for item in counts}
    assert all(set(edge.attrib) == {"id", "count"} for edge in root.iter("edge"))
    begins = [(float(interval.get("begin")), float(interval.get("end"))) for interval in root.findall("interval")]
    assert begins == sorted(set(begins))


@settings(max_examples=40)
@given(count_rows_st.filter(bool), st.integers(1, 8))
def test_the_count_constraint_tool_conserves_counts_and_leaves_its_input_alone(rows, bins) -> None:
    """bdeecb65: the tool's edgeData total equals the counts of the rows inside the window, it reports the number of
    distinct bins, and the source table is byte-identical afterwards (AGENTS rule 1)."""
    with tempfile.TemporaryDirectory() as folder:
        source = _write_csv(Path(folder) / "expected.csv", _rows(rows))
        before = source.read_bytes()
        end = bins * 900.0
        result = sumo_detector_count_constraints(str(source), str(Path(folder) / "out"), begin=0.0, end=end)
        inside = [row for row in rows if (row["slot"] + 1) * row["width"] <= end]
        assert source.read_bytes() == before
        assert result["status"] == ("pass" if inside else "fail")
        assert result["expected_total"] == sum(row["count"] for row in inside)
        assert result["interval_count"] == len({(row["slot"], row["width"]) for row in inside})
        assert result["edge_count"] == len({row["edge_id"] for row in inside})
        written = ET.parse(result["edge_data_file"]).getroot()
        assert sum(int(edge.get("count")) for edge in written.iter("edge")) == result["expected_total"]
        with open(result["time_bin_count_constraints"], encoding="utf-8", newline="") as handle:
            assert sum(int(row["expected_total"]) for row in csv.DictReader(handle)) == result["expected_total"]


# --- strict detector output ----------------------------------------------------------------------------------------

records_st = st.dictionaries(st.tuples(st.sampled_from(["l1", "l2", "l3", "l4"]), st.integers(0, 5)), counts_st, max_size=20)


def _key(loop: str, slot: int) -> tuple[str, str, str]:
    return (loop, f"{slot * 300:g}", f"{slot * 300 + 300:g}")


@given(records_st, st.dictionaries(st.sampled_from(["g1", "g2", "g3"]),
                                   st.lists(st.sampled_from(["l1", "l2", "l3", "l4"]), max_size=3, unique=True)))
def test_a_group_bin_is_known_only_when_every_loop_has_a_record(records, groups) -> None:
    """7a2816fb, AGENTS rule 6: the count of a detector over several lanes is the sum of its loops in an interval, and
    the interval stays missing (not zero, not a partial sum) when any of its loops has no record there."""
    counts = {_key(loop, slot): value for (loop, slot), value in records.items()}
    summed = sum_e1_counts_by_group(counts, groups)
    expected = {}
    for group, loops in groups.items():
        for slot in range(6):
            if loops and all((loop, slot) in records for loop in loops):
                expected[_key(group, slot)] = sum(records[(loop, slot)] for loop in loops)
    assert summed == expected


@given(records_st, st.lists(st.tuples(st.sampled_from(["l1", "l2", "l3", "l4"]), st.integers(0, 5), counts_st),
                            max_size=20, unique_by=lambda row: row[:2]))
def test_a_missing_measurement_is_none_and_a_measured_zero_is_zero(records, expected) -> None:
    """c16c1da7, 7a2816fb, AGENTS rule 6: every expected bin gives one comparison in order; a bin without a record is
    ``missing`` with no measurement and no difference, a bin with one (also 0) is ``matched`` with measured - expected."""
    counts = {_key(loop, slot): value for (loop, slot), value in records.items()}
    rows = [{"detector_id": loop, "begin": str(slot * 300), "end": str(slot * 300 + 300), "expected_total": str(count)}
            for loop, slot, count in expected]
    compared = compare_expected_to_e1_strict(rows, counts)
    assert len(compared) == len(rows)
    for (loop, slot, count), row in zip(expected, compared):
        assert (row["detector_id"], row["begin"], row["expected_total"]) == (loop, f"{slot * 300:g}", count)
        if (loop, slot) in records:
            assert row["measurement_status"] == "matched" and row["measured_nVehContrib"] == records[(loop, slot)]
            assert row["diff_nVehContrib_minus_expected"] == records[(loop, slot)] - count
        else:
            assert row["measurement_status"] == "missing"
            assert row["measured_nVehContrib"] is None and row["diff_nVehContrib_minus_expected"] is None


@settings(max_examples=50)
@given(st.lists(st.tuples(st.sampled_from(["l1", "l2", "l3"]), st.integers(0, 5), counts_st), min_size=1, max_size=12,
                unique_by=lambda row: row[:2]),
       st.floats(0, 1), st.lists(st.tuples(st.sampled_from(["l1", "l2", "l3", "l9"]), st.integers(0, 6), counts_st),
                                 min_size=1, max_size=12, unique_by=lambda row: row[:2]))
def test_truncated_detector_output_yields_exactly_the_completed_records(records, cut, expected) -> None:
    """c16c1da7: cutting the native detector file anywhere recovers exactly the records written completely before the
    cut (a prefix of the full result), each with its own count; nothing is invented, a cut-off record stays missing,
    the result is never a formal fit and the inputs are unchanged."""
    parts = ['<?xml version="1.0" encoding="UTF-8"?>\n<detector>\n']
    ends = []
    for loop, slot, count in records:
        parts.append(f'    <interval begin="{slot * 300}.00" end="{slot * 300 + 300}.00" id="{loop}" nVehContrib="{count}"/>\n')
        ends.append(sum(len(part) for part in parts) - 1)  # offset just after "/>"
    parts.append("</detector>\n")
    text = "".join(parts)
    size = round(cut * len(text))
    complete = {(loop, slot): count for (loop, slot, count), end in zip(records, ends) if end <= size}
    with tempfile.TemporaryDirectory() as folder:
        raw = Path(folder) / "field-counts.xml"
        raw.write_text(text[:size], encoding="utf-8")
        table = _write_csv(Path(folder) / "expected.csv", [
            {"detector_id": loop, "begin": str(slot * 300), "end": str(slot * 300 + 300), "expected_total": str(count)}
            for loop, slot, count in expected])
        before = raw.read_bytes(), table.read_bytes()
        report = recover_point_detector_measurements(detector_xml=raw, expected_counts_csv=table,
                                                     output_dir=Path(folder) / "recovered")
        with open(report["field_comparison"], encoding="utf-8", newline="") as handle:
            compared = list(csv.DictReader(handle))
        assert (raw.read_bytes(), table.read_bytes()) == before and report["inputs_unchanged"]
    assert report["completed_records"] == len(complete) and not report["errors"]
    recovered = {(row["detector_id"], int(float(row["begin"])) // 300): int(row["measured_nVehContrib"])
                 for row in compared if row["measured_nVehContrib"] != ""}
    assert recovered == {key: complete[key] for key in ((loop, slot) for loop, slot, _count in expected) if key in complete}
    assert report["recovered_field_bins"] == len(recovered)
    assert report["missing_field_bins"] == len(expected) - len(recovered)
    assert report["status"] == ("measured" if recovered else "no_effect")
    assert report["formal_result"] is False and report["exact_count_fit"] is False and report["field_metrics"] is None
    assert report["native_completion_established"] is False
    assert (report["source_parse_error"] is None) == (size == len(text) or size == len(text) - 1)


@settings(max_examples=50)
@given(st.lists(st.tuples(st.sampled_from(["l1", "l2"]), st.integers(0, 3), st.sampled_from(["3", "0", "2.5", "-1", "", "x"])),
                min_size=1, max_size=8))
def test_the_strict_parser_never_guesses_a_count(records) -> None:
    """c16c1da7 (recovery does not relax validation): the strict E1 parser returns every record of the file, or
    raises ValueError when a count is missing, fractional, negative or not a number, or an interval comes twice."""
    with tempfile.TemporaryDirectory() as folder:
        root = ET.Element("detector")
        for loop, slot, count in records:
            ET.SubElement(root, "interval", id=loop, begin=str(slot * 300), end=str(slot * 300 + 300),
                          **({} if count == "" else {"nVehContrib": count}))
        ET.ElementTree(root).write(Path(folder) / "e1.xml")
        valid = all(count in {"3", "0"} for _loop, _slot, count in records) \
            and len({(loop, slot) for loop, slot, _count in records}) == len(records)
        if valid:
            counts = e1_counts_by_detector_interval_strict(Path(folder) / "e1.xml")
            assert counts == {_key(loop, slot): int(count) for loop, slot, count in records}
        else:
            with pytest.raises(ValueError):
                e1_counts_by_detector_interval_strict(Path(folder) / "e1.xml")


# --- observed counts of the twin -------------------------------------------------------------------------------------

@settings(max_examples=60)
@given(st.dictionaries(st.tuples(st.sampled_from(DETECTORS), st.integers(0, 7)), counts_st, min_size=1, max_size=24),
       st.one_of(st.none(), st.tuples(st.integers(0, 4), st.integers(1, 8))))
def test_read_counts_keeps_the_rows_inside_the_window_and_invents_none(table, window) -> None:
    """7a2816fb, AGENTS rule 6: the counts read back are exactly the rows of the table that lie inside the window;
    an interval the table lacks is absent (unknown), and rows outside the window are counted, not dropped silently."""
    begin, end = (None, None) if window is None else (window[0] * 900, (window[0] + window[1]) * 900)
    with tempfile.TemporaryDirectory() as folder:
        path = _write_csv(Path(folder) / "counts.csv", [
            {"detector_id": detector, "begin": str(slot * 900), "end": str(slot * 900 + 900), "count": str(count)}
            for (detector, slot), count in table.items()])
        inside = {(detector, slot * 900, slot * 900 + 900): count for (detector, slot), count in table.items()
                  if window is None or (slot * 900 >= begin and slot * 900 + 900 <= end)}
        if not inside:
            with pytest.raises(ValueError):
                read_counts(path, begin=begin, end=end)
            return
        read = read_counts(path, begin=begin, end=end)
    assert read["counts"] == inside and read["interval"] == 900
    assert read["rows_outside_window"] == len(table) - len(inside)
    assert (read["end"] - read["begin"]) % 900 == 0


lanes_st = st.lists(st.integers(0, 2), min_size=1, max_size=3, unique=True).map(lambda lanes: tuple(sorted(lanes)))


@given(st.dictionaries(st.sampled_from(DETECTORS), st.tuples(st.sampled_from(EDGES), lanes_st, st.booleans())),
       st.dictionaries(st.tuples(st.sampled_from(DETECTORS), st.integers(0, 3)), counts_st, max_size=16))
def test_an_edge_is_constrained_only_in_bins_where_its_whole_cross_section_is_counted(detectors, table) -> None:
    """7a2816fb, AGENTS rule 6: an edge total exists for a bin only when the fitting detectors of the edge cover every
    passenger lane and each has a count in that bin, and then it is their sum; an unknown bin constrains nothing."""
    passenger = {edge: {0, 1, 2} for edge in EDGES}
    mapped = [MappedDetector(detector, edge, lanes, 10.0, lanes == (0, 1, 2), "active" if active else "needs_review", "x")
              for detector, (edge, lanes, active) in detectors.items()]
    counts = {(detector, slot * 900, slot * 900 + 900): value for (detector, slot), value in table.items()}
    constraints, roles = edge_constraints(mapped, counts, passenger_lanes=passenger)
    assert set(roles) == {item.detector_id for item in mapped if item.mapping_status == "active"}
    assert set(roles.values()) <= {"fit", "compare_only"}
    for edge in EDGES:
        fitting = [item for item in mapped if roles.get(item.detector_id) == "fit" and item.edge_id == edge]
        covered = [lane for item in fitting for lane in item.lane_indices]
        assert not fitting or sorted(covered) == [0, 1, 2]  # every lane once: no lane counted twice, none left out
        for slot in range(4):
            key = (slot * 900, slot * 900 + 900, edge)
            values = [counts.get((item.detector_id, key[0], key[1])) for item in fitting]
            if fitting and all(value is not None for value in values):
                assert constraints[key] == sum(values)
            else:
                assert key not in constraints


@settings(max_examples=50)
@given(st.lists(st.dictionaries(st.tuples(st.sampled_from(DETECTORS), st.integers(0, 5)), counts_st, min_size=1,
                                max_size=12), min_size=1, max_size=3))
def test_a_typical_day_is_the_mean_of_the_days_that_measured_an_interval(days) -> None:
    """7a2816fb, AGENTS rule 6: each interval of the mean table is the rounded mean over the days that measured it,
    an interval no day measured is absent, and the mean of one day is that day."""
    with tempfile.TemporaryDirectory() as folder:
        paths = [_write_csv(Path(folder) / f"day{number}.csv", [
            {"detector_id": detector, "begin": str(slot * 900), "end": str(slot * 900 + 900), "count": str(count)}
            for (detector, slot), count in day.items()]) for number, day in enumerate(days)]
        result = mean_counts(paths, Path(folder) / "mean.csv")
        with open(result["file"], encoding="utf-8", newline="") as handle:
            mean = {(row["detector_id"], int(row["begin"]) // 900): int(row["count"]) for row in csv.DictReader(handle)}
    expected = {}
    for key in set().union(*days):
        found = [day[key] for day in days if key in day]
        expected[key] = round(sum(found) / len(found))
    assert mean == expected and result["rows"] == len(expected) and result["days"] == len(days)
    assert result["rows_measured_on_every_day"] == sum(all(key in day for day in days) for key in expected)
    if len(days) == 1:
        assert mean == days[0]


# --- declared boundaries ---------------------------------------------------------------------------------------------

@settings(max_examples=60)
@given(st.dictionaries(st.sampled_from(["e1", "e2", "e3", "e4"]),
                       st.tuples(st.sampled_from(["j1", "j2"]), st.sampled_from(["j1", "j2"]), st.booleans()), max_size=4),
       st.lists(st.tuples(st.sampled_from(["j1", "j2"]),
                          st.lists(st.sampled_from(["e1", "e2", "e3", "e4", "e9"]), max_size=3, unique=True),
                          st.lists(st.sampled_from(["e1", "e2", "e3", "e4", "e9"]), max_size=3, unique=True)), max_size=3))
def test_every_declared_boundary_road_is_selected_or_named_with_a_reason(network, zones) -> None:
    """fc4f92a7: a declared entry is used only when the road exists, starts at the declared junction and takes
    passenger cars (an exit: ends there); every other declared road is reported, none is dropped silently, and the
    boundary file is not changed."""
    edges = {edge: EdgeInfo(edge, start, stop, passenger, 100.0) for edge, (start, stop, passenger) in network.items()}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "boundaries.json"
        path.write_text(json.dumps({"zones": [{"junction_id": junction, "entry_edges": entries, "exit_edges": exits}
                                              for junction, entries, exits in zones]}), encoding="utf-8")
        before = path.read_bytes()
        entries, exits, report = read_declared_boundaries(path, edges)
        assert path.read_bytes() == before and report["source_unchanged"]
    declared = [(role, junction, edge) for junction, ins, outs in zones
                for role, roads in (("entry_edges", ins), ("exit_edges", outs)) for edge in roads]

    def good(role, junction, edge) -> bool:
        return edge in edges and (edges[edge].from_node if role == "entry_edges" else edges[edge].to_node) == junction

    assert entries == sorted({edge for role, junction, edge in declared
                              if role == "entry_edges" and good(role, junction, edge) and edges[edge].allows_passenger})
    assert exits == sorted({edge for role, junction, edge in declared
                            if role == "exit_edges" and good(role, junction, edge) and edges[edge].allows_passenger})
    assert len(report["unresolved"]) == sum(not good(*row) for row in declared)
    assert len(report["nonpassenger_roads"]) == sum(good(*row) and not edges[row[2]].allows_passenger for row in declared)


# --- replay limits -----------------------------------------------------------------------------------------------------

@settings(max_examples=40)
@given(st.sampled_from(["end_s", "step_length", "timeout_seconds", "all_stopped_timeout_s", "time_to_teleport_s",
                        "state_times_s", "backend", "seed", "junction_body_hold", "junction_body_hold_nodes"]),
       st.one_of(st.floats(max_value=0, allow_nan=False), st.just(float("nan")), st.just(float("inf"))), st.integers(0, 3))
def test_an_impossible_replay_limit_stops_before_anything_is_written(name, bad, repeats) -> None:
    """c760ead0, a5c3dc3e, c6056644, db6576bc: a non-positive or non-finite simulation limit, a state time outside the
    run, an unknown backend, a bad seed, or a junction-body hold without lane intentions or with a node scope but no
    hold raises ValueError before the replay directory exists; nothing is run or written."""
    value: object = bad
    if name == "junction_body_hold":
        value = True
    if name == "junction_body_hold_nodes":
        value = tuple(f"n{number}" for number in range(repeats))
    if name == "time_to_teleport_s" and bad == -1:
        value = 0.0
    if name == "state_times_s":
        value = (5.0, 5.0) if repeats == 0 else (bad if bad != 0 else -1.0,) if repeats == 1 else (60.0 + repeats,)
    if name == "backend":
        value = "native" * (repeats + 1)
    if name == "seed":
        value = -1 - repeats if repeats % 2 else float(repeats)
    with tempfile.TemporaryDirectory() as folder:
        missing = Path(folder) / "missing.xml"
        arguments = {"net_file": missing, "route_file": missing, "e1_additional_file": missing,
                     "expected_counts_csv": missing, "output_dir": Path(folder) / "replay", "end_s": 60.0, name: value}
        with pytest.raises(ValueError):
            run_point_detector_demand(**arguments)
        assert list(Path(folder).iterdir()) == []


# --- standstill monitor ------------------------------------------------------------------------------------------------

class _FakeSumo:
    """A TraCI connection that replays a list of steps, each a mapping of the vehicles on the road to their speed."""

    def __init__(self, steps, constants) -> None:
        self.steps, self.tc, self.now, self.subscribed = steps, constants, 0, set()
        self.simulation = self.vehicle = self

    def _cars(self, step: int) -> dict:
        return self.steps[step - 1] if 1 <= step <= len(self.steps) else {}

    def getVersion(self):
        return (0, "fake")

    def subscribe(self, *arguments) -> None:
        if len(arguments) == 2:
            self.subscribed.add(arguments[0])

    def getTime(self) -> float:
        return float(self.now)

    def simulationStep(self, time=0) -> None:
        self.now = int(time) if time else self.now + 1

    def getIDList(self):
        return tuple(self._cars(self.now))

    def getSubscriptionResults(self) -> dict:
        return {self.tc.VAR_TIME: float(self.now),
                self.tc.VAR_DEPARTED_VEHICLES_IDS: tuple(sorted(set(self._cars(self.now)) - set(self._cars(self.now - 1))))}

    def getAllSubscriptionResults(self) -> dict:
        return {car: {self.tc.VAR_SPEED: speed, self.tc.VAR_LANE_ID: "lane_0", self.tc.VAR_LANEPOSITION: position}
                for car, (speed, position) in self._cars(self.now).items() if car in self.subscribed}

    def saveState(self, path: str) -> None:
        Path(path).write_bytes(b"state")

    def getLeader(self, _car, _distance):
        return None

    def getJunctionFoes(self, _car, _distance):
        return []

    def getLaneID(self, _car) -> str:
        return "lane_0"

    def getLanePosition(self, car) -> float:
        return self._cars(self.now)[car][1]

    def getSpeed(self, car) -> float:
        return self._cars(self.now)[car][0]

    def getNextLinks(self, _car):
        return []

    def getNextTLS(self, _car):
        return []

    def getMinGap(self, _car) -> float:
        return 2.5

    def close(self, wait=True) -> None:
        del wait


def _monitor(steps, limit: float, interval: float | None = None) -> dict:
    from types import SimpleNamespace
    from unittest import mock

    from astra_sumo.core import simulation_stall

    constants = pytest.importorskip("traci.constants")
    process = SimpleNamespace(returncode=0, wait=lambda timeout=None: 0)
    with tempfile.TemporaryDirectory() as folder:
        request = {"command": ["sumo"], "end_s": float(len(steps)), "all_stopped_timeout_s": limit,
                   "monitor_interval_s": interval, "monitor_file": str(Path(folder) / "stall-monitor.json")}
        with mock.patch("traci.connect", lambda *_args, **_kwargs: _FakeSumo(steps, constants)), \
                mock.patch("sumolib.miscutils.getFreeSocketPort", lambda: 1), \
                mock.patch.object(simulation_stall.subprocess, "Popen", lambda *_args, **_kwargs: process):
            simulation_stall.monitor_sumo(request)
        return json.loads(Path(request["monitor_file"]).read_text(encoding="utf-8"))


@st.composite
def road_steps(draw) -> list[dict[str, tuple[float, float]]]:
    """Per second the vehicles on the road with speed and lane position: each vehicle is there from a start to an end
    second and mostly stands; it advances when it drives and, rarely, between two seconds at which it stands."""
    length = draw(st.integers(1, 24))
    cars = draw(st.lists(st.tuples(st.integers(0, 8), st.integers(1, 24), st.lists(
        st.sampled_from([(0.0, 0.0)] * 12 + [(4.0, 4.0)] * 2 + [(0.0, 1.0)]), min_size=24, max_size=24)), max_size=3))
    return [{f"v{number}": (moves[step][0], sum(move[1] for move in moves[:step + 1]))
             for number, (start, stay, moves) in enumerate(cars) if start <= step < start + stay}
            for step in range(length)]


@settings(max_examples=80)
@given(road_steps(), st.integers(1, 6), st.integers(1, 6), st.sampled_from([None, None, 1, 2, 3]))
def test_a_replay_stops_exactly_when_every_vehicle_stood_for_the_limit(steps, first, second, interval) -> None:
    """c760ead0, a5c3dc3e: the run is stopped at the first sample at which every vehicle on the road has stood, with
    no departure, for the whole limit, and completes otherwise; an empty road or a departure restarts the clock, and
    with a monitoring interval so does any vehicle whose position changed between two samples. A longer limit never
    stops a run earlier, and a run that a limit stops is stopped by every shorter limit."""
    def reference(limit: int) -> int | None:
        since, now, before, places = None, 0, set(), {}
        while now < len(steps):
            now = now + 1 if interval is None else min(len(steps), now + interval)
            cars = steps[now - 1]
            positions = {} if interval is None else {car: position for car, (_speed, position) in cars.items()}
            still = (bool(cars) and not set(cars) - before and positions == places
                     and all(speed <= 1e-6 for speed, _position in cars.values()))
            before = set(cars) if interval is not None else set(steps[now - 1])
            places = positions
            since = None if not still else now if since is None else since
            if since is not None and now - since >= limit:
                return now
        return None

    short, long_ = sorted((max(first, interval or 1), max(second, interval or 1)))
    found = {}
    for limit in {short, long_}:
        report = _monitor(steps, float(limit), None if interval is None else float(interval))
        stop = reference(limit)
        found[limit] = stop
        assert report["position_changes_reset_standstill"] == (interval is not None)
        if stop is None:
            assert report["status"] == "completed" and report["simulation_time_s"] == len(steps) and report["stop"] is None
        else:
            assert report["status"] == "all_stopped" and report["simulation_time_s"] == stop
            assert report["stop"]["time_s"] == stop and report["stop"]["duration_s"] >= limit
            assert sorted(report["stop"]["vehicles"]) == sorted(steps[stop - 1])
            assert all(row["speed_m_s"] == 0 for row in report["stop"]["vehicles"].values())
    if found[long_] is not None:
        assert found[short] is not None and found[short] <= found[long_]


# --- replay verdict -----------------------------------------------------------------------------------------------------

@settings(max_examples=40)
@given(st.integers(0, 3), st.data())
def test_a_replay_is_measured_only_when_the_run_is_clean_and_every_bin_has_a_record(vehicles, data) -> None:
    """a5c3dc3e, c16c1da7, 4dc4aa6a, 326c6357 (the same rule one level down): a replay reports ``measured`` and gives
    metrics only when the native run passed, reached its end, every vehicle arrived without teleport or collision and
    every expected detector bin has a record; otherwise it is ``invalid``, keeps each missing bin as missing and
    never claims an exact fit. A demand without vehicles is a valid run. The inputs are unchanged."""
    from types import SimpleNamespace
    from unittest import mock

    import astra_sumo.core.detector_demand_replay as replay

    native = data.draw(st.sampled_from(["pass", "pass", "pass", "fail", "timeout"]))
    monitor = data.draw(st.sampled_from(["completed", "completed", "completed", "all_stopped", None]))
    arrived = data.draw(st.integers(0, vehicles)) if data.draw(st.booleans()) else vehicles
    teleports, collisions = data.draw(st.sampled_from([(0, 0), (0, 0), (0, 0), (1, 0), (0, 2)]))
    bins = [(field, slot) for field in ("f1", "f2") for slot in range(2)]
    expected = data.draw(st.dictionaries(st.sampled_from(bins), st.integers(0, 9), min_size=1))
    records = dict(expected) if data.draw(st.booleans()) else data.draw(st.dictionaries(st.sampled_from(bins), st.integers(0, 9)))

    def run(_command, *, cwd, timeout_seconds):
        del timeout_seconds
        (cwd / "summary.xml").write_text(
            f'<summary><step loaded="{vehicles}" inserted="{vehicles}" arrived="{arrived}" running="{vehicles - arrived}" '
            f'waiting="0" teleports="{teleports}" collisions="{collisions}" discarded="0"/></summary>', encoding="utf-8")
        (cwd / "tripinfo.xml").write_text("<tripinfos>" + "".join(
            f'<tripinfo id="v{number}"/>' for number in range(vehicles)) + "</tripinfos>", encoding="utf-8")
        (cwd / "field-counts.xml").write_text("<detector>" + "".join(
            f'<interval id="{field}" begin="{slot * 30}" end="{slot * 30 + 30}" nVehContrib="{count}"/>'
            for (field, slot), count in records.items()) + "</detector>", encoding="utf-8")
        if monitor is not None:
            (cwd / "stall-monitor.json").write_text(json.dumps({"status": monitor}), encoding="utf-8")
        return SimpleNamespace(status=native, returncode=0 if native == "pass" else 1, to_dict=lambda: {"status": native})

    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        files = {"net": "<net/>",
                 "routes": "<routes>" + "".join(f'<vehicle id="v{number}" depart="0"><route edges="a"/></vehicle>'
                                                for number in range(vehicles)) + "</routes>",
                 "loops": '<additional><inductionLoop id="f1" lane="a_0" pos="1" period="30" file="x"/>'
                          '<inductionLoop id="f2" lane="a_1" pos="1" period="30" file="x"/></additional>',
                 "expected": "detector_id,begin,end,expected_total\n" + "".join(
                     f"{field},{slot * 30},{slot * 30 + 30},{count}\n" for (field, slot), count in expected.items())}
        for name, text in files.items():
            (folder / name).write_text(text, encoding="utf-8")
        with mock.patch.object(replay, "run_command", run):
            result = run_point_detector_demand(
                net_file=folder / "net", route_file=folder / "routes", e1_additional_file=folder / "loops",
                expected_counts_csv=folder / "expected", output_dir=folder / "replay", end_s=60)
        assert all((folder / name).read_text(encoding="utf-8") == text for name, text in files.items())
    clean = native == "pass" and monitor == "completed" and arrived == vehicles and not teleports and not collisions
    complete = all(key in records for key in expected)
    exact = sum(records.get(key) == count for key, count in expected.items())
    assert result["status"] == ("measured" if clean and complete else "invalid")
    assert result["healthy"] == clean and result["observer_complete"] == complete and result["inputs_unchanged"]
    assert result["missing_field_bins"] == sum(key not in records for key in expected)
    assert result["exact_field_bins"] == exact
    assert result["exact_count_fit"] == (clean and complete and exact == len(expected))
    assert (result["field_metrics"] is None) == (not (clean and complete))
    assert result["formal_result"] is False and result["vehicle_count"] == vehicles


# --- lane hold through rear clearance ----------------------------------------------------------------------------------

class _Modes:
    """The lane-change mode of every vehicle as TraCI would hold it; a vehicle that left cannot be read or set."""

    def __init__(self) -> None:
        self.modes: dict[str, int] = {}
        self.present: set[str] = set()

    def getLaneChangeMode(self, car: str) -> int:
        assert car in self.present
        return self.modes.setdefault(car, 1621)

    def setLaneChangeMode(self, car: str, mode: int) -> None:
        assert car in self.present
        self.modes[car] = mode

    def getLength(self, _car: str) -> float:
        return 5.0


PATH = [("up_0", 40.0), ("obs", 60.0), (":j_0_0", 12.0), (":j_1_0", 9.0), ("down_0", 40.0)]


@settings(max_examples=60)
@given(st.lists(st.tuples(st.integers(0, 6), st.lists(st.floats(0.0, 25.0, allow_nan=False), min_size=1, max_size=14),
                          st.lists(st.booleans(), min_size=14, max_size=14), st.floats(0, 55, allow_nan=False)),
                min_size=1, max_size=4), st.booleans())
def test_a_held_vehicle_keeps_mode_512_until_its_rear_is_clear_and_then_gets_its_mode_back(cars, junctions) -> None:
    """1100fbd2, 2a88efa9, db6576bc: at every step a vehicle has lane-change mode 512 exactly while a detector hold
    or a junction-body hold is open for it and its own mode otherwise; a detector hold starts only on the assigned
    lane before the rear is clear and ends only once the vehicle has driven its clear distance; every hold ends
    once, also when the vehicle leaves, and a vehicle that left is never commanded."""
    constants = pytest.importorskip("traci.constants")
    from astra_sumo.core.lane_section_hold import LaneSectionHold

    names = [f"v{number}" for number in range(len(cars))]
    assignments = {name: ("obs_0", point) for name, (_start, _moves, _lanes, point) in zip(names, cars)}
    hold = LaneSectionHold(assignments, junction_lane_lengths={":j_0_0": 12.0, ":j_1_0": 9.0} if junctions else None)
    api = _Modes()
    for now in range(0, 24):
        samples = {}
        for name, (start, moves, lanes, _point) in zip(names, cars):
            tick = now - start
            if not 0 <= tick < len(moves):
                continue
            distance = sum(moves[:tick + 1])
            travelled = distance
            for lane, length in PATH:
                if travelled < length:
                    lane = lane if lane != "obs" else ("obs_0" if lanes[tick] else "obs_1")
                    samples[name] = {constants.VAR_LANE_ID: lane, constants.VAR_LANEPOSITION: travelled,
                                     constants.VAR_DISTANCE: distance}
                    break
                travelled -= length
        api.present = set(samples)
        hold.step(api, samples, float(now))
        for name, row in samples.items():
            held = name in hold.held or name in hold.junction_held
            assert api.modes.get(name, 1621) == (512 if held else 1621)
            if name in hold.held:
                assert row[constants.VAR_DISTANCE] < hold.held[name]["clear_distance_m"]
        assert set(hold.held) | set(hold.junction_held) <= set(samples)
        assert set(hold.previous_modes) == set(hold.held) | set(hold.junction_held)
    assert not hold.held and not hold.junction_held and not hold.previous_modes
    report = hold.report()
    started = [event for event in hold.events if event["event"] == "held"]
    assert len({event["vehicle_id"] for event in started}) == len(started)
    assert report["released_vehicles"] + report["left_before_release"] == len(started)
    assert [event["time_s"] for event in hold.events] == sorted(event["time_s"] for event in hold.events)
    for event in started:
        assert event["lane"] == "obs_0" and event["position_m"] < assignments[event["vehicle_id"]][1] + 5.0
        assert event["clear_distance_m"] > 0 and event["previous_mode"] == 1621
    assert ("junction_body_hold" in report) == junctions
    if junctions:
        ends = sum(event["event"] != "held" for event in hold.junction_events)
        assert ends == sum(event["event"] == "held" for event in hold.junction_events)


@settings(max_examples=60)
@given(st.lists(st.tuples(st.sampled_from(["v1", "v2", "v3"]), st.sampled_from(["f1", "f2", "f9"])), max_size=4),
       st.sets(st.sampled_from(["v1", "v2", "v3"])), st.booleans())
def test_lane_intentions_need_one_existing_detector_for_each_vehicle(rows, vehicles, zipped) -> None:
    """1100fbd2: intentions are accepted only when every explicit vehicle has exactly one row naming an existing
    detector and no other vehicle is named; then each vehicle gets the lane and position of its detector, the same
    from a plain and a gzip file."""
    import gzip

    from astra_sumo.core.lane_section_hold import read_lane_intentions

    with tempfile.TemporaryDirectory() as folder:
        loops = Path(folder) / "e1.add.xml"
        loops.write_text('<additional><inductionLoop id="f1" lane="a_0" pos="12.5"/>'
                         '<inductionLoop id="f2" lane="b_1" pos="0"/></additional>', encoding="utf-8")
        text = json.dumps({"vehicles": [{"vehicle_id": car, "field_id": field} for car, field in rows]}).encode()
        path = Path(folder) / ("intentions.json.gz" if zipped else "intentions.json")
        path.write_bytes(gzip.compress(text) if zipped else text)
        named = [car for car, _field in rows]
        valid = len(set(named)) == len(named) and set(named) == vehicles and all(field != "f9" for _car, field in rows)
        if valid:
            fields = {"f1": ("a_0", 12.5), "f2": ("b_1", 0.0)}
            assert read_lane_intentions(path, loops, vehicles) == {car: fields[field] for car, field in rows}
        else:
            with pytest.raises(ValueError):
                read_lane_intentions(path, loops, vehicles)
