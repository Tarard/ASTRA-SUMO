"""The detector-count twin on a small projected network: mapping, constraints, fit, run and comparison."""
from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

from astra_sumo.core.detector_twin import build_local_routes, edge_constraints, map_detectors, mean_counts, read_counts, run_detector_twin
from astra_sumo.core.detector_twin import MappedDetector
from astra_sumo.core.osm_workflow.cleanup import _plan_signals
from astra_sumo.core.twin_supply import replanned_network, served_programs

needs_sumo = pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO required")


def _write(path: Path, header: list[str], rows: list[list[object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows([header, *rows])
    return path


@pytest.fixture(scope="module")
def net(tmp_path_factory) -> Path:
    """A two-way east-west road of two lanes per direction with a one-lane side road at each inner node."""
    folder = tmp_path_factory.mktemp("twin-net")
    nodes = {"w": (8.530, 47.370), "m1": (8.534, 47.370), "m2": (8.538, 47.370), "e": (8.542, 47.370),
             "n": (8.534, 47.373), "s": (8.538, 47.367)}
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{lon}" y="{lat}"/>' for name, (lon, lat) in nodes.items()) + "</nodes>", encoding="utf-8")
    edges = [("w", "m1", 2), ("m1", "m2", 2), ("m2", "e", 2), ("n", "m1", 1), ("m2", "s", 1)]
    (folder / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}_{b}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.9"/>'
        f'<edge id="{b}_{a}" from="{b}" to="{a}" numLanes="{lanes}" speed="13.9"/>' for a, b, lanes in edges) + "</edges>",
        encoding="utf-8")
    target = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--proj.utm", "--no-turnarounds", "--output-file", str(target)], check=True, capture_output=True)
    return target


@needs_sumo
def test_detectors_are_bound_by_heading_and_left_for_review_without_one(net: Path) -> None:
    rows = [
        {"detector_id": "east", "lon": "8.536", "lat": "47.37001", "heading_deg": "90"},
        {"detector_id": "west", "lon": "8.536", "lat": "47.37001", "heading_deg": "270"},
        {"detector_id": "no_heading", "lon": "8.536", "lat": "47.37"},
        {"detector_id": "given", "edge_id": "n_m1"},
        {"detector_id": "one_lane", "edge_id": "w_m1", "lane_index": "1", "pos": "50"},
        {"detector_id": "far", "lon": "8.6", "lat": "47.4", "heading_deg": "90"},
        {"detector_id": "wrong_edge", "edge_id": "nowhere"},
    ]
    mapped = {item.detector_id: item for item in map_detectors(net, rows)}
    assert (mapped["east"].edge_id, mapped["east"].lane_indices, mapped["east"].full_cross_section) \
        == ("m1_m2", (0, 1), True)
    assert mapped["west"].edge_id == "m2_m1" and mapped["west"].heading_error_deg < 5
    assert 140 < mapped["east"].pos < 165  # the point lies halfway along the 300 m edge
    assert mapped["no_heading"].mapping_status == "needs_review"
    assert set(mapped["no_heading"].mapping_reason.split(":")[1].split()) == {"m1_m2", "m2_m1"}
    assert (mapped["given"].mapping_status, mapped["given"].mapping_reason) == ("active", "edge_given")
    assert (mapped["one_lane"].lane_indices, mapped["one_lane"].full_cross_section, mapped["one_lane"].pos) \
        == ((1,), False, 50.0)
    assert mapped["far"].mapping_status == mapped["wrong_edge"].mapping_status == "unmapped"


@needs_sumo
def test_a_named_street_downstream_decides_between_the_two_directions(net: Path) -> None:
    rows = [{"detector_id": "to_north", "lon": "8.536", "lat": "47.37", "toward_name": "North Road"},
            {"detector_id": "to_nowhere", "lon": "8.536", "lat": "47.37", "toward_name": "Unknown Square"},
            {"detector_id": "on_it", "lon": "8.536", "lat": "47.37", "toward_name": "Main Street"}]
    names = {"m1_n": "North Road", "n_m1": "North Road", "m1_m2": "Main Street", "m2_m1": "Main Street"}
    mapped = {item.detector_id: item for item in map_detectors(net, rows, street_names=names)}
    # Only westbound traffic reaches the side road at m1; eastbound traffic ends at the eastern edge of the net.
    assert (mapped["to_north"].edge_id, mapped["to_north"].mapping_reason) == ("m2_m1", "edge_leading_to_named_street")
    assert mapped["to_nowhere"].mapping_status == mapped["on_it"].mapping_status == "needs_review"


def test_local_routes_start_and_end_on_streets_around_the_detector() -> None:
    # A chain a0 -> a1 -> ... -> a9 of 100 m edges with a side street joining and one leaving at the detector d = a5.
    lengths = {f"a{number}": 100.0 for number in range(10)} | {"side_in": 200.0, "side_out": 200.0}
    connections = {f"a{number}": {f"a{number + 1}"} for number in range(9)}
    connections["side_in"] = {"a5"}
    connections["a5"] = {"a6", "side_out"}
    routes = build_local_routes({"d": "a5"}, connections, lengths)
    assert routes and all("a5" in route.edges and len(set(route.edges)) == len(route.edges) for route in routes)
    starts, ends = {route.edges[0] for route in routes}, {route.edges[-1] for route in routes}
    # Starts and ends lie at least 150 m away: not the neighbours a4 and a6, but the side streets and farther edges.
    assert "side_in" in starts and "side_out" in ends and not {"a4", "a5"} & starts and not {"a5", "a6"} & ends
    assert all(route.edges[list(route.edges).index("a5") - 1] in {"a4", "side_in"} for route in routes)


def test_only_full_cross_sections_constrain_and_unknown_bins_stay_unknown() -> None:
    def detector(name: str, edge: str, lanes: tuple[int, ...], full: bool) -> MappedDetector:
        return MappedDetector(name, edge, lanes, 10.0, full, "active", "edge_given")

    mapped = [detector("whole", "a", (0, 1), True), detector("left", "b", (1,), False), detector("right", "b", (0,), False),
              detector("half", "c", (0,), False)]
    counts = {("whole", 0, 300): 10, ("whole", 300, 600): 12, ("left", 0, 300): 3, ("right", 0, 300): 4,
              ("left", 300, 600): 5, ("half", 0, 300): 9}
    constraints, roles = edge_constraints(mapped, counts, passenger_lanes={"a": {0, 1}, "b": {0, 1}, "c": {0, 1}})
    # Edge b has both lanes in the first bin only; edge c is never fully counted.
    assert constraints == {(0, 300, "a"): 10, (300, 600, "a"): 12, (0, 300, "b"): 7}
    assert roles == {"whole": "fit", "left": "fit", "right": "fit", "half": "compare_only"}


def test_counts_need_one_interval_length_inside_the_window(tmp_path: Path) -> None:
    good = _write(tmp_path / "c.csv", ["detector_id", "begin", "end", "count"],
                  [["a", 0, 300, 5], ["a", 300, 600, 6], ["a", 600, 1500, 9]])
    window = read_counts(good, begin=0, end=600)
    assert (window["interval"], window["rows_outside_window"], len(window["counts"])) == (300, 1, 2)
    with pytest.raises(ValueError, match="one interval length"):
        read_counts(good, begin=None, end=None)
    twice = _write(tmp_path / "d.csv", ["detector_id", "begin", "end", "count"], [["a", 0, 300, 5], ["a", 0, 300, 6]])
    with pytest.raises(ValueError, match="second row"):
        read_counts(twice, begin=None, end=None)


def _day(tmp_path: Path, change) -> Path:
    """Six detectors over a day of quarter hours: quiet nights, 100 vehicles a quarter hour by day."""
    rows = []
    for number in range(6):
        for begin in range(0, 86400, 900):
            count = 100 + number if 6 * 3600 <= begin < 22 * 3600 else 1
            rows.append([f"d{number}", begin, begin + 900, change(number, begin, count)])
    return _write(tmp_path / "day.csv", ["detector_id", "begin", "end", "count"], rows)


def test_an_hour_of_zeros_where_traffic_was_expected_is_unknown_and_named(tmp_path: Path) -> None:
    stuck = _day(tmp_path, lambda number, begin, count: 0 if number == 2 and 36000 <= begin < 43200 else count)
    table = read_counts(stuck, begin=None, end=None)
    run, = table["zeros_read_as_unknown"]
    assert (run["detector_id"], run["begin"], run["end"]) == ("d2", 36000, 43200)
    assert 700 < run["expected_about"] < 900
    assert not any(key[0] == "d2" and 36000 <= key[1] < 43200 for key in table["counts"])
    assert ("d2", 35100, 36000) in table["counts"] and ("d2", 43200, 44100) in table["counts"]
    kept = read_counts(stuck, begin=None, end=None, zero_counts="trust")
    assert kept["counts"][("d2", 36000, 36900)] == 0 and kept["zeros_read_as_unknown"] == []


def test_the_zeros_of_a_named_detector_are_kept_and_the_others_still_judged(tmp_path: Path) -> None:
    closed = _day(tmp_path, lambda number, begin, count: 0 if number in {2, 3} and 36000 <= begin < 43200 else count)
    table = read_counts(closed, begin=None, end=None, zero_counts=["d2"])
    assert [row["detector_id"] for row in table["zeros_read_as_unknown"]] == ["d3"]
    assert table["counts"][("d2", 36000, 36900)] == 0 and ("d3", 36000, 36900) not in table["counts"]
    for wrong in ("maybe", [], [2]):
        with pytest.raises(ValueError, match="zero_counts"):
            read_counts(closed, begin=None, end=None, zero_counts=wrong)


def test_a_detector_that_never_counts_is_unknown(tmp_path: Path) -> None:
    dead = _day(tmp_path, lambda number, begin, count: 0 if number == 5 else count)
    table = read_counts(dead, begin=None, end=None)
    assert [(row["detector_id"], row["begin"], row["end"]) for row in table["zeros_read_as_unknown"]] == [("d5", 0, 86400)]
    assert not any(key[0] == "d5" for key in table["counts"])


@pytest.mark.parametrize("change", [
    lambda number, begin, count: 0 if number == 2 and begin < 5 * 3600 else count,  # a quiet night
    lambda number, begin, count: 0 if number == 2 and 36000 <= begin < 37800 else count,  # half an hour
    # a closed road: single vehicles keep coming
    lambda number, begin, count: (begin // 900) % 3 == 0 if number == 2 and 36000 <= begin < 50400 else count,
], ids=["night", "half_an_hour", "closed_road"])
def test_zeros_that_can_be_true_stay_counted(tmp_path: Path, change) -> None:
    table = read_counts(_day(tmp_path, lambda *cell: int(change(*cell))), begin=None, end=None)
    assert table["zeros_read_as_unknown"] == [] and len(table["counts"]) == 6 * 96


def test_zeros_are_not_judged_against_too_few_detectors(tmp_path: Path) -> None:
    rows = [[name, begin, begin + 900, 0 if name == "a" else 100] for name in ("a", "b", "c") for begin in range(0, 14400, 900)]
    table = read_counts(_write(tmp_path / "few.csv", ["detector_id", "begin", "end", "count"], rows), begin=None, end=None)
    assert table["zeros_read_as_unknown"] == [] and table["counts"][("a", 0, 900)] == 0


def test_a_typical_day_leaves_doubtful_zeros_of_one_day_out(tmp_path: Path) -> None:
    (tmp_path / "one").mkdir()
    good = _day(tmp_path / "one", lambda number, begin, count: count)
    stuck = _day(tmp_path, lambda number, begin, count: 0 if number == 2 and 36000 <= begin < 43200 else count)
    result = mean_counts([good, stuck], tmp_path / "mean.csv")
    assert result["zeros_read_as_unknown"][0]["table"] == str(stuck)
    assert read_counts(tmp_path / "mean.csv", begin=None, end=None)["counts"][("d2", 36000, 36900)] == 102


@needs_sumo
def test_twin_fits_demand_to_counts_and_measures_every_detector(net: Path, tmp_path: Path) -> None:
    detectors = _write(tmp_path / "detectors.csv", ["detector_id", "lon", "lat", "heading_deg", "edge_id", "lane_index"], [
        ["main_east", 8.536, 47.37001, 90, "", ""],
        ["main_west", 8.536, 47.36999, 270, "", ""],
        ["from_north", "", "", "", "n_m1", ""],
        ["entry_lane", "", "", "", "w_m1", 1],
        ["ambiguous", 8.540, 47.37, "", "", ""],
    ])
    counts = _write(tmp_path / "counts.csv", ["detector_id", "begin", "end", "count"], [
        ["main_east", 0, 300, 40], ["main_east", 300, 600, 50],
        ["main_west", 0, 300, 30],  # the second bin of main_west is unknown
        ["from_north", 0, 300, 10], ["from_north", 300, 600, 12],
        ["entry_lane", 0, 300, 15], ["entry_lane", 300, 600, 20],
        ["ambiguous", 0, 300, 99],
    ])
    before = {path: path.read_bytes() for path in (net, detectors, counts)}
    report = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "twin",
                               completion_seconds=600)
    assert report["status"] == "measured", report
    assert all(path.read_bytes() == content for path, content in before.items()) and report["inputs_unchanged"]
    stages = report["stages"]
    assert (stages["mapping"]["active"], stages["mapping"]["needs_review"]) == (4, 1)
    assert (stages["counts"]["fit_detectors"], stages["counts"]["compare_only_detectors"]) == (3, 1)
    assert stages["counts"]["unknown_detector_bins"] == 1 and stages["counts"]["edge_constraints"] == 5
    assert stages["run"]["completion"]["arrived"] == stages["fit"]["vehicles"] > 0
    comparison = stages["comparison"]
    # Five constrained bins and two bins of the lane detector that constrains nothing.
    assert (comparison["fit"]["bins"], comparison["compare_only"]["bins"]) == (5, 2)
    assert comparison["fit"]["expected_total"] == 142 and comparison["fit"]["MAE"] <= 5
    assert json.loads(Path(report["artifacts"]["manifest"]).read_text(encoding="utf-8"))["status"] == "measured"
    assert Path(report["artifacts"]["sumo_config"]).is_file()

    # A person resolves the ambiguous detector in the mapping file and runs again from it.
    rows = list(csv.DictReader(Path(report["artifacts"]["detector_mapping"]).open(encoding="utf-8")))
    for row in rows:
        if row["detector_id"] == "ambiguous":
            row.update(edge_id="m2_e", lane_indices="0 1", pos="100", full_cross_section="true", mapping_status="active")
    reviewed = _write(tmp_path / "reviewed.csv", list(rows[0]), [list(row.values()) for row in rows])
    again = run_detector_twin(net_file=net, detectors_csv=None, detector_mapping_csv=reviewed, counts_csv=counts,
                              output_dir=tmp_path / "twin2", completion_seconds=600, map_only=True)
    assert (again["status"], again["reason"], again["stages"]["mapping"]["active"]) == ("measured", "mapping_only", 5)
    with pytest.raises(ValueError, match="new or empty"):
        run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "twin")


