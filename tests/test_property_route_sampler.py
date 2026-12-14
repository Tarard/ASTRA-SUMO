"""Property tests of the routeSampler inputs and outputs and of the route-sensor incidence audit.

Each test names the commit whose fix or rule it generalises.
"""
from __future__ import annotations

import csv
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given, settings, strategies as st

from astra_sumo.core.detector_demand import EdgeCount, write_interval_edge_data
from astra_sumo.core.route_sampler import (
    parse_route_sampler_mismatch,
    route_sampler_interval,
    summarize_route_sampler_solution,
    validate_route_sampler_edge_counts,
    write_candidate_routes,
)
from astra_sumo.core.route_sensor_matrix import audit_route_sensor_incidence

EDGES = ["a", "b", "c", "d"]
bins_st = st.dictionaries(st.tuples(st.integers(0, 7), st.sampled_from([300, 900]), st.sampled_from(EDGES)),
                          st.integers(0, 300), max_size=16)


def _edge_data(folder: Path, bins) -> Path:
    path = folder / "counts.xml"
    write_interval_edge_data(path, [EdgeCount(edge, count, (), (), float(slot * width), float((slot + 1) * width))
                                    for (slot, width, edge), count in bins.items()])
    return path


# --- count constraints that routeSampler accepts ------------------------------------------------------------------

@settings(max_examples=80)
@given(bins_st, st.integers(0, 3), st.integers(1, 8), st.sampled_from([300, 900]))
def test_one_bin_width_is_reported_exactly_when_the_bins_cover_the_window_without_gaps(bins, first, count, unit) -> None:
    """bdeecb65: the interval reported for routeSampler is the one bin width of the edgeData when its bins have one
    width and cover the window from begin to end without a gap or a bin outside, and None otherwise; it never
    raises, and whenever it is reported the strict validation accepts the file and conserves the total count."""
    begin, end = first * unit, (first + count) * unit
    with tempfile.TemporaryDirectory() as folder:
        path = _edge_data(Path(folder), bins)
        before = path.read_bytes()
        found = route_sampler_interval(path, begin=float(begin), end=float(end))
        widths = {width for _slot, width, _edge in bins}
        covered = sorted({slot * width for slot, width, _edge in bins})
        fits = len(widths) == 1 and covered == list(range(begin, end, next(iter(widths))))
        assert found == (next(iter(widths)) if fits else None)
        if fits:
            checked = validate_route_sampler_edge_counts(path, begin=begin, end=end, interval=found)
            assert checked == {"interval_count": len(covered), "edge_row_count": len(bins),
                               "total_count": sum(bins.values())}
        assert route_sampler_interval(path, begin=begin + 0.5, end=float(end)) is None
        assert path.read_bytes() == before


@settings(max_examples=60)
@given(st.lists(st.tuples(st.integers(0, 5), st.integers(1, 3), st.lists(st.tuples(st.sampled_from(EDGES), st.one_of(
           st.integers(-3, 50).map(str), st.none())), max_size=3)), max_size=6), st.integers(1, 6))
def test_edge_data_is_accepted_only_with_the_standard_count_on_a_gapless_grid(intervals, count) -> None:
    """bdeecb65: validation accepts an edgeData file exactly when its intervals are, in order, the bins of the window
    at the given width, every edge row has a non-negative ``count`` attribute and there is at least one row; then
    the total is the sum of the counts. Anything else raises ValueError."""
    width, begin, end = 300, 0, count * 300
    with tempfile.TemporaryDirectory() as folder:
        root = ET.Element("data")
        for slot, length, rows in intervals:
            element = ET.SubElement(root, "interval", begin=str(slot * width), end=str((slot + length) * width))
            for edge, value in rows:
                ET.SubElement(element, "edge", {"id": edge, **({"entered": "1"} if value is None else {"count": value})})
        path = Path(folder) / "counts.xml"
        ET.ElementTree(root).write(path)
        rows = [value for _slot, _length, edges in intervals for _edge, value in edges]
        valid = ([slot * width for slot, _length, _rows in intervals] == list(range(begin, end, width))
                 and all(length == 1 for _slot, length, _rows in intervals)
                 and rows and all(value is not None and int(value) >= 0 for value in rows))
        if valid:
            assert validate_route_sampler_edge_counts(path, begin=begin, end=end, interval=width)["total_count"] == sum(
                int(value) for value in rows)
            assert route_sampler_interval(path, begin=begin, end=end) == width
        else:
            with pytest.raises(ValueError):
                validate_route_sampler_edge_counts(path, begin=begin, end=end, interval=width)
            assert route_sampler_interval(path, begin=begin, end=end) is None


