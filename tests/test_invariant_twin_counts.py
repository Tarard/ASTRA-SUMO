"""Invariants of the count tables, detector ids and edge constraints of Calibrate and Twin
(``core/detector_demand.py``, ``core/detector_twin.py``).

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (the whole finite domain is enumerated),
TESTED (hypothesis, evidence only) or REFUTED (a counterexample exists; the test pins it or the fix).
"""
from __future__ import annotations

import itertools
import math
import re

import pytest
from hypothesis import given, strategies as st

from astra_sumo.core import detector_demand as dd
from astra_sumo.core import detector_twin as dt
from astra_sumo.core.detector_twin import MappedDetector
from astra_sumo.core.twin_metrics import geh

_ID_TEXT = st.one_of(st.sampled_from(["-12#3", "K 1", "K_1", "é", "ü", "a/b", " a ", "_a", "a_", "1.5", "A-B", "#", ""]),
                     st.text(max_size=8))


# sanitized ids ------------------------------------------------------------------------------------------------

@given(text=_ID_TEXT)
def test_a_sanitized_id_is_plain_not_empty_and_stays_as_it_is(text):
    """TESTED: ``safe_id`` returns only ASCII letters, digits, ``_``, ``.`` and ``-``, never an empty text and no
    ``_`` at either end; sanitizing twice changes nothing; an id that is already plain is kept."""
    cleaned = dd.safe_id(text)
    assert re.fullmatch(r"[A-Za-z0-9_.-]+", cleaned) and not cleaned.startswith("_") and not cleaned.endswith("_")
    assert dd.safe_id(cleaned) == cleaned
    if re.fullmatch(r"[A-Za-z0-9.-]+", text):
        assert cleaned == text


def test_different_ids_can_become_one_sanitized_id_and_the_register_says_so():
    """REFUTED assumption: a sanitized id names one detector. Spaces, ``#``, slashes and every letter outside
    ASCII become ``_``, so these pairs collide; ``_register_safe_id`` refuses the second id of a pair and accepts
    the same id again."""
    for first, second in (("K 1", "K_1"), ("12#3", "12_3"), ("a/b", "a b"), ("é", "ü"), ("_a", "a"), ("é", "unnamed")):
        assert first != second and dd.safe_id(first) == dd.safe_id(second)
        register: dict[str, str] = {}
        assert dd._register_safe_id(first, register, context="detector") == dd.safe_id(first)
        assert dd._register_safe_id(f"  {first} ", register, context="detector") == dd.safe_id(first)
        with pytest.raises(ValueError):
            dd._register_safe_id(second, register, context="detector")
    for blank in ("", "  ", "\t"):
        with pytest.raises(ValueError):
            dd._register_safe_id(blank, {}, context="detector")


def _mapping_row(detector_id: str, lanes: str = "0") -> dict[str, object]:
    return MappedDetector(detector_id, "e", tuple(int(lane) for lane in lanes.split()), 5.0, False, "active",
                          "reviewed").row()


def test_a_reviewed_mapping_with_two_detectors_of_one_sanitized_id_is_refused(tmp_path):
    """REFUTED, fixed: ``read_detector_mapping_file`` accepted a mapping a person edited into two rows whose ids
    are equal after sanitizing (``K 1`` and ``K_1``), or with one id twice or none. The loops of both were then
    written and summed under one id and the simulated count given to the row read last. The reader now refuses
    such a table as ``map_detectors`` does."""
    path = tmp_path / "detector-mapping.csv"
    for first, second in (("K 1", "K_1"), ("K1", "K1"), ("K1", " K1 "), ("é", "ü")):
        dd.write_csv(path, [_mapping_row(first), _mapping_row(second, "1")], dt.MAPPING_FIELDS)
        with pytest.raises(ValueError, match="not unique"):
            dt.read_detector_mapping_file(path)
    dd.write_csv(path, [_mapping_row("K1"), _mapping_row("")], dt.MAPPING_FIELDS)
    with pytest.raises(ValueError, match="needs a detector_id"):
        dt.read_detector_mapping_file(path)
    dd.write_csv(path, [_mapping_row("K1"), _mapping_row("K2", "1")], dt.MAPPING_FIELDS)
    assert [item.detector_id for item in dt.read_detector_mapping_file(path)] == ["K1", "K2"]