@needs_sumo
def test_held_out_detectors_and_another_day_are_scored_apart_from_the_fit(net: Path, tmp_path: Path) -> None:
    detectors = _write(tmp_path / "detectors.csv", ["detector_id", "edge_id"],
                       [["first", "w_m1"], ["middle", "m1_m2"], ["last", "m2_e"], ["side", "n_m1"]])
    day = [[name, begin, begin + 300, count] for name, counts in
           (("first", (30, 36)), ("middle", (40, 44)), ("last", (32, 35)), ("side", (10, 8)))
           for begin, count in zip((0, 300), counts)]
    counts = _write(tmp_path / "counts.csv", ["detector_id", "begin", "end", "count"], day)
    other = _write(tmp_path / "other.csv", ["detector_id", "begin", "end", "count"],
                   [[name, begin, end, count + 2] for name, begin, end, count in day])
    before = {path: path.read_bytes() for path in (net, detectors, counts, other)}
    report = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=[counts, other],
                               output_dir=tmp_path / "twin", completion_seconds=600, holdout_detectors=["middle"],
                               validation_counts_csv=other, supply={"time_to_teleport_s": 300})
    assert report["status"] == "measured", report
    assert all(path.read_bytes() == content for path, content in before.items()) and report["inputs_unchanged"]
    stages = report["stages"]
    assert stages["typical_day"]["days"] == 2 and stages["counts"]["holdout_detectors"] == 1
    assert stages["fit"]["method"] == "dynamic" and stages["supply"]["time_to_teleport_s"] == 300
    cards = stages["comparison"]["scorecards"]
    assert set(cards) >= {"fit", "holdout", "holdout_time"}
    assert cards["holdout"]["per_detector"].keys() == {"middle"}
    assert "in-sample" in cards["fit"]["scope"] and "out-of-sample" in cards["holdout"]["scope"]
    # The fit-day counts (one more than the typical day) predict the other day; the twin is compared with them.
    assert cards["holdout_time"]["baseline_fit_counts_as_prediction_MAE"] == pytest.approx(1.0)
    assert cards["holdout_time"]["per_interval"]["bins"] == 8
    left_open = stages["comparison"]["identifiability"]
    assert left_open["holdout_detectors"]["middle"]["candidate_routes"] > 0
    assert cards["holdout"]["per_interval"]["bins"] == 2
    # Ten minutes of counts hold no hour, so the report cannot say how close the twin is and says why.
    assert stages["report"]["headline"]["hourly_flow_WAPE_percent"]["value"] == "unknown"
    assert stages["run"]["health"]["trips"] == stages["run"]["completion"]["arrived"]
    with pytest.raises(ValueError, match="fit_method"):
        run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "t2",
                          fit_method="guess")
    blocked = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "t3",
                                holdout_detectors=["nowhere"])
    assert (blocked["status"], blocked["reason"]) == ("blocked", "holdout_detectors_not_active: nowhere")


