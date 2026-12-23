from __future__ import annotations

import csv
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

import pytest
import sumolib

from astra_sumo.core import detector_twin
from astra_sumo.core.twin_report import (
    _closeness,
    _difference,
    comparable_days,
    corridor_groups,
    gridlock,
    load_run,
    report_text,
    rotation_fold,
    same_counter,
    twin_report,
)
from astra_sumo.tools.digital_twin_tools import sumo_twin_report

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
HOURS = 6


@pytest.fixture(scope="module")
def net(tmp_path_factory) -> Path:
    """An eastbound main road a-b-c-d-e that is cut at c without a side road, with a side road at b and d, its other
    direction, and a street far away from it."""
    folder = tmp_path_factory.mktemp("report-net")
    nodes = {"a": (0, 0), "b": (300, 0), "c": (600, 0), "d": (900, 0), "e": (1200, 0), "bn": (300, 300), "dn": (900, 300),
             "x": (0, 5000), "y": (300, 5000), "z": (600, 5000), "yn": (300, 5300)}
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{x}" y="{y}"/>' for name, (x, y) in nodes.items()) + "</nodes>", encoding="utf-8")
    edges = [("a", "b", 2, "primary"), ("b", "c", 2, "primary"), ("c", "d", 2, "primary"), ("d", "e", 2, "primary"),
             ("b", "a", 2, "primary"), ("c", "b", 2, "primary"), ("d", "c", 2, "primary"), ("e", "d", 2, "primary"),
             ("bn", "b", 1, "residential"), ("b", "bn", 1, "residential"), ("dn", "d", 1, "residential"),
             ("d", "dn", 1, "residential"), ("x", "y", 1, "residential"), ("y", "z", 1, "residential"),
             ("yn", "y", 1, "residential"), ("y", "yn", 1, "residential")]
    (folder / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}{b}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.9" type="highway.{kind}"/>'
        for a, b, lanes, kind in edges) + "</edges>", encoding="utf-8")
    target = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--no-turnarounds", "--output-file", str(target)], check=True, capture_output=True)
    return target