_DETECTOR_IDS = st.sampled_from(["K1", "K 2", "-12#3", "é1", "a,b", 'q"uote', "line\nbreak", "x;y"])
_MAPPED = st.builds(
    MappedDetector, detector_id=_DETECTOR_IDS, edge_id=st.sampled_from(["e1", "-12#3", "é"]),
    lane_indices=st.lists(st.integers(0, 4), unique=True, max_size=3).map(lambda lanes: tuple(sorted(lanes))),
    pos=st.integers(0, 100000).map(lambda value: value / 100), full_cross_section=st.booleans(),
    mapping_status=st.sampled_from(["active", "needs_review", "unmapped"]),
    mapping_reason=st.sampled_from(["nearest", "two, edges", ""]),
    distance_m=st.one_of(st.none(), st.just(3.25)), heading_error_deg=st.one_of(st.none(), st.just(12.5)),
    lon=st.sampled_from(["", "9.99"]), lat=st.sampled_from(["", "53.55"]), heading_deg=st.sampled_from(["", "270"]))


@given(mapped=st.lists(_MAPPED, max_size=5, unique_by=lambda item: dd.safe_id(item.detector_id)))
def test_a_mapping_file_reads_back_what_the_twin_uses(tmp_path, mapped):
    """TESTED: a written mapping reads back with the same id, edge, lanes, position (to the centimetre), cross
    section flag, status, reason and coordinates, also for ids with commas, quotes and line breaks."""
    path = tmp_path / "detector-mapping.csv"
    dt.write_detector_mapping_file(path, mapped)
    again = dt.read_detector_mapping_file(path)
    assert len(again) == len(mapped)
    for written, read in zip(mapped, again):
        for name in ("edge_id", "lane_indices", "full_cross_section", "mapping_status", "mapping_reason", "lon", "lat",
                     "heading_deg"):
            assert getattr(read, name) == getattr(written, name), name
        assert read.detector_id == written.detector_id.strip() and read.pos == pytest.approx(written.pos, abs=0.005)


def test_a_mapping_file_does_not_keep_the_distance_and_heading_error(tmp_path):
    """REFUTED assumption: writing and reading a mapping is the identity. ``distance_m`` and
    ``heading_error_deg`` are written for the reviewer and not read back; the twin does not use them."""
    written = MappedDetector("K1", "e", (0,), 5.0, True, "active", "nearest", distance_m=3.25, heading_error_deg=12.5)
    path = tmp_path / "detector-mapping.csv"
    dt.write_detector_mapping_file(path, [written])
    assert dd.read_csv_rows(path)[0]["distance_m"] == "3.25"
    read = dt.read_detector_mapping_file(path)[0]
    assert read != written and (read.distance_m, read.heading_error_deg) == (None, None)


@given(mapped=st.lists(_MAPPED, max_size=5, unique_by=lambda item: dd.safe_id(item.detector_id)))
def test_every_loop_has_its_own_id_and_belongs_to_one_detector(tmp_path, mapped):
    """TESTED: for detectors with different sanitized ids every written loop id is unique, each active detector
    has one loop per counted lane under its sanitized id, and an inactive detector has none."""
    import xml.etree.ElementTree as ET

    path = tmp_path / "loops.add.xml"
    groups = dt._write_loops(path, mapped, interval=900)
    loops = [loop.get("id") for loop in ET.parse(path).getroot()]
    assert len(loops) == len(set(loops)) == sum(len(item.lane_indices) for item in mapped
                                                if item.mapping_status == "active")
    assert sorted(loop for found in groups.values() for loop in found) == sorted(loops)
    for item in mapped:
        expected = len(item.lane_indices) if item.mapping_status == "active" else 0
        assert len(groups.get(dd.safe_id(item.detector_id), [])) == expected


# count tables -------------------------------------------------------------------------------------------------

@st.composite
def _count_tables(draw):
    interval = draw(st.sampled_from([60, 300, 900, 3600]))
    bins = draw(st.integers(1, 8))
    begin = draw(st.integers(0, 4)) * interval
    cells = [(detector, begin + index * interval) for detector in ["d1", "d 2", "-3#1"] for index in range(bins)]
    known = draw(st.lists(st.sampled_from(cells), unique=True, min_size=1))
    rows = [{"detector_id": detector, "begin": first, "end": first + interval, "count": draw(st.integers(0, 5000))}
            for detector, first in known]
    return rows, begin, begin + bins * interval, interval