@needs_sumo
def test_a_mesoscopic_run_is_counted_from_the_vehicles_crossing_times(net: Path, tmp_path: Path) -> None:
    detectors = _write(tmp_path / "detectors.csv", ["detector_id", "edge_id"], [["first", "w_m1"], ["last", "m2_e"]])
    counts = _write(tmp_path / "counts.csv", ["detector_id", "begin", "end", "count"],
                    [["first", 0, 300, 20], ["first", 300, 600, 25], ["last", 0, 300, 15], ["last", 300, 600, 22]])
    report = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "meso",
                               completion_seconds=600, supply={"mesoscopic": True, "signal_timing": "actuated"})
    assert report["status"] == "measured", report
    assert report["stages"]["supply"]["model"] == "mesoscopic"
    assert report["artifacts"]["comparison"].endswith("trajectory-comparison.csv")
    fit = report["stages"]["comparison"]["scorecards"]["fit"]["per_interval"]
    assert fit["bins"] == 4 and fit["MAE"] <= 5
    assert "mesosim" in Path(report["artifacts"]["sumo_config"]).read_text(encoding="utf-8")


@needs_sumo
def test_calibrators_hold_the_counted_flow_and_held_out_detectors_are_scored_apart(net: Path, tmp_path: Path) -> None:
    detectors = _write(tmp_path / "detectors.csv", ["detector_id", "edge_id"],
                       [["first", "w_m1"], ["middle", "m1_m2"], ["side", "n_m1"]])
    # The window starts at 06:00; the last interval of the side road was not measured.
    rows = [[name, 21600 + 300 * number, 21900 + 300 * number, count]
            for name, counts in (("first", (30, 36, 33)), ("middle", (40, 44, 41)), ("side", (10, 8)))
            for number, count in enumerate(counts)]
    counts = _write(tmp_path / "counts.csv", ["detector_id", "begin", "end", "count"], rows)
    before = {path: path.read_bytes() for path in (net, detectors, counts)}
    report = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "twin",
                               completion_seconds=300, fit_method="calibrators", holdout_detectors=["middle"])
    assert report["status"] == "measured", report
    assert all(path.read_bytes() == content for path, content in before.items()) and report["inputs_unchanged"]
    # What the run was asked for stands in the manifest, so that it can be run again: the seed too.
    assert report["settings"] == {"fit_method": "calibrators", "seed": 42, "step_length": 1.0, "completion_seconds": 300,
                                  "supply": {}, "zero_counts": "check", "holdout_detectors": ["middle"]}
    stages = report["stages"]
    assert stages["fit"]["method"] == "calibrators" and stages["fit"]["calibrated_edges"] == 2
    # The road on from each counted edge was followed; this small network squeezes no lanes.
    assert (stages["lane_continuity"]["status"], stages["lane_continuity"]["counted_edges_checked"]) == ("measured", 2)
    assert stages["lane_continuity"]["chains"] == []
    # The network has no turnarounds, so no random route turns back and none is left out.
    assert stages["fit"]["random_routes_turning_back_left_out"] == 0 and stages["fit"]["random_routes"] > 0
    assert stages["supply"]["time_to_teleport_s"] == 300 and report["window"]["simulation_begin"] == 21600
    # Only the counted, not held-out edges carry a calibrator, each with one flow per measured interval.
    root = ET.parse(report["artifacts"]["calibrators"]).getroot()
    flows = {item.get("edge"): [float(flow.get("vehsPerHour")) for flow in item] for item in root.iter("calibrator")}
    assert flows == {"w_m1": [360.0, 432.0, 396.0], "n_m1": [120.0, 96.0]}
    cards = stages["comparison"]["scorecards"]
    assert cards["fit"]["scope"].startswith("enforced") and "out-of-sample" in cards["holdout"]["scope"]
    assert cards["fit"]["per_interval"]["bins"] == 5 and cards["fit"]["per_interval"]["MAE"] <= 3
    assert cards["holdout"]["per_detector"].keys() == {"middle"} and cards["holdout"]["per_interval"]["bins"] == 3
    # Every vehicle of the run came from a calibrator, and the report says per edge how many passed.
    passed = {row["edge_id"]: row for row in stages["run"]["calibrators"]["edges"]}
    assert passed.keys() == {"w_m1", "n_m1"} and passed["w_m1"]["counted"] == 99
    assert stages["run"]["vehicles"]["inserted"] == stages["run"]["calibrators"]["inserted"] > 0
    # The calibrators' own count and what they took out of jams stand beside the detector error.
    assert 0.9 <= stages["run"]["calibrators"]["passed_share"] <= 1.01
    assert stages["run"]["calibrators"]["cleared_share_of_inserted"] == 0
    assert Path(report["artifacts"]["sumo_config"]).is_file()
    with pytest.raises(ValueError, match="calibrators"):
        run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "t2",
                          fit_method="calibrators", supply={"mesoscopic": True})
    # Rerouting is a setting of the calibrated run; it is written into the configuration SUMO ran.
    again = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "t3",
                              completion_seconds=300, fit_method="calibrators", supply={"reroute_period_s": 60})
    assert again["status"] == "measured" and again["stages"]["supply"]["reroute_period_s"] == 60
    assert 'device.rerouting.period value="60"' in Path(again["artifacts"]["sumo_config"]).read_text(encoding="utf-8")
    # Arm programs are a signal timing of the run; this network has no signal, so none is written.
    arms = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "t5",
                             completion_seconds=300, fit_method="calibrators", supply={"signal_timing": "arms"})
    assert (arms["status"], arms["stages"]["supply"]["signal_timing"], arms["stages"]["supply"]["programs"]) == (
        "measured", "arms", 0)
    with pytest.raises(ValueError, match="reroute_period_s"):
        run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "t4",
                          supply={"reroute_period_s": 60})