# --- routeSampler outputs --------------------------------------------------------------------------------------------

@settings(max_examples=60)
@given(st.lists(st.one_of(st.none(), st.floats(-500, 500, allow_nan=False)), max_size=12))
def test_an_empty_mismatch_is_unknown_and_a_deficit_is_never_cancelled_by_an_overflow(deficits) -> None:
    """bdeecb65 (routeSampler output read by the calibration chain): the absolute deficit is the sum of |deficit| over
    the rows that carry one, so an overflow never cancels a shortfall; a file without such a row reports None, not
    a perfect match."""
    with tempfile.TemporaryDirectory() as folder:
        root = ET.Element("data")
        interval = ET.SubElement(root, "interval", begin="0", end="900")
        for number, deficit in enumerate(deficits):
            ET.SubElement(interval, "edge", {"id": f"e{number}", **({} if deficit is None else {"deficit": repr(deficit)})})
        ET.ElementTree(root).write(Path(folder) / "mismatch.xml")
        result = parse_route_sampler_mismatch(Path(folder) / "mismatch.xml")
    known = [value for value in deficits if value is not None]
    assert result["row_count"] == len(known)
    if known:
        assert result["absolute_deficit"] == pytest.approx(sum(abs(value) for value in known))
        assert result["overflow"] == pytest.approx(sum(-value for value in known if value < 0))
        assert result["absolute_deficit"] >= abs(sum(known)) - 1e-9 and result["absolute_deficit"] >= result["overflow"]
    else:
        assert result["absolute_deficit"] is None and result["overflow"] is None


routes_st = st.lists(st.lists(st.sampled_from(EDGES), min_size=1, max_size=4).map(tuple), min_size=1, max_size=5)


@settings(max_examples=60)
@given(st.lists(st.tuples(st.integers(0, 3), st.floats(0, 899.5, allow_nan=False), st.integers(0, 4)), max_size=20),
       routes_st, st.randoms(use_true_random=False))
def test_a_route_solution_is_counted_per_interval_and_route_whatever_the_jitter_and_order(vehicles, routes, random) -> None:
    """bdeecb65 (routeSampler output read by the calibration chain): the solution fingerprint counts every vehicle
    once in the interval of its departure and on its full edge sequence; it is the same for any departure inside the
    interval, any order of the vehicles, and for named or inline routes."""
    def summary(rows, inline: bool):
        with tempfile.TemporaryDirectory() as folder:
            root = ET.Element("routes")
            for number, edges in enumerate(routes):
                ET.SubElement(root, "route", id=f"r{number}", edges=" ".join(edges))
            for number, (slot, offset, route) in enumerate(rows):
                vehicle = ET.SubElement(root, "vehicle", id=f"v{number}", depart=repr(slot * 900 + offset))
                if inline:
                    ET.SubElement(vehicle, "route", edges=" ".join(routes[route % len(routes)]))
                else:
                    vehicle.set("route", f"r{route % len(routes)}")
            ET.ElementTree(root).write(Path(folder) / "d.rou.xml")
            return summarize_route_sampler_solution(Path(folder) / "d.rou.xml", begin=0, end=3600, interval=900)

    first = summary(vehicles, True)
    expected: dict[tuple[int, str], int] = {}
    for slot, _offset, route in vehicles:
        key = (slot * 900, " ".join(routes[route % len(routes)]))
        expected[key] = expected.get(key, 0) + 1
    assert {(row["begin"], row["edges"]): row["vehicle_count"] for row in first["route_allocations"]} == expected
    assert first["vehicle_count"] == len(vehicles) == sum(expected.values())
    moved = [(slot, random.uniform(0, 899.5), route) for slot, _offset, route in vehicles]
    random.shuffle(moved)
    assert summary(moved, False)["allocation_signature_sha256"] == first["allocation_signature_sha256"]


@settings(max_examples=60)
@given(st.lists(st.tuples(st.sampled_from(["r1", "r2", "r3", "r4", ""]), st.lists(st.sampled_from(EDGES), max_size=4)),
                max_size=6))