def _table(path: Path, header: list[str], rows: list[list[object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows([header, *rows])
    return path


def _summary(path: Path, standing: set[int], hours: int = HOURS) -> Path:
    """Quarter hours of a run; in the ``standing`` ones 80 of 100 vehicles stand and the rest crawl."""
    steps = "".join(f'<step time="{900 * number}" running="100" halting="{80 if number in standing else 20}" '
                    f'meanSpeed="{1.0 if number in standing else 10.0}"/>' for number in range(4 * hours + 1))
    path.write_text(f"<summary>{steps}</summary>", encoding="utf-8")
    return path


def _run(folder: Path, net: Path, detectors: dict[str, tuple[str, str, str]], observed: dict[str, float],
         simulated: dict[str, float], *, standing: set[int] = frozenset(), missing: set[tuple[str, int]] = frozenset(),
         calibrators: list[dict[str, object]] | None = None, demand: str = "<routes/>", log: str = "",
         onward: str = "", settings: dict[str, object] | None = None, warmup: int = 0) -> Path:
    """The files of a finished run: ``detectors`` are id -> (edge, lanes, role) and count the same every quarter hour,
    with one vehicle more in every second one so that a series is not a constant."""
    run = folder / "run"
    run.mkdir(parents=True)
    times = range(0, HOURS * 3600, 900)
    _table(folder / "map.csv", ["detector_id", "edge_id", "lane_indices", "mapping_status"],
           [[name, edge, lanes, "active"] for name, (edge, lanes, _role) in detectors.items()])
    wave = {at: number % 2 for number, at in enumerate(times)}
    _table(folder / "expected.csv", ["detector_id", "edge_id", "begin", "end", "expected_total", "role"],
           [[name, edge, at, at + 900, int(observed[name]) + wave[at], role]
            for name, (edge, _lanes, role) in detectors.items() for at in times if (name, at) not in missing])
    _table(run / "comparison.csv", ["detector_id", "begin", "measured_nVehContrib"],
           [[name, at + warmup, simulated[name]] for name in detectors for at in times if (name, at) not in missing])
    _summary(run / "summary.xml", set(standing))
    (run / "calibrators.add.xml").write_text(f"<additional>{onward}</additional>", encoding="utf-8")
    (run / "demand.rou.xml").write_text(demand, encoding="utf-8")
    (run / "sumo.log").write_text(log, encoding="utf-8")
    stage: dict[str, object] = {"vehicles": {"inserted": 1000}, "teleports": 5, "collisions": 1}
    if calibrators is not None:
        stage["calibrators"] = {"counted": 1000, "not_inserted": 20, "edges": calibrators,
                                "inserted": sum(row["inserted"] for row in calibrators)}
    (folder / "twin.manifest.json").write_text(json.dumps({
        "status": "measured", "settings": settings or {}, "inputs": {"net_file": {"path": str(net)}},
        "window": {"begin": 0, "end": HOURS * 3600, "interval": 900, "warmup_s": warmup},
        "stages": {"run": stage, "fit": {}},
        "artifacts": {"detector_mapping": str(folder / "map.csv"), "expected_counts": str(folder / "expected.csv"),
                      "comparison": str(run / "comparison.csv"), "sumo_config": str(run / "twin.sumocfg"),
                      "calibrators": str(run / "calibrators.add.xml")}}), encoding="utf-8")
    return folder


STATION = {"station": ("ab", "0 1", "fit")}


@pytest.mark.parametrize("method", ["calibrators", "whole_trips"])
def test_vehicle_km_compare_only_roads_with_a_volume(net: Path, tmp_path: Path, method: str) -> None:
    detectors = {"held": ("ab", "0 1", "holdout"), "first": ("bc", "0 1", "fit"), "last": ("de", "0 1", "fit")}
    counts = {"held": 10, "first": 20, "last": 30}
    folder = _run(tmp_path / method, net, detectors, counts, counts, settings={"fit_method": method})
    run = load_run(folder)
    run.end = run.manifest["window"]["end"] = 86400
    fit = folder / "fit"
    fit.mkdir()
    (fit / "sampled-1.rou.xml").write_text(
        '<routes><route id="through" edges="ab bc cd de"/><vehicle depart="0" route="through"/>'
        '<vehicle depart="1" route="through"/><vehicle depart="86400" route="through"/></routes>')
    (fit / "sampled-2.rou.xml").write_text(
        '<routes><vehicle depart="2"><route edges="ab bbn"/></vehicle></routes>')
    flows = "road-flows.xml" if method == "calibrators" else "edge-flows.xml"
    (folder / "run" / flows).write_text(
        '<data><interval begin="0" end="86400"><edge id="ab" entered="2" departed="8"/>'
        '<edge id="bc" entered="3" departed="1"/><edge id="bbn" entered="9" departed="0"/>'
        '</interval><interval begin="86400" end="87300"><edge id="ab" entered="5" departed="5"/></interval></data>')
    _table(folder / "road-volumes.csv", ["edge_id", "source", "vehicles_per_day"],
           [["ab", "model", 10], ["bc", "unknown", ""], ["cd", "counted on the day", 0], ["de", "road class", 700], ["bbn", "model", 500]])

    km = twin_report([run])["headline"]["vehicle_km"]

    ab, bc, cd, de = (run.net.getEdge(edge).getLength() / 1000 for edge in ("ab", "bc", "cd", "de"))
    fitted = 3 * ab + 2 * (bc + cd + de)
    drivable = fitted if method == "whole_trips" else 2 * (bc + cd + de)
    assert km["fitted"]["mean"] == pytest.approx(fitted, abs=0.0001)
    assert km["drivable"]["mean"] == pytest.approx(drivable, abs=0.0001)
    assert km["drivable_share"]["mean"] == pytest.approx(drivable / fitted, abs=0.0001)
    assert km["driven"]["mean"] == pytest.approx(10 * ab + 4 * bc, abs=0.0001)
    assert km["covered_road_km"]["mean"] == pytest.approx(ab + cd, abs=0.0001)
    assert km["volume_table"]["mean"] == pytest.approx(10 * ab, abs=0.0001)
    assert km["driven_on_covered_roads"]["mean"] == pytest.approx(10 * ab, abs=0.0001)
    assert km["driven_share_of_table"]["mean"] == pytest.approx(1, abs=0.0001)


def test_vehicle_km_keep_missing_or_partial_evidence_unknown(net: Path, tmp_path: Path) -> None:
    folder = _run(tmp_path / "short", net, STATION, {"station": 10}, {"station": 10}, settings={"fit_method": "whole_trips"})
    run = load_run(folder)
    (folder / "run/edge-flows.add.xml").write_text('<additional><edgeData edges="ab"/></additional>')
    (folder / "run/edge-flows.xml").write_text(
        '<data><interval begin="0" end="21600"><edge id="ab" entered="3" departed="0"/></interval></data>')
    km = twin_report([run])["headline"]["vehicle_km"]
    for key in ("fitted", "drivable", "driven", "volume_table", "driven_on_covered_roads"):
        assert km[key]["value"] == "unknown" and km[key]["reason"]


def test_vehicle_km_use_the_common_window_and_count_starts_on_side_roads(net: Path, tmp_path: Path) -> None:
    runs = []
    for seed in (1, 2):
        folder = _run(tmp_path / str(seed), net, {"side": ("bnb", "0", "fit")}, {"side": 10}, {"side": 10},
                      settings={"fit_method": "calibrators", "seed": seed})
        (folder / "fit").mkdir()
        (folder / "fit/sampled-1.rou.xml").write_text(
            '<routes><vehicle depart="10"><route edges="bnb bc cd"/></vehicle>'
            '<vehicle depart="3600"><route edges="bnb bc cd"/></vehicle></routes>')
        (folder / "run/road-flows.xml").write_text(
            f'<data><interval begin="0" end="3600"><edge id="bc" entered="{seed}" departed="0"/></interval>'
            '<interval begin="3600" end="7200"><edge id="bc" entered="9" departed="0"/></interval></data>')
        runs.append(load_run(folder))
    runs[1].end = 3600
    km = twin_report(runs)["headline"]["vehicle_km"]
    length = sum(runs[0].net.getEdge(edge).getLength() for edge in ("bc", "cd")) / 1000
    assert km["drivable"] == km["fitted"]
    assert km["fitted"]["mean"] == pytest.approx(length, abs=0.0001)
    bc = runs[0].net.getEdge("bc").getLength() / 1000
    assert [km["driven"][key] for key in ("mean", "min", "max")] == pytest.approx([1.5 * bc, bc, 2 * bc], abs=0.0001)
    assert km["volume_table"]["value"] == "unknown"


def test_a_section_on_the_road_of_an_input_is_no_evidence_downstream_or_upstream(net: Path, tmp_path: Path) -> None:
    # bc and cd are one road (nothing joins at c): with an input on either, the other shows the same vehicles.
    for number, (given, held) in enumerate((("bc", "cd"), ("cd", "bc"))):
        run = load_run(_run(tmp_path / str(number), net, {"in": (given, "0 1", "fit"), "out": (held, "0 1", "holdout"),
                                                         "far": ("xy", "0", "holdout")},
                            {"in": 40, "out": 44, "far": 10}, {"in": 40, "out": 44, "far": 5}))
        assert run.sections == {frozenset({"far"}): "xy"} and run.screened_out == {"on_the_road_of_an_input": 1}


def test_a_section_that_repeats_an_input_series_or_misses_a_lane_is_left_out(net: Path, tmp_path: Path) -> None:
    detectors = {**STATION, "again": ("xy", "0", "holdout"), "right": ("de", "0", "holdout"),
                 "r": ("ed", "0", "holdout"), "l": ("ed", "1", "holdout")}
    run = load_run(_run(tmp_path / "run", net, detectors, {"station": 40, "again": 40, "right": 9, "r": 12, "l": 14},
                        dict.fromkeys(detectors, 10)))
    # The two lanes of ed are one section, counted lane by lane.
    assert run.sections == {frozenset({"r", "l"}): "ed"}
    assert run.screened_out == {"the_same_series_as_an_input": 1, "not_every_car_lane_counted": 1}


def test_error_references_and_index_share_sections_and_hours(net: Path, tmp_path: Path) -> None:
    detectors = {**STATION, "held": ("ed", "0 1", "holdout")}
    # One quarter hour of the second hour was not measured: the hour is unknown, not lower.
    run = load_run(_run(tmp_path / "run", net, detectors, {"station": 100, "held": 80}, {"station": 100, "held": 40},
                        missing={("held", 4500)}))
    times = range(0, HOURS * 3600, 900)
    other = _table(tmp_path / "other.csv", ["detector_id", "begin", "end", "count"],
                   [["held", at, at + 900, 90] for at in times if at < 5 * 3600])

    closeness = twin_report([run], repeat_counts=[other])["closeness"]

    assert closeness["section_hours"] == 4  # six, without the unknown hour and the one the other day lacks
    # 322 counted an hour: the twin has 160, the other day 360, the guess is the station's 402 on as many lanes.
    assert closeness["twin"]["WAPE_percent"]["mean"] == pytest.approx(100 * 162 / 322, abs=0.05)
    assert closeness["twin"]["bias_percent"]["mean"] < 0 < closeness["another_real_day"]["bias_percent"]
    assert closeness["guess_without_simulation"]["all_inputs"]["WAPE_percent"] == pytest.approx(100 * 80 / 322, abs=0.05)
    # Worse than the guess by more than the guess is worse than a real day: below zero and not clipped.
    assert closeness["closeness_index"]["all_inputs"]["value"] == pytest.approx((80 - 162) / (80 - 38), abs=0.002)
    assert closeness["closeness_index"]["all_inputs"]["95_percent_interval"]["reason"] == "fewer_than_10_independent_groups"


def test_what_the_data_cannot_give_is_unknown_with_a_reason(net: Path, tmp_path: Path) -> None:
    run = load_run(_run(tmp_path / "a", net, {**STATION, "held": ("ed", "0 1", "holdout")},
                        {"station": 100, "held": 80}, {"station": 100, "held": 40}))
    report = twin_report([run])
    assert report["headline"]["hourly_flow_WAPE_percent"]["another_real_day"] == {
        "value": "unknown", "reason": "no_counts_of_another_day"}
    assert report["closeness"]["closeness_index"]["road_class"]["value"] == "unknown"
    assert report["headline"]["self_driven_share"] == {"value": "unknown", "reason": "no_calibrators"}

    fitted_only = twin_report([load_run(_run(tmp_path / "b", net, STATION, {"station": 100}, {"station": 100}))])
    assert fitted_only["headline"]["hourly_flow_WAPE_percent"] == {"value": "unknown", "reason": "no_sensor_was_held_out"}


def test_a_vehicle_counts_once_and_a_start_by_the_demand_file_is_no_arrival(net: Path, tmp_path: Path) -> None:
    rows = [{"edge_id": "ab", "passed": 500, "inserted": 500, "removed": 0},
            {"edge_id": "de", "passed": 380, "inserted": 100, "removed": 20}]
    demand = ('<routes><routeDistribution id="on"><route edges="de" probability="1"/></routeDistribution>'
              '<vehicle id="1" depart="0" route="on"/><vehicle id="2" depart="1"><route edges="de"/></vehicle></routes>')
    run = _run(tmp_path / "run", net, {**STATION, "end": ("de", "0 1", "fit")}, {"station": 100, "end": 90},
               {"station": 100, "end": 90}, calibrators=rows, demand=demand,
               onward='<routeDistribution id="o"><route edges="ab bc cd de" probability="1"/></routeDistribution>',
               log="Warning: Vehicle 'v' ends teleporting on edge 'de', time=10.00.\n")

    report = twin_report([load_run(run)])

    # Only de is interior: nothing is sent to ab. 400 came to de; 100 inserted, 2 started, 20 removed, 1 set down.
    driven = report["calibrators"]["self_driven"][0]
    assert (driven["interior_sections"], driven["vehicles"], driven["started_by_the_demand_file"]) == (1, 400, 2)
    assert driven["self_driven_share"] == pytest.approx(1 - 123 / 400)
    assert report["health"][0]["teleports_per_10000_trips"] == 50 and report["health"][0]["blocked_share"] == 0.02


def test_gridlock_is_an_hour_of_standing_and_ends_the_hours_that_count(net: Path, tmp_path: Path) -> None:
    short = gridlock(_summary(tmp_path / "short.xml", {8, 9, 10}), begin=0, end=HOURS * 3600)
    assert (short["gridlock"], short["longest_standing_quarter_hours"]) == (False, 3)

    detectors = {**STATION, "held": ("ed", "0 1", "holdout")}
    counts = {"station": 100, "held": 80}
    free = load_run(_run(tmp_path / "free", net, detectors, counts, counts))
    jammed = load_run(_run(tmp_path / "jam", net, detectors, counts, counts, standing=set(range(18, 25))))
    alone, compared = twin_report([free]), twin_report([free], baseline=[jammed])

    assert alone["closeness"]["section_hours"] == HOURS
    # The variant that stands from 04:30 on leaves four hours, for both sides.
    assert (compared["closeness"]["section_hours"], compared["against_baseline"]["section_hours"]) == (4, 4)
    assert compared["against_baseline"]["baseline_health"][0]["gridlock"]["onset"] == "04:30"
    assert gridlock(_summary(tmp_path / "noon.xml", set()), begin=43200, end=46800)["value"] == "unknown"


def test_a_rotation_leaves_out_whole_corridors_and_is_read_as_one_twin(net: Path, tmp_path: Path) -> None:
    groups = corridor_groups(sumolib.net.readNet(str(net)), ["ab", "de", "ed", "xy", "yny", "dnd"])
    assert ["ab", "de", "ed"] in groups and ["xy"] in groups  # the way straight on and the other direction
    folds = [rotation_fold(groups, folds=2, fold=number) for number in (1, 2)]
    assert sorted(folds[0] + folds[1]) == sorted(edge for group in groups for edge in group)
    assert any({"ab", "de", "ed"} <= set(fold) for fold in folds)
    with pytest.raises(ValueError, match="too few sections"):
        rotation_fold(groups, folds=4, fold=1)

    counts = {"east": 100, "street": 20}
    first = load_run(_run(tmp_path / "1", net, {"east": ("ab", "0 1", "fit"), "street": ("xy", "0", "holdout")},
                          counts, {"east": 100, "street": 10}))
    second = load_run(_run(tmp_path / "2", net, {"east": ("ab", "0 1", "holdout"), "street": ("xy", "0", "fit")},
                           counts, {"east": 50, "street": 20}))
    report = twin_report([first, second])
    assert (report["rotation"]["folds"], report["closeness"]["sections"]) == (2, 2)
    # Each section is scored in the run that did not see it.
    assert report["closeness"]["twin"]["WAPE_percent"]["mean"] == pytest.approx(100 * (402 - 200 + 82 - 40) / 484, abs=0.1)
    assert "understates" in report["closeness"]["note"]


def test_the_command_writes_the_report_once_and_names_what_is_wrong(net: Path, tmp_path: Path) -> None:
    run = _run(tmp_path / "run", net, {**STATION, "held": ("ed", "0 1", "holdout")}, {"station": 100, "held": 80},
               {"station": 100, "held": 40})
    report = sumo_twin_report([str(run)], str(tmp_path / "out"))
    assert report["status"] == "measured" and json.loads(Path(report["artifacts"]["report"]).read_text(encoding="utf-8")) == report
    assert "unknown (no_counts_of_another_day)" in Path(report["artifacts"]["text"]).read_text(encoding="utf-8")
    assert sumo_twin_report([str(run)], str(tmp_path / "out"))["status"] == "blocked"
    assert sumo_twin_report([str(tmp_path)], str(tmp_path / "new"))["status"] == "blocked"


def test_a_chain_of_counters_is_cut_before_it_fills_a_fold(net: Path) -> None:
    read = sumolib.net.readNet(str(net))
    groups = corridor_groups(read, ["ab", "de", "ed", "xy", "yny", "dnd"], max_size=2)
    # The two directions stay together; the counter further along the road is a group of its own.
    assert ["de", "ed"] in groups and ["ab"] in groups


def test_an_unfinished_or_uneven_rotation_is_not_read_as_a_whole_one(net: Path, tmp_path: Path) -> None:
    detectors, counts = {**STATION, "held": ("ed", "0 1", "holdout")}, {"station": 100, "held": 80}

    def run(name: str, fold: int, seed: int, held: dict = detectors):
        return load_run(_run(tmp_path / name, net, held, counts, counts,
                             settings={"seed": seed, "holdout_rotation": {"folds": 3, "fold": fold}}))

    alone = twin_report([run("1", 1, 1)])
    assert alone["rotation"]["missing_folds"] == [2, 3] and "[2, 3] of 3 are missing" in alone["closeness"]["note"]
    other = {"station": ("ab", "0 1", "holdout"), "held": ("ed", "0 1", "fit")}
    with pytest.raises(ValueError, match="same number of runs"):
        twin_report([run("2", 1, 1), run("3", 1, 2), run("4", 2, 1, other)])
    with pytest.raises(ValueError, match="same seeds"):
        twin_report([run("5", 1, 1)], baseline=[run("6", 1, 2)])
    twice = run("7", 1, 1)
    with pytest.raises(ValueError, match="named twice"):
        twin_report([twice, twice])


def test_an_unknown_gridlock_is_said_and_the_onset_is_on_the_clock_of_the_counts(net: Path, tmp_path: Path) -> None:
    detectors, counts = {**STATION, "held": ("ed", "0 1", "holdout")}, {"station": 100, "held": 80}
    unseen = _run(tmp_path / "a", net, detectors, counts, counts)
    (unseen / "run" / "summary.xml").unlink()
    assert "not checked for gridlock" in twin_report([load_run(unseen)])["headline"]["hourly_flow_WAPE_percent"]["hours"]

    # The run's clock is a quarter hour ahead: standing from its 04:15 on is 04:00 for the counts.
    ahead = load_run(_run(tmp_path / "b", net, detectors, counts, counts, standing=set(range(17, 25)), warmup=900))
    report = twin_report([ahead])
    assert (report["headline"]["gridlock"]["onsets"], report["closeness"]["section_hours"]) == (["04:00"], 4)


def test_variants_are_compared_at_sections_interior_in_both(net: Path, tmp_path: Path) -> None:
    detectors = {**STATION, "end": ("de", "0 1", "fit"), "held": ("ed", "0 1", "holdout")}
    counts = {"station": 100, "end": 90, "held": 80}

    def run(name: str, routes: str, inserted: int, passed: int = 400):
        rows = [{"edge_id": "ab", "passed": 500, "inserted": 500, "removed": 0},
                {"edge_id": "de", "passed": passed, "inserted": inserted, "removed": 0}]
        return load_run(_run(tmp_path / name, net, detectors, counts, counts, calibrators=rows, onward=routes))

    one = '<route edges="ab bc cd de"/>'
    report = twin_report([run("a", one + '<route edges="de ab"/>', 100)], baseline=[run("b", one, 200)])
    share = report["against_baseline"]["self_driven_share"]
    assert (share["sections"], share["report"]["mean"], share["baseline"]["mean"]) == ([1], 0.75, 0.5)
    # Nobody came to the only common section: there is no share, and the report still stands.
    empty = twin_report([run("c", one, 0, 0)], baseline=[run("d", one, 0, 0)])
    assert empty["against_baseline"]["self_driven_share"]["value"] == "unknown"


def test_a_rotation_is_compared_fold_by_fold_in_any_order(net: Path, tmp_path: Path) -> None:
    onward = '<route edges="ab bc cd de"/><route edges="de ed dc cb ba"/>'
    counts = {"ab": 100, "de": 90, "ed": 80}

    def fold(name: str, number: int, held: str, inserted: int):
        detectors = {edge: (edge, "0 1", "holdout" if edge == held else "fit") for edge in counts}
        rows = [{"edge_id": edge, "passed": 400, "inserted": inserted, "removed": 0} for edge in counts if edge != held]
        return load_run(_run(tmp_path / name, net, detectors, counts, counts, calibrators=rows, onward=onward,
                             settings={"seed": 1, "holdout_rotation": {"folds": 2, "fold": number}}))

    new = [fold("n1", 1, "de", 100), fold("n2", 2, "ed", 100)]
    old = [fold("o2", 2, "ed", 200), fold("o1", 1, "de", 200)]
    report = twin_report(new, baseline=old)

    # Interior are ed in the first fold and de in the second: no section is interior in both folds.
    share = report["against_baseline"]["self_driven_share"]
    assert (share["pairs"], share["sections"], share["report"]["mean"], share["baseline"]["mean"]) == (2, [1, 1], 0.75, 0.5)
    # de lies straight on from the input ab; both directions of the road are otherwise free of an input straight on.
    assert report["rotation"]["of_them_with_an_input_on_the_straight_way_within_1500_m"] == [1, 0]
    assert "1 of the 2 sections" in report["closeness"]["note"]


@pytest.mark.parametrize(("settings", "expected"), [({"zero_counts": ["held"]}, ["held"]), ({"zero_counts": "check"}, "check"), ({}, "trust")])
def test_the_repeat_day_reads_its_zeros_as_the_run_did(net: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       settings: dict[str, object], expected: object) -> None:
    detectors = {**STATION, "held": ("ed", "0 1", "holdout")}
    run = load_run(_run(tmp_path / "run", net, detectors, {"station": 100, "held": 80}, {"station": 100, "held": 40},
                        settings=settings))
    other = _table(tmp_path / "other.csv", ["detector_id", "begin", "end", "count"],
                   [["held", at, at + 900, 90] for at in range(0, HOURS * 3600, 900)])
    seen, original = [], detector_twin.read_counts
    monkeypatch.setattr(detector_twin, "read_counts",
                        lambda path, **options: seen.append(options["zero_counts"]) or original(path, **options))

    twin_report([run], repeat_counts=[other])

    assert seen == [expected]  # a run made before the setting existed kept every zero


def test_a_queue_outside_the_network_longer_than_the_traffic_in_it_is_gridlock(tmp_path: Path) -> None:
    def summary(name: str, held_back: set[int]) -> Path:
        steps = "".join(f'<step time="{900 * number}" running="100" halting="10" meanSpeed="9.0" '
                        f'waiting="{400 if number in held_back else 60}"/>' for number in range(4 * HOURS + 1))
        (tmp_path / name).write_text(f"<summary>{steps}</summary>", encoding="utf-8")
        return tmp_path / name

    jammed = gridlock(summary("a.xml", set(range(12, 20))), begin=0, end=HOURS * 3600)
    assert (jammed["onset"], jammed["longest_backlog_quarter_hours"], jammed["longest_standing_quarter_hours"]) == ("03:00", 8, 0)
    assert gridlock(summary("b.xml", {12, 13, 14}), begin=0, end=HOURS * 3600)["gridlock"] is False


def _day(path: Path, per_quarter: float, *, hours: range = range(HOURS), detector: str = "held") -> Path:
    """A comparable day whose hours differ from each other, so that two days are not one."""
    return _table(path, ["detector_id", "begin", "end", "count"],
                  [[detector, at, at + 900, int(per_quarter)] for hour in hours for at in range(hour * 3600, (hour + 1) * 3600, 900)])


def _held_run(net: Path, tmp_path: Path, simulated: float, name: str = "run"):
    # The simulated day counts 80 and 81 in turn at the held-out section: 322 an hour.
    return load_run(_run(tmp_path / name, net, {**STATION, "held": ("ed", "0 1", "holdout")}, {"station": 100, "held": 80},
                         {"station": 100, "held": simulated}))


def test_a_flat_list_is_one_day_and_a_list_of_lists_one_day_per_entry(net: Path, tmp_path: Path) -> None:
    a, b, c = (tmp_path / name for name in "abc")
    assert comparable_days(None) == [] and comparable_days(str(a)) == [[a]] and comparable_days([a, b]) == [[a, b]]
    assert comparable_days([[a, b], [c]]) == [[a, b], [c]] and comparable_days([[a, b], c]) == [[a, b], [c]]
    with pytest.raises(ValueError, match="names no table"):
        comparable_days([[a], []])
    # Two days given as one are refused with the way to say it.
    first, second = _day(a, 70), _day(b, 90)
    with pytest.raises(ValueError, match="list of lists, one per day"):
        twin_report([_held_run(net, tmp_path, 80)], repeat_counts=[first, second])


def test_the_band_holds_what_one_more_real_day_would_do(net: Path, tmp_path: Path) -> None:
    days = [[_day(tmp_path / f"{count}.csv", count)] for count in (70, 78, 86, 94)]
    # Hourly 280, 312, 344, 376: mean 328, deviation 41.3; t(3) = 3.182; half-width 3.182 * 41.3 * sqrt(1 + 1/4) = 147.
    low, high = 328 - 147, 328 + 147

    def band(simulated: float, name: str) -> dict:
        return twin_report([_held_run(net, tmp_path, simulated, name)], repeat_counts=days)["closeness"]["real_day_band"]

    within, below = band((low + 5) / 4, "in"), band((low - 5) / 4, "low")
    assert (within["days"], within["section_hours"]) == (4, HOURS)
    assert within["twin_inside_percent"]["mean"] == 100 and below["twin_inside_percent"]["mean"] == 0
    assert within["median_half_width_percent_of_the_mean"] == pytest.approx(100 * 147 / 328, abs=0.1)
    # Inside and still 42 % low: the bias stands beside the share.
    assert within["twin_bias_percent"]["mean"] == pytest.approx(100 * (low + 5 - 322) / 322, abs=0.1)
    assert high > 376


def test_real_days_are_judged_like_the_twin_and_geh_is_never_shown_alone(net: Path, tmp_path: Path) -> None:
    # Three days alike and one with half the traffic: that day is no day like the others.
    days = [[_day(tmp_path / f"{count}.csv", count)] for count in (78, 80, 82, 84, 40)]
    report = twin_report([_held_run(net, tmp_path, 60)], repeat_counts=days)
    band = report["closeness"]["real_day_band"]
    assert [row["day"] for row in band["single_days"]] == ["the simulated day", *(f"comparable day {n}" for n in range(1, 6))]
    assert band["single_days"][-1]["inside_percent"] == 0
    assert band["real_days_inside_percent"] == {"lowest": 0, "median": 100}
    # Against the same 322 an hour: 240 is a GEH of 4.9, the slow day's 160 far above 5, the four others below.
    assert report["headline"]["GEH_lt5_percent"] == {
        "twin": {"mean": 100, "min": 100, "max": 100}, "another_real_day": 80, "single_days": [0, 100]}
    text = report_text(report)
    assert "Inside the band of 5 real days" in text and "5 other real days on average | 80.0 % (single days 0.0 to 100.0 %)" in text


def test_three_days_give_a_distance_and_no_band(net: Path, tmp_path: Path) -> None:
    run = _held_run(net, tmp_path, 40)
    days = [[_day(tmp_path / f"{count}.csv", count)] for count in (70, 90, 100)]
    report = twin_report([run], repeat_counts=days)
    # 280, 360 and 400 against 322 an hour.
    assert report["closeness"]["another_real_day"]["WAPE_percent"] == pytest.approx(100 * (42 + 38 + 78) / 3 / 322, abs=0.05)
    assert report["closeness"]["another_real_day"]["WAPE_percent_of_single_days"] == [pytest.approx(11.8), pytest.approx(24.2)]
    assert report["headline"]["hourly_flow_WAPE_percent"]["other_real_days"] == 3
    assert report["headline"]["real_day_band"] == {"value": "unknown", "reason": "fewer_than_4_comparable_days"}
    assert "3 other real days on average" in report_text(report)

    # One day, named in either way, gives what it always gave.
    one, same = (twin_report([run], repeat_counts=tables) for tables in (days[0], [days[0]]))
    assert one == same and one["closeness"]["another_real_day"]["WAPE_percent"] == pytest.approx(100 * 42 / 322, abs=0.05)
    assert one["closeness"]["real_day_band"]["reason"] == "fewer_than_4_comparable_days"
    assert "| the same, another real day | 13.0 % |" in report_text(one)


def test_an_hour_counted_on_too_few_days_has_no_band_and_no_part_in_the_error(net: Path, tmp_path: Path) -> None:
    days = [[_day(tmp_path / f"{count}.csv", count, hours=range(HOURS) if count < 90 else range(2, HOURS))] for count in (70, 78, 86, 94)]
    report = twin_report([_held_run(net, tmp_path, 80)], repeat_counts=days)
    assert report["closeness"]["section_hours"] == HOURS - 2 and report["sections"]["section_hours_without_another_day"] == 2
    # A fifth day fills the gap: every hour is counted on four days again.
    days.append([_day(tmp_path / "75.csv", 75)])
    band = twin_report([_held_run(net, tmp_path, 80, "again")], repeat_counts=days)["closeness"]["real_day_band"]
    assert (band["section_hours"], band["section_hours_counted_on_fewer_days"]) == (HOURS, 0)


def test_a_day_named_twice_or_the_simulated_day_among_the_others_is_refused(net: Path, tmp_path: Path) -> None:
    run = _held_run(net, tmp_path, 40)
    days = [[_day(tmp_path / f"{count}.csv", count)] for count in (70, 78, 86, 94)]
    with pytest.raises(ValueError, match="comparable day 5 holds the counts of comparable day 1"):
        twin_report([run], repeat_counts=[*days, [_day(tmp_path / "again.csv", 70)]])
    itself = _table(tmp_path / "itself.csv", ["detector_id", "begin", "end", "count"],
                    [["held", at, at + 900, 80 + number % 2] for number, at in enumerate(range(0, HOURS * 3600, 900))])
    for tables in ([*days, [itself]], itself):
        with pytest.raises(ValueError, match="the simulated day"):
            twin_report([run], repeat_counts=tables)


def test_the_command_takes_several_days_and_records_every_table(net: Path, tmp_path: Path) -> None:
    run = _run(tmp_path / "run", net, {**STATION, "held": ("ed", "0 1", "holdout")}, {"station": 100, "held": 80},
               {"station": 100, "held": 75})
    days = [[str(_day(tmp_path / f"{count}.csv", count))] for count in (70, 78, 86, 94)]
    report = sumo_twin_report([str(run)], str(tmp_path / "out"), repeat_counts_csv=days)
    assert report["status"] == "measured" and report["headline"]["real_day_band"]["days"] == 4
    assert [Path(row["path"]).name for row in report["inputs"]["repeat_counts_csv"]] == ["70.csv", "78.csv", "86.csv", "94.csv"]
    assert "blocked" == sumo_twin_report([str(run)], str(tmp_path / "no"), repeat_counts_csv=[["missing.csv"]])["status"]


def test_a_twin_that_is_a_real_day_is_measured_like_one(net: Path, tmp_path: Path) -> None:
    days = [[_day(tmp_path / f"{count}.csv", count)] for count in (50, 60, 78, 100, 120)]
    head = twin_report([_held_run(net, tmp_path, 60)], repeat_counts=days)["headline"]["GEH_lt5_percent"]
    alone = twin_report([_held_run(net, tmp_path, 60, "again")], repeat_counts=days[1])["headline"]["GEH_lt5_percent"]
    assert head["twin"]["mean"] == alone["twin"]["mean"] == alone["another_real_day"]


def test_a_day_with_few_hours_sets_no_lowest_value(net: Path, tmp_path: Path) -> None:
    days = [[_day(tmp_path / f"{count}.csv", count)] for count in (70, 78, 86, 94)]
    thin = [_day(tmp_path / "thin.csv", 300, hours=range(2))]
    closeness = twin_report([_held_run(net, tmp_path, 80)], repeat_counts=[*days, thin])["closeness"]
    band = closeness["real_day_band"]
    assert (band["single_days"][-1]["section_hours"], band["single_days"][-1]["inside_percent"]) == (2, 0)
    assert band["real_days_inside_percent"]["lowest"] > 0 and closeness["another_real_day"]["WAPE_percent_of_single_days"][1] < 20


def _fitted_to(net: Path, tmp_path: Path, tables: list[Path]):
    folder = _run(tmp_path / "fitted", net, {**STATION, "held": ("ed", "0 1", "holdout")}, {"station": 100, "held": 80},
                  {"station": 100, "held": 80})
    manifest = json.loads((folder / "twin.manifest.json").read_text(encoding="utf-8"))
    manifest["inputs"].update({f"counts_csv_{n}" if n else "counts_csv": {"path": str(path)} for n, path in enumerate(tables)})
    (folder / "twin.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return load_run(folder)


def test_the_mean_of_several_fitted_days_is_no_real_day(net: Path, tmp_path: Path) -> None:
    run = _fitted_to(net, tmp_path, [_day(tmp_path / "f1.csv", 72), _day(tmp_path / "f2.csv", 88)])
    days = [[_day(tmp_path / f"{count}.csv", count)] for count in (70, 78, 86, 94, 82)]
    report = twin_report([run], repeat_counts=days)
    assert [row["day"] for row in report["closeness"]["real_day_band"]["single_days"]] == [f"comparable day {n}" for n in range(1, 6)]
    assert report["closeness"]["fitted_counts"] == "the mean of 2 days" and "the mean of 2 days" in report_text(report)
    # Without the mean each real day has only three others to be judged by.
    assert twin_report([run], repeat_counts=days[:4])["closeness"]["real_day_band"]["reason"] == "fewer_than_5_comparable_days"
    with pytest.raises(ValueError, match="comparable day 5 holds the counts of the simulated day"):
        twin_report([run], repeat_counts=[*days[:4], [_day(tmp_path / "f2-again.csv", 88)]])


def test_two_fitted_tables_of_different_detectors_are_one_day(net: Path, tmp_path: Path) -> None:
    run = _fitted_to(net, tmp_path, [_day(tmp_path / "held.csv", 80), _day(tmp_path / "other.csv", 100, detector="station")])
    days = [[_day(tmp_path / f"{count}.csv", count)] for count in (70, 78, 86, 94)]
    closeness = twin_report([run], repeat_counts=days)["closeness"]
    assert "fitted_counts" not in closeness and closeness["real_day_band"]["single_days"][0]["day"] == "the simulated day"


def test_one_count_written_on_several_sections_is_evidence_once(net: Path) -> None:
    """24 sections at 24 junctions, but only 12 counters: each writes its count on two sections."""
    class Edge(str):
        def getToNode(self) -> Edge:  # noqa: N802
            return self

        def getID(self) -> str:  # noqa: N802
            return str(self)

    keys = [frozenset({f"d{number:02}"}) for number in range(24)]
    road = SimpleNamespace(net=SimpleNamespace(getEdge=Edge), sections={key: next(iter(key)) for key in keys}, held_out=frozenset())
    cells = [(key, hour) for key in keys for hour in range(HOURS)]

    def read(counter_of: Callable[[int], int]) -> dict:
        real = {(key, hour): 100.0 + 10 * counter_of(number) + hour for number, key in enumerate(keys) for hour in range(HOURS)}
        # The twin is far off at every other counter, so what is drawn matters.
        twin = {(key, hour): real[key, hour] * (1.0 if counter_of(number) % 2 else 1.6) for number, key in enumerate(keys) for hour in range(HOURS)}
        side = SimpleNamespace(real=real, twins=[twin], owner=dict.fromkeys(keys, road))
        return _closeness(side, cells, [], {})

    alone, shared = read(lambda number: number), read(lambda number: number // 2)
    assert (alone["counters"], alone["junctions"], alone["independent_groups"]) == (24, 24, 24)
    assert (shared["counters"], shared["junctions"], shared["independent_groups"]) == (12, 24, 12)
    # Every counter stands on two sections here, so counting each once gives the same error; without shared ones it is not shown.
    assert shared["twin_WAPE_each_counter_once"] == pytest.approx(shared["twin"]["WAPE_percent"]["mean"], abs=0.1)
    assert "twin_WAPE_each_counter_once" not in alone
    # One counter far off on six sections leads the plain error and not the other one.
    lopsided = read(lambda number: 0 if number < 6 else number)
    assert lopsided["twin_WAPE_each_counter_once"] != pytest.approx(lopsided["twin"]["WAPE_percent"]["mean"], abs=0.5)

    def width(result: dict) -> float:
        low, high = result["twin_WAPE_95_percent_interval"]
        return high - low

    assert width(shared) > 1.2 * width(alone)
    # In the folds of a rotation the sections of one counter go together, however far apart they are.
    read_net = sumolib.net.readNet(str(net))
    apart = corridor_groups(read_net, ["ab", "xy", "yny"])
    assert not any({"ab", "yny"} <= set(group) for group in apart)
    assert any({"ab", "yny"} <= set(group) for group in corridor_groups(read_net, ["ab", "xy", "yny"], max_size=1, one_counter=[{"ab", "yny"}, {"xy"}]))
    day = {hour: 50.0 + hour for hour in range(24)}
    assert same_counter({"a": day, "b": {**day, 3: 60.0}, "c": dict(day)}, 24) == [["a", "c"], ["b"]]


def test_two_variants_differ_only_as_far_as_the_places_agree() -> None:
    class Edge(str):
        def getToNode(self) -> Edge:  # noqa: N802
            return self

        def getID(self) -> str:  # noqa: N802
            return str(self)

    keys = [frozenset({f"d{number:02}"}) for number in range(20)]
    road = SimpleNamespace(net=SimpleNamespace(getEdge=Edge), sections={key: next(iter(key)) for key in keys}, held_out=frozenset())
    cells = [(key, hour) for key in keys for hour in range(HOURS)]
    real = {(key, hour): 100.0 + number + hour for number, key in enumerate(keys) for hour in range(HOURS)}

    def against(gain: Callable[[int], float]) -> dict:
        base = {cell: 1.4 * value for cell, value in real.items()}
        better = {(key, hour): (1.4 - gain(number)) * real[key, hour] for number, key in enumerate(keys) for hour in range(HOURS)}
        side, other = (SimpleNamespace(real=real, twins=[twin, twin], owner=dict.fromkeys(keys, road)) for twin in (better, base))
        return _difference(side, other, cells, [])

    everywhere, one_place = against(lambda number: 0.1), against(lambda number: 2.0 * (number == 0) * 0.4)
    low, high = everywhere["WAPE_difference_95_percent_interval"]
    assert everywhere["WAPE_difference_points"] == pytest.approx(-10, abs=0.1) and low <= -9.9 and high < -9.8
    # The two seeds agree fully, so their standard error is zero, but the gain comes from places that may not be drawn.
    split = against(lambda number: 0.3 if number % 2 else -0.25)
    low, high = split["WAPE_difference_95_percent_interval"]
    assert split["standard_error"] == 0 and low < 0 < high
    assert one_place["WAPE_difference_points"] == 0  # from 40 % too much to 40 % too little is no gain