@needs_sumo
def test_calibrators_leave_a_red_light_queue_alone_unless_asked(tmp_path: Path) -> None:
    """A counted edge of 100 m in front of a signal, with a flow below what the green passes."""
    nodes = {"w": (8.5200, 47.37), "a": (8.5333, 47.37), "j": (8.53463, 47.37), "e": (8.5480, 47.37),
             "s": (8.53463, 47.365), "n": (8.53463, 47.375)}
    (tmp_path / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{lon}" y="{lat}" type="{"traffic_light" if name == "j" else "priority"}"/>'
        for name, (lon, lat) in nodes.items()) + "</nodes>", encoding="utf-8")
    (tmp_path / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}_{b}" from="{a}" to="{b}" numLanes="1" speed="13.9"/>'
        for a, b in (("w", "a"), ("a", "j"), ("j", "e"), ("s", "j"), ("j", "n"))) + "</edges>", encoding="utf-8")
    net = tmp_path / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(tmp_path / "n.nod.xml"), "--edge-files", str(tmp_path / "e.edg.xml"),
                    "--proj.utm", "--no-turnarounds", "--output-file", str(net)], check=True, capture_output=True)
    detectors = _write(tmp_path / "detectors.csv", ["detector_id", "edge_id"], [["approach", "a_j"]])
    counts = _write(tmp_path / "counts.csv", ["detector_id", "begin", "end", "count"],
                    [["approach", 900 * number, 900 * number + 900, 125] for number in range(4)])

    def calibrators(name: str, supply: dict[str, object]) -> dict[str, object]:
        report = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / name,
                                   completion_seconds=300, fit_method="calibrators", supply=supply)
        assert report["status"] == "measured", report
        assert f'jamThreshold="{report["stages"]["supply"]["calibrator_jam_threshold"]:g}"' in Path(
            report["artifacts"]["calibrators"]).read_text(encoding="utf-8")
        return report["stages"]["run"]["calibrators"]

    # By default no vehicle is deleted out of the queue, and the edge carries its count.
    default = calibrators("default", {})
    assert default["cleared_in_jams"] == 0 and default["passed_share"] >= 0.9
    assert default["not_inserted"] == default["counted"] - default["passed"]
    # SUMO's own threshold takes vehicles out of the same queue and does not replace them.
    sumo_default = calibrators("sumo-default", {"calibrator_jam_threshold": 0.5})
    assert sumo_default["cleared_in_jams"] > 0.05 * sumo_default["counted"]
    assert sumo_default["passed"] < default["passed"]
    assert sumo_default["counted"] - sumo_default["passed"] == sumo_default["cleared_in_jams"] + sumo_default["not_inserted"]
    for wrong in ({"calibrator_jam_threshold": 1.5}, {"calibrator_jam_threshold": -0.1}):
        with pytest.raises(ValueError, match="calibrator_jam_threshold"):
            run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "wrong",
                              fit_method="calibrators", supply=wrong)
    with pytest.raises(ValueError, match="calibrator_jam_threshold"):
        run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "wrong",
                          supply={"calibrator_jam_threshold": 0})