@given(table=_count_tables(), shift=st.integers(0, 3), cut=st.integers(0, 3))
def test_read_counts_keeps_exactly_the_rows_inside_the_window(tmp_path, table, shift, cut):
    """TESTED: with a window of whole intervals every row inside it is kept with its count, every other row is
    counted as outside, nothing is invented for an interval without a row, and the window and interval are
    reported as given."""
    rows, begin, end, interval = table
    path = tmp_path / "counts.csv"
    dd.write_csv(path, rows, ["detector_id", "begin", "end", "count"])
    window_begin, window_end = begin + shift * interval, end - cut * interval
    inside = {(row["detector_id"], row["begin"], row["end"]): row["count"] for row in rows
              if row["begin"] >= window_begin and row["end"] <= window_end}
    if window_end <= window_begin or not inside:
        with pytest.raises(ValueError):
            dt.read_counts(path, begin=window_begin, end=window_end)
        return
    read = dt.read_counts(path, begin=window_begin, end=window_end)
    assert read["counts"] == inside and read["rows_outside_window"] == len(rows) - len(inside)
    assert (read["begin"], read["end"], read["interval"]) == (window_begin, window_end, interval)
    whole = dt.read_counts(path, begin=None, end=None)
    assert whole["begin"] == min(row["begin"] for row in rows) and whole["end"] == max(row["end"] for row in rows)
    assert sum(whole["counts"].values()) == sum(row["count"] for row in rows)


@pytest.mark.parametrize("row", [
    {"detector_id": "d", "begin": "0", "end": "900", "count": "-1"},
    {"detector_id": "d", "begin": "0", "end": "900", "count": "1.5"},
    {"detector_id": "d", "begin": "0", "end": "900", "count": "nan"},
    {"detector_id": "d", "begin": "0", "end": "900", "count": "inf"},
    {"detector_id": "d", "begin": "0", "end": "900", "count": ""},
    {"detector_id": "d", "begin": "0", "end": "900", "count": "many"},
    {"detector_id": "d", "begin": "900", "end": "900", "count": "1"},
    {"detector_id": "d", "begin": "900", "end": "0", "count": "1"},
    {"detector_id": "d", "begin": "-900", "end": "0", "count": "1"},
    {"detector_id": "d", "begin": "0.5", "end": "900", "count": "1"},
    {"detector_id": " ", "begin": "0", "end": "900", "count": "1"},
    {"detector_id": "d", "begin": "0", "end": "", "count": "1"},
])
def test_a_count_row_that_is_not_a_whole_count_of_a_real_interval_is_refused(tmp_path, row):
    """PROVED-EXHAUSTIVE over the twelve kinds of bad row: a negative, fractional, missing or non-numeric count,
    NaN and infinity, an empty or reversed interval, a negative or fractional time and a blank detector id all
    raise; none is read as zero."""
    path = tmp_path / "counts.csv"
    dd.write_csv(path, [{"detector_id": "ok", "begin": "0", "end": "900", "count": "1"}, row],
                 ["detector_id", "begin", "end", "count"])
    with pytest.raises(ValueError):
        dt.read_counts(path, begin=None, end=None)


def test_a_second_row_for_one_detector_interval_and_mixed_or_shifted_intervals_are_refused(tmp_path):
    """PROVED-EXHAUSTIVE over the four table-level faults: a repeated detector interval (also when the id differs
    only by spaces), two interval lengths, a row off the interval grid, and a window that is no whole number of
    intervals all raise."""
    path = tmp_path / "counts.csv"
    good = {"detector_id": "d", "begin": "0", "end": "900", "count": "1"}
    for rows, window in (
            ([good, good], (None, None)), ([good, {**good, "detector_id": " d "}], (None, None)),
            ([good, {"detector_id": "d", "begin": "900", "end": "1200", "count": "1"}], (None, None)),
            ([good, {"detector_id": "e", "begin": "450", "end": "1350", "count": "1"}], (None, None)),
            ([good], (0, 1000)), ([good], (900, 0))):
        dd.write_csv(path, rows, ["detector_id", "begin", "end", "count"])
        with pytest.raises(ValueError):
            dt.read_counts(path, begin=window[0], end=window[1])
    dd.write_csv(path, [{"detector_id": "d", "begin": "0.0", "end": "9e2", "count": "3.0"}],
                 ["detector_id", "begin", "end", "count"])
    assert dt.read_counts(path, begin=None, end=None)["counts"] == {("d", 0, 900): 3}