def test_candidate_routes_are_written_once_each_or_refused(rows) -> None:
    """bdeecb65 (candidate routes handed to routeSampler): every usable manifest row (an id and at least one edge)
    becomes exactly one route with its edges in order; a repeated id or a manifest without a usable row raises
    ValueError and the manifest is unchanged."""
    with tempfile.TemporaryDirectory() as folder:
        manifest = Path(folder) / "candidates.csv"
        with manifest.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["route_id", "edges"])
            writer.writerows([[route_id, " ".join(edges)] for route_id, edges in rows])
        before = manifest.read_bytes()
        usable = [(route_id, edges) for route_id, edges in rows if route_id and edges]
        if not usable or len({route_id for route_id, _edges in usable}) != len(usable):
            with pytest.raises(ValueError):
                write_candidate_routes(manifest, Path(folder) / "out" / "routes.xml")
        else:
            assert write_candidate_routes(manifest, Path(folder) / "out" / "routes.xml") == len(usable)
            written = ET.parse(Path(folder) / "out" / "routes.xml").getroot().findall("route")
            assert [(route.get("id"), route.get("edges").split()) for route in written] == usable
        assert manifest.read_bytes() == before


# --- route-sensor incidence ------------------------------------------------------------------------------------------

@settings(max_examples=60)
@given(st.lists(st.lists(st.sampled_from(EDGES + ["x", "y"]), min_size=1, max_size=6), min_size=1, max_size=6),
       st.sets(st.sampled_from(EDGES), min_size=1), st.integers(1, 3), st.randoms(use_true_random=False))
def test_an_incidence_entry_is_the_number_of_times_a_route_crosses_a_sensor(routes, sensors, intervals, random) -> None:
    """e277a1b9, c760ead0, 1214840b (route-sensor matrix; the solver built on it is gone): the signature of a route is
    how often it traverses each measured edge (a loop counts twice), routes with equal signatures form one class,
    a route over no measured edge is named as unobserved, rank + nullity is the number of routes, and the audit does
    not depend on the order of the routes."""
    def audit(order):
        with tempfile.TemporaryDirectory() as folder:
            manifest = Path(folder) / "candidates.csv"
            with manifest.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["route_id", "edges"])
                writer.writerows([[f"r{number}", " ".join(routes[number])] for number in order])
            root = ET.Element("data")
            for number in range(intervals):
                interval = ET.SubElement(root, "interval", begin=str(number * 900), end=str(number * 900 + 900))
                for edge in sorted(sensors):
                    ET.SubElement(interval, "edge", id=edge, count="1")
            ET.ElementTree(root).write(Path(folder) / "counts.xml")
            return audit_route_sensor_incidence(manifest, Path(folder) / "counts.xml")

    result = audit(range(len(routes)))
    edges = sorted(sensors)
    signature = {f"r{number}": [route.count(edge) for edge in edges] for number, route in enumerate(routes)}
    matrix = np.array([signature[f"r{number}"] for number in range(len(routes))]).T
    assert result["constrained_edges"] == edges and result["status"] == "pass"
    classes = {tuple(row["signature"]): row["route_ids"] for row in result["all_route_signature_classes"]}
    assert classes == {key: sorted(name for name, value in signature.items() if tuple(value) == key)
                       for key in {tuple(value) for value in signature.values()}}
    assert result["unobserved_route_ids"] == sorted(name for name, value in signature.items() if not any(value))
    assert result["rank"] == np.linalg.matrix_rank(matrix) and result["rank"] + result["nullity"] == len(routes)
    assert result["sensor_route_overlap"]["matrix"] == (matrix @ matrix.T).tolist()
    assert result["independent_bin_expansion"]["variable_count"] == len(routes) * intervals
    expected = ("underdetermined-unbounded-without-prior" if result["unobserved_route_ids"]
                else "underdetermined" if result["rank"] < len(routes) else "full-column-rank")
    assert result["identifiability_status"] == expected
    order = list(range(len(routes)))
    random.shuffle(order)
    again = audit(order)
    for key in ("rank", "nullity", "all_route_signature_classes", "unobserved_route_ids", "identifiability_status",
                "sensor_route_overlap"):
        assert again[key] == result[key]