def _one_edge(folder: Path, length: float = 80) -> Path:
    net = folder / "one-edge.net.xml"
    net.write_text(f'<net><edge id="a" from="x" to="y"><lane id="a_0" length="{length}"/></edge></net>', encoding="utf-8")
    return net


@pytest.mark.parametrize(("length", "vehicle", "front"), [(80, None, "4.9"), (80, {"length": 4.5}, "4.4"), (2, None, "1.9")])
def test_an_inserted_vehicle_starts_with_its_back_before_the_lane_and_never_beyond_a_short_one(tmp_path, length, vehicle, front) -> None:
    from astra_sumo.core.twin_calibrators import write_calibrators

    write_calibrators(net_file=_one_edge(tmp_path, length), driven=[("a", "b")], constraints={(0, 900, "a"): 5},
                      output_file=tmp_path / "cal.add.xml", vehicle_type=vehicle)
    flow = ET.parse(tmp_path / "cal.add.xml").getroot().find("calibrator/flow")
    assert flow.get("departPos") == front and (flow.get("type") is not None) == bool(vehicle)


@needs_sumo
@pytest.mark.parametrize("loop_m", [0.1, 3.0])
def test_a_loop_near_the_start_of_a_calibrated_edge_sees_every_inserted_vehicle(tmp_path, monkeypatch, loop_m) -> None:
    from astra_sumo.core import twin_calibrators

    monkeypatch.setattr(twin_calibrators, "RANDOM_TRIPS", 200)
    nodes, edges, net = (tmp_path / name for name in ("n.nod.xml", "e.edg.xml", "road.net.xml"))
    nodes.write_text("<nodes>" + "".join(f'<node id="{i}" x="{i * 600}" y="0"/>' for i in range(5)) + "</nodes>")
    edges.write_text("<edges>" + "".join(f'<edge id="e{i}" from="{i}" to="{i + 1}"/>' for i in range(4)) + "</edges>")
    subprocess.run(["netconvert", "-n", str(nodes), "-e", str(edges), "-o", str(net)], check=True, capture_output=True)
    detectors = _write(tmp_path / "detectors.csv", ["detector_id", "edge_id", "pos"], [["loop", "e0", loop_m]])
    counts = _write(tmp_path / "counts.csv", ["detector_id", "begin", "end", "count"], [["loop", 0, 900, 60]])
    report = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "twin", seed=1,
                               fit_method="calibrators")
    assert report["status"] == "measured", report["reason"]
    assert report["stages"]["run"]["calibrators"]["inserted"] == 60
    assert report["stages"]["comparison"]["scorecards"]["fit"]["per_interval"]["simulated_total"] == 60