@given(days=st.lists(_count_tables(), min_size=1, max_size=3))
def test_the_typical_day_lies_between_the_days_and_leaves_unknown_intervals_unknown(tmp_path, days):
    """TESTED: the mean count of an interval lies between the smallest and largest count of the days that
    measured it and is that count when one day did; an interval no day measured has no row; days of different
    interval lengths are refused."""
    paths, values, intervals = [], {}, set()
    for number, (rows, _begin, _end, interval) in enumerate(days):
        path = tmp_path / f"day{number}.csv"
        dd.write_csv(path, rows, ["detector_id", "begin", "end", "count"])
        paths.append(path)
        intervals.add(interval)
        for row in rows:
            values.setdefault((row["detector_id"], row["begin"], row["end"]), []).append(row["count"])
    output = tmp_path / "typical.csv"
    if len(intervals) != 1:
        with pytest.raises(ValueError):
            dt.mean_counts(paths, output)
        return
    report = dt.mean_counts(paths, output)
    written = {(row["detector_id"], int(row["begin"]), int(row["end"])): int(row["count"])
               for row in dd.read_csv_rows(output)}
    assert set(written) == set(values) and report["rows"] == len(values) and report["days"] == len(days)
    for key, found in values.items():
        assert min(found) <= written[key] <= max(found)
        assert abs(written[key] - sum(found) / len(found)) <= 0.5
    assert report["rows_measured_on_every_day"] == sum(len(found) == len(days) for found in values.values())


def test_the_typical_day_rounds_a_half_to_the_even_count():
    """REFUTED assumption: the rounded mean rounds a half up. Python rounds to the even neighbour, so the mean of
    0 and 1 is 0 and that of 1 and 2 is 2; over many intervals the two cancel."""
    assert (round((0 + 1) / 2), round((1 + 2) / 2), round((2 + 3) / 2)) == (0, 2, 2)


# edge constraints ---------------------------------------------------------------------------------------------

@st.composite
def _mapped_and_counts(draw):
    lanes = {"e1": {0, 1}, "e2": {0}, "e3": {0, 1, 2}}
    mapped, counts = [], {}
    for number in range(draw(st.integers(1, 6))):
        edge = draw(st.sampled_from(sorted(lanes)))
        full = draw(st.booleans())
        indices = tuple(sorted(lanes[edge])) if full else tuple(sorted(draw(
            st.sets(st.sampled_from(sorted(lanes[edge])), min_size=1, max_size=len(lanes[edge])))))
        status = draw(st.sampled_from(["active", "active", "active", "needs_review", "unmapped"]))
        mapped.append(MappedDetector(f"d{number}", edge, indices, 5.0, full, status, ""))
        for first in (0, 900, 1800):
            if draw(st.booleans()):
                counts[(f"d{number}", first, first + 900)] = draw(st.integers(0, 500))
    return mapped, counts, lanes


@given(case=_mapped_and_counts())
def test_an_edge_is_constrained_only_by_counts_that_cover_all_its_lanes_in_a_known_interval(case):
    """TESTED: every active detector and no other has a role; an edge total exists exactly for an interval in
    which every fitting detector of the edge is known and is their sum; a detector that only compares constrains
    nothing; lane detectors fit exactly when they count every passenger lane once."""
    mapped, counts, lanes = case
    constraints, roles = dt.edge_constraints(mapped, counts, passenger_lanes=lanes)
    active = [item for item in mapped if item.mapping_status == "active"]
    assert set(roles) == {item.detector_id for item in active} and set(roles.values()) <= {"fit", "compare_only"}
    for edge in lanes:
        here = sorted((item for item in active if item.edge_id == edge), key=lambda item: item.detector_id)
        fitting = [item for item in here if roles[item.detector_id] == "fit"]
        full = [item for item in here if item.full_cross_section]
        if full:
            assert fitting == [full[0]]
        elif fitting:
            covered = [index for item in fitting for index in item.lane_indices]
            assert fitting == here and sorted(covered) == sorted(lanes[edge])
        else:
            covered = [index for item in here for index in item.lane_indices]
            assert not here or sorted(covered) != sorted(lanes[edge])
        for first in (0, 900, 1800):
            found = [counts.get((item.detector_id, first, first + 900)) for item in fitting]
            if fitting and all(value is not None for value in found):
                assert constraints[(first, first + 900, edge)] == sum(found)
            else:
                assert (first, first + 900, edge) not in constraints
    assert set(key[2] for key in constraints) <= set(lanes)