def test_a_calibrator_gets_every_fitted_route_onward(tmp_path: Path) -> None:
    from astra_sumo.core.twin_calibrators import write_calibrators

    # 200 fitted vehicles leave the counted edge by 100 different ways: one way took 101 of them, 99 took one each.
    driven = [("in", "a", "out0")] * 101 + [("in", "a", f"out{number}") for number in range(1, 100)]
    written = write_calibrators(net_file=_one_edge(tmp_path), driven=driven, constraints={(0, 900, "a"): 50},
                                output_file=tmp_path / "cal.add.xml")
    routes = list(ET.parse(tmp_path / "cal.add.xml").getroot().iter("route"))
    assert written["routes_onward"] == len(routes) == 100
    assert {route.get("edges") for route in routes} == {f"a out{number}" for number in range(100)}
    assert sum(float(route.get("probability")) for route in routes) == 200


def test_a_count_over_a_long_interval_reaches_the_calibrator_in_pieces(tmp_path: Path) -> None:
    from astra_sumo.core.twin_calibrators import calibrator_shortfall, flow_pieces, write_calibrators

    # A quarter of an hour stays one flow; an hour becomes twelve whose vehicles add up to the count.
    assert flow_pieces(0, 900, 125) == [(0, 900, 125)]
    hour = flow_pieces(3600, 7200, 125)
    assert [end - begin for begin, end, _ in hour] == [300] * 12 and hour[0][0] == 3600 and hour[-1][1] == 7200
    assert sum(vehicles for _, _, vehicles in hour) == 125 and {vehicles for _, _, vehicles in hour} == {10, 11}
    constraints = {(0, 3600, "a"): 125, (3600, 7200, "a"): 7}
    written = write_calibrators(net_file=_one_edge(tmp_path), driven=[("a", "b")], constraints=constraints,
                                output_file=tmp_path / "cal.add.xml")
    assert written["calibrated_edges"] == ["a"]
    flows = list(ET.parse(tmp_path / "cal.add.xml").getroot().iter("flow"))
    assert len(flows) == 24
    assert sum(float(flow.get("vehsPerHour")) * 300 / 3600 for flow in flows[:12]) == pytest.approx(125)
    assert sum(float(flow.get("vehsPerHour")) * 300 / 3600 for flow in flows[12:]) == pytest.approx(7)
    # The log has one row per piece; an edge is short in a counted interval, not in a piece.
    rows = "".join(
        f'<interval begin="{begin}" end="{end}" id="cal_a" nVehContrib="{vehicles if begin < 3600 else 0}" removed="0" '
        f'inserted="{vehicles if begin < 3600 else 0}" cleared="0" flow="0" aspiredFlow="{vehicles * 12}"/>'
        for first, last, count in ((0, 3600, 125), (3600, 7200, 7)) for begin, end, vehicles in flow_pieces(first, last, count))
    (tmp_path / "log.xml").write_text(f"<calibratorstats>{rows}</calibratorstats>", encoding="utf-8")
    (row,) = calibrator_shortfall(tmp_path / "log.xml", constraints)
    assert (row["counted"], row["passed"], row["not_inserted"], row["intervals_below_90_percent"]) == (132, 125, 7, 1)


@needs_sumo
def test_programs_with_phases_that_serve_no_link_are_planned_again_for_the_network_of_the_run(tmp_path: Path) -> None:
    nodes = {"w": (8.5200, 47.37), "j": (8.5333, 47.37), "e": (8.5466, 47.37), "s": (8.5333, 47.365), "n": (8.5333, 47.375)}
    (tmp_path / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{lon}" y="{lat}" type="{"traffic_light" if name == "j" else "priority"}"/>'
        for name, (lon, lat) in nodes.items()) + "</nodes>", encoding="utf-8")
    (tmp_path / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}_{b}" from="{a}" to="{b}" numLanes="1" speed="13.9"/>'
        for a, b in (("w", "j"), ("j", "e"), ("s", "j"), ("j", "n"))) + "</edges>", encoding="utf-8")
    built = tmp_path / "built.net.xml"
    subprocess.run(["netconvert", "--node-files", str(tmp_path / "n.nod.xml"), "--edge-files", str(tmp_path / "e.edg.xml"),
                    "--proj.utm", "--no-turnarounds", "--output-file", str(built)], check=True, capture_output=True)
    # As after a layer cut: the program keeps the green of an approach the network no longer has, red for every link.
    net = tmp_path / "cut.net.xml"
    text = built.read_text(encoding="utf-8")
    links = len(ET.parse(built).getroot().find("tlLogic/phase").get("state"))
    net.write_text(text.replace("</tlLogic>", f'<phase duration="30" state="{"r" * links}"/></tlLogic>', 1), encoding="utf-8")
    detectors = _write(tmp_path / "detectors.csv", ["detector_id", "edge_id"], [["approach", "w_j"]])
    counts = _write(tmp_path / "counts.csv", ["detector_id", "begin", "end", "count"],
                    [["approach", 900 * number, 900 * number + 900, 60] for number in range(2)])
    before = net.read_bytes()
    # Six seconds of red for everybody clear a wide junction; they are no phase of an approach that is gone.
    wide = tmp_path / "wide.net.xml"
    wide.write_text(text.replace("</tlLogic>", f'<phase duration="6" state="{"r" * links}"/></tlLogic>', 1), encoding="utf-8")
    assert served_programs(wide, tmp_path / "wide.add.xml")["file"] is None

    def cycle(net_file: Path) -> float:
        return sum(float(phase.get("duration")) for phase in ET.parse(net_file).getroot().find("tlLogic"))

    report = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "twin",
                               completion_seconds=300, fit_method="calibrators")
    assert report["status"] == "measured", report
    replan = report["stages"]["signal_replan"]
    assert (replan["status"], replan["programs_with_unserved_phases"], replan["controllers"]) == ("measured", 1, 1)
    copy = Path(report["artifacts"]["network"])
    assert copy == tmp_path / "twin" / "network.net.xml" and cycle(copy) == cycle(net) - 30
    assert f'<net-file value="{copy}"/>' in Path(report["artifacts"]["sumo_config"]).read_text(encoding="utf-8")
    assert net.read_bytes() == before and report["inputs_unchanged"]
    assert report["inputs"]["net_file"]["path"] == str(net)
    # Asked to shorten instead, the run keeps the network and holds the phase at 5 s in a program file.
    short = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "short",
                              completion_seconds=300, fit_method="calibrators", supply={"unserved_phases": "shorten"})
    assert "signal_replan" not in short["stages"] and "network" not in short["artifacts"]
    assert short["stages"]["supply"]["programs_without_unserved_phases"] == 1
    # A network whose programs serve their links is left alone.
    clean = run_detector_twin(net_file=built, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "clean",
                              completion_seconds=300, fit_method="calibrators")
    assert clean["stages"]["signal_replan"]["status"] == "no_effect" and "network" not in clean["artifacts"]
    assert f'<net-file value="{built}"/>' in Path(clean["artifacts"]["sumo_config"]).read_text(encoding="utf-8")
    # The programs keep their type: a fixed-time signal does not become an actuated one.
    for kind in ("static", "actuated"):
        typed = tmp_path / f"{kind}.net.xml"
        typed.write_text(re.sub(r'(<tlLogic [^>]*type=")[^"]*', rf"\g<1>{kind}", net.read_text(encoding="utf-8")), encoding="utf-8")
        planned = replanned_network(typed, tmp_path / f"{kind}-planned.net.xml")
        assert planned["status"] == "measured"
        assert [logic.get("type") for logic in ET.parse(planned["file"]).getroot().iter("tlLogic")] == [kind]
    # A build for cars alone ends with this step; layers that share the signals of one network keep them.
    for layers, file, status in ((["vehicle"], net, "measured"), (["vehicle"], built, "no_effect"),
                                 (["vehicle", "pedestrian"], net, "not_applicable")):
        build = SimpleNamespace(build_kwargs={"netconvert_profile": "multimodal"}, requested_network_layers=layers,
                                net_file=file, output_dir=tmp_path / f"build-{status}", prefix="b", timeout_seconds=300.0)
        _plan_signals(build)
        assert build.signal_plan["status"] == status and (build.net_file == file) == (status == "not_applicable")
        program = ET.parse(build.net_file).getroot().find("tlLogic")
        assert sum(float(phase.get("duration")) for phase in program.iter("phase")) == cycle(net if status == "not_applicable" else built)
        # Without it a lane that also turns with give-way green has no loop that counts.
        assert (program.find("param[@key='jam-threshold']") is not None) == (status != "not_applicable" and program.get("type") == "actuated")
    with pytest.raises(ValueError, match="replan, shorten, skip or keep"):
        run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "wrong",
                          supply={"unserved_phases": "drop"})