@given(case=_mapped_and_counts(), data=st.data())
def test_a_count_that_becomes_unknown_removes_a_constraint_and_never_lowers_one(case, data):
    """TESTED: taking one known count away removes at most the total of its edge in its interval; no other total
    changes and none is recomputed as if the missing count were zero."""
    mapped, counts, lanes = case
    if not counts:
        return
    before, _roles = dt.edge_constraints(mapped, counts, passenger_lanes=lanes)
    gone = data.draw(st.sampled_from(sorted(counts)))
    fewer = {key: value for key, value in counts.items() if key != gone}
    after, _roles = dt.edge_constraints(mapped, fewer, passenger_lanes=lanes)
    edge = next(item.edge_id for item in mapped if item.detector_id == gone[0])
    assert set(after) <= set(before)
    assert set(before) - set(after) <= {(gone[1], gone[2], edge)}
    assert all(after[key] == before[key] for key in after)


# interval aggregation -----------------------------------------------------------------------------------------

_EDGE_ROWS = st.lists(st.fixed_dictionaries({
    "edge_id": st.sampled_from(["e1", "-12#3", "é"]), "begin": st.sampled_from(["0", "900", "900.0", "1800"]),
    "width": st.sampled_from([900, 1800]), "count": st.integers(0, 400),
    "detector_id": st.sampled_from(["d1", "d2", "d3", ""]), "lane_id": st.sampled_from(["l0", "l1", ""]),
}), min_size=1, max_size=8)


def _as_rows(drawn):
    return [{"edge_id": row["edge_id"], "begin": row["begin"], "end": str(float(row["begin"]) + row["width"]),
             "count": str(row["count"]), "detector_id": row["detector_id"], "lane_id": row["lane_id"]} for row in drawn]


@given(drawn=_EDGE_ROWS, window=st.sampled_from([None, (0.0, 1800.0), (900.0, 2700.0), (0.0, 3600.0)]),
       random=st.randoms(use_true_random=False))
def test_edge_counts_per_interval_conserve_the_counts_inside_the_window(drawn, window, random):
    """TESTED: the totals per (begin, end, edge) sum to the counts of the rows inside the window, a row that
    reaches outside the window adds nothing, every key appears once in sorted order, time bins of one edge are
    not merged, and the order of the rows does not matter."""
    rows = _as_rows(drawn)
    begin, end = window if window else (None, None)
    found = dd.aggregate_edge_counts_by_interval(rows, begin=begin, end=end)
    inside = [row for row in rows if window is None
              or (float(row["begin"]) >= begin and float(row["end"]) <= end)]
    assert sum(item.entered for item in found) == sum(int(row["count"]) for row in inside)
    keys = [(item.begin, item.end, item.edge_id) for item in found]
    assert keys == sorted(set(keys))
    assert set(keys) == {(float(row["begin"]), float(row["end"]), row["edge_id"]) for row in inside}
    for item in found:
        mine = [row for row in inside
                if (float(row["begin"]), float(row["end"]), row["edge_id"]) == (item.begin, item.end, item.edge_id)]
        assert item.entered == sum(int(row["count"]) for row in mine)
        assert item.detector_ids == tuple(sorted({row["detector_id"] for row in mine if row["detector_id"]}))
        assert item.lane_ids == tuple(sorted({row["lane_id"] for row in mine if row["lane_id"]}))
    shuffled = list(rows)
    random.shuffle(shuffled)
    assert dd.aggregate_edge_counts_by_interval(shuffled, begin=begin, end=end) == found


def test_a_row_given_twice_counts_twice():
    """REFUTED assumption: a detector contributes one count per interval. ``aggregate_edge_counts_by_interval``
    sums every row of an edge and interval, so the same row twice doubles the edge total without a word, where
    ``read_counts`` of the twin refuses a second row. Left as it is: rows per lane of one detector are summed by
    design and cannot be told from a repeated row without a lane id."""
    row = {"edge_id": "e", "begin": "0", "end": "900", "count": "7", "detector_id": "d"}
    assert dd.aggregate_edge_counts_by_interval([row, dict(row)])[0].entered == 14