@needs_sumo
def test_whole_trips_give_labelled_volumes_at_sections_that_were_held_out(net: Path, tmp_path: Path) -> None:
    detectors = _write(tmp_path / "detectors.csv", ["detector_id", "edge_id", "lane_index"],
                       [["first", "w_m1", ""], ["side", "n_m1", ""], ["right", "m1_m2", "0"], ["left", "m1_m2", "1"]])
    rows = [[name, begin, begin + 900, count + begin // 900 % 3]
            for name, count in (("first", 90), ("side", 30), ("right", 60), ("left", 50)) for begin in range(0, 7200, 900)]
    counts = _write(tmp_path / "counts.csv", ["detector_id", "begin", "end", "count"], rows)
    before = {path: path.read_bytes() for path in (net, detectors, counts)}

    report = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "twin",
                               completion_seconds=600, fit_method="whole_trips", holdout_detectors=["right", "left"])

    assert report["status"] == "measured", report
    assert all(path.read_bytes() == content for path, content in before.items()) and report["inputs_unchanged"]
    assert report["label"] == "volumes, not queues or travel times" == report["stages"]["report"]["label"]
    stages = report["stages"]
    assert (stages["supply"]["model"], stages["supply"]["junction_control"]) == ("mesoscopic", "limited")
    # Every vehicle comes from the fit, and nothing is inserted at a counter.
    assert stages["run"]["vehicles"]["inserted"] == stages["fit"]["vehicles"] and "calibrators" not in stages["run"]
    assert not any("did not carry" in text for text in report["warnings"])
    assert stages["comparison"]["scorecards"]["fit"]["per_interval"]["WAPE"] < 0.1
    # The two lanes that were held out are one section; the model has no lanes, so it is read as an edge.
    closeness = stages["report"]["closeness"]
    assert (closeness["sections"], closeness["section_hours"]) == (1, 2)
    flows = {(row["edge_id"], int(row["begin"])): int(row["vehicles"])
             for row in csv.DictReader(Path(report["artifacts"]["edge_flows"]).open(encoding="utf-8"))}
    simulated, counted = sum(flows["m1_m2", at] for at in range(0, 7200, 900)), sum(row[3] for row in rows if row[0] in {"right", "left"})
    assert closeness["twin"]["bias_percent"]["mean"] == pytest.approx(100 * (simulated - counted) / counted, abs=0.1)
    assert "holdout" not in stages["comparison"]["scorecards"]
    assert "from_the_first_counted_section" in closeness["demand_and_supply"]
    # The same trips with full junctions and signals, and with a choice of way.
    micro = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "micro", completion_seconds=600,
                              fit_method="whole_trips", supply={"whole_trips_model": "microscopic", "reroute_period_s": 300})
    assert micro["status"] == "measured" and micro["label"] == "whole trips in the microscopic model", micro
    assert (micro["stages"]["supply"]["model"], micro["stages"]["supply"]["junction_control"]) == ("microscopic", "full")
    assert micro["stages"]["supply"]["roads_for_destination_traffic"]["reason"] == "no_road_for_destination_traffic_only"
    assert micro["stages"]["run"]["vehicles"]["inserted"] == micro["stages"]["fit"]["vehicles"]
    with pytest.raises(ValueError, match="whole_trips takes neither"):
        run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "t2",
                          fit_method="whole_trips", supply={"mesoscopic": True})


def test_a_detector_without_counts_does_not_take_the_edge_from_one_that_counts() -> None:
    def whole(name: str) -> MappedDetector:
        return MappedDetector(name, "a", (0, 1), 5.0, True, "active", "")

    def lane(index: int) -> MappedDetector:
        return MappedDetector(f"lane{index}", "a", (index,), 5.0, False, "active", "")

    lanes = {"a": {0, 1}}
    constraints, roles = edge_constraints([whole("a_dead"), whole("b_live")], {("b_live", 0, 900): 7}, passenger_lanes=lanes)
    assert constraints == {(0, 900, "a"): 7} and roles == {"a_dead": "compare_only", "b_live": "fit"}
    constraints, roles = edge_constraints([whole("a_dead"), lane(0), lane(1)],
                                          {("lane0", 0, 900): 4, ("lane1", 0, 900): 5}, passenger_lanes=lanes)
    assert constraints == {(0, 900, "a"): 9} and roles["a_dead"] == "compare_only"
    # One lane alone does not count the road, so the detector over all lanes keeps its place.
    constraints, roles = edge_constraints([whole("a_dead"), lane(0)], {("lane0", 0, 900): 4}, passenger_lanes=lanes)
    assert constraints == {} and roles == {"a_dead": "fit", "lane0": "compare_only"}


@needs_sumo
def test_a_twin_whose_sumo_never_answered_says_so_and_not_that_counts_are_missing(net: Path, tmp_path: Path, monkeypatch) -> None:
    from astra_sumo.core import detector_demand_replay
    from astra_sumo.core.command_runner import CommandResult

    def refused(command, *, cwd, timeout_seconds):
        (cwd / "stall-monitor.json").write_text(json.dumps(
            {"status": "failed", "start_failure": "no_connection_to_sumo", "error": "FatalTraCIError: Could not connect in 9 tries",
             "stop": None}), encoding="utf-8")
        return CommandResult(command=command, cwd=str(cwd), status="fail", returncode=1)

    monkeypatch.setattr(detector_demand_replay, "run_command", refused)
    detectors = _write(tmp_path / "detectors.csv", ["detector_id", "edge_id"], [["first", "w_m1"], ["last", "m2_e"]])
    counts = _write(tmp_path / "counts.csv", ["detector_id", "begin", "end", "count"], [["first", 0, 300, 20], ["last", 0, 300, 15]])
    report = run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / "twin", completion_seconds=600)
    assert (report["status"], report["reason"]) == ("blocked", "no_connection_to_sumo")
    assert any("Could not connect in 9 tries" in error for error in report["stages"]["run"]["errors"])


@needs_sumo
def test_a_rotation_keeps_the_sections_of_one_counter_together(net: Path, tmp_path: Path) -> None:
    detectors = _write(tmp_path / "detectors.csv", ["detector_id", "edge_id"], [["first", "w_m1"], ["middle", "m1_m2"], ["side", "n_m1"], ["last", "m2_e"]])
    # The city writes one count on the main road and on the side road.
    rows = [[name, 900 * number, 900 * number + 900, 20 + number + extra] for name, extra in (("first", 0), ("middle", 9), ("side", 0), ("last", 5)) for number in range(8)]
    counts = _write(tmp_path / "counts.csv", ["detector_id", "begin", "end", "count"], rows)
    held = [set(run_detector_twin(net_file=net, detectors_csv=detectors, counts_csv=counts, output_dir=tmp_path / f"fold{fold}", completion_seconds=300,
                                  fit_method="whole_trips", holdout_rotation={"folds": 2, "fold": fold})["settings"]["holdout_detectors"]) for fold in (1, 2)]
    assert {"first", "side"} <= held[0] or {"first", "side"} <= held[1]
    assert held[0] | held[1] == {"first", "middle", "side", "last"} and not held[0] & held[1]