def test_edge_count_rows_with_bad_bounds_or_counts_are_refused():
    """PROVED-EXHAUSTIVE over the faults tried: a window with one bound, an empty window, a row without bounds
    and no window, a reversed interval, a blank edge, and a negative, fractional, non-numeric or infinite count
    all raise; a row without bounds takes the window as its one interval."""
    good = {"edge_id": "e", "begin": "0", "end": "900", "count": "1"}
    with pytest.raises(ValueError):
        dd.aggregate_edge_counts_by_interval([good], begin=0.0)
    with pytest.raises(ValueError):
        dd.aggregate_edge_counts_by_interval([good], begin=900.0, end=900.0)
    for change in ({"begin": ""}, {"end": ""}, {"end": "0"}, {"edge_id": " "}, {"count": "-1"}, {"count": "1.5"},
                   {"count": "x"}, {"count": "inf"}, {"count": "nan"}, {"count": ""}):
        with pytest.raises(ValueError):
            dd.aggregate_edge_counts_by_interval([{**good, **change}])
    whole = dd.aggregate_edge_counts_by_interval([{"edge_id": "e", "count": "4"}], begin=0.0, end=3600.0)
    assert [(item.begin, item.end, item.entered) for item in whole] == [(0.0, 3600.0, 4)]


# one GEH, headings --------------------------------------------------------------------------------------------

def test_the_two_geh_functions_of_the_package_are_one_function():
    """PROVED-EXHAUSTIVE (bounded: whole counts 0..200 x 0..200): ``detector_demand.geh_value`` and
    ``twin_metrics.geh`` return the same float."""
    for expected, measured in itertools.product(range(201), repeat=2):
        assert dd.geh_value(expected, measured) == geh(expected, measured)


def test_the_heading_error_over_every_pair_of_whole_degrees():
    """PROVED-EXHAUSTIVE (bounded: whole degrees -360..719 against 0..359, 388 800 pairs): the error lies in
    0..180, is zero exactly for equal headings modulo 360, is 180 for opposite ones, and does not depend on the
    order or on a full turn."""
    for first in range(-360, 720):
        for second in range(360):
            error = dt._heading_error(first, second)
            assert 0.0 <= error <= 180.0
            assert error == min((first - second) % 360, (second - first) % 360)
    assert dt._heading_error(10.0, 350.0) == dt._heading_error(350.0, 10.0) == 20.0


@given(points=st.lists(st.tuples(st.integers(-50, 50), st.integers(-50, 50)), min_size=2, max_size=5),
       share=st.floats(0, 1.5))
def test_the_heading_of_a_polyline_is_that_of_the_segment_under_the_offset(points, share):
    """TESTED: the heading is a compass angle in 0..360 (north 0, east 90), that of the first segment of positive
    length reaching the offset, and that of the last segment beyond the end."""
    shape = [(float(x), float(y)) for x, y in points]
    lengths = [math.dist(a, b) for a, b in zip(shape, shape[1:])]
    offset = share * sum(lengths)
    heading = dt._heading_at(shape, offset)
    assert 0.0 <= heading < 360.0
    travelled, expected = 0.0, None
    for (a, b), length in zip(zip(shape, shape[1:]), lengths):
        if length > 0 and travelled + length >= offset:
            expected = math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360.0
            break
        travelled += length
    if expected is None:
        a, b = shape[-2], shape[-1]
        expected = math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360.0
    assert heading == expected
    assert dt._heading_at([(0.0, 0.0), (0.0, 5.0)], 1.0) == 0.0 and dt._heading_at([(0.0, 0.0), (5.0, 0.0)], 1.0) == 90.0


def test_a_shape_without_length_points_north():
    """REFUTED assumption: every lane shape has a direction. A shape whose points are all the same has heading 0
    (north) and a shape of one point raises IndexError; netconvert writes no such lane."""
    assert dt._heading_at([(3.0, 3.0), (3.0, 3.0)], 0.0) == 0.0
    with pytest.raises(IndexError):
        dt._heading_at([(3.0, 3.0)], 0.0)
