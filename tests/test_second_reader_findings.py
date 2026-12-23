"""Silent errors a second reader found: a run ended normally and reported a wrong number."""

from __future__ import annotations

import csv
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import sumolib

from astra_sumo.core.detector_twin import unlikely_zeros
from astra_sumo.core.road_volumes import volumes_by_edge
from astra_sumo.core.twin_calibrators import calibrator_shortfall
from astra_sumo.core.twin_report import _find_sections, gridlock


def _build_net(folder: Path, nodes: list[tuple[str, float, float]], edges: list[tuple[str, str, str, int, str]]) -> Path:
    (folder / "n.nod.xml").write_text(
        "<nodes>" + "".join(f'<node id="{name}" x="{x}" y="{y}"/>' for name, x, y in nodes) + "</nodes>",
        encoding="utf-8",
    )
    (folder / "n.edg.xml").write_text(
        "<edges>"
        + "".join(
            f'<edge id="{eid}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.9" type="highway.{kind}"/>'
            for eid, a, b, lanes, kind in edges
        )
        + "</edges>",
        encoding="utf-8",
    )
    net_file = folder / "n.net.xml"
    subprocess.run(
        [
            sumolib.checkBinary("netconvert"),
            "-n",
            str(folder / "n.nod.xml"),
            "-e",
            str(folder / "n.edg.xml"),
            "-o",
            str(net_file),
            "--no-turnarounds",
            "--junctions.corner-detail",
            "0",
        ],
        check=True,
        capture_output=True,
    )
    return net_file


def _write_table(path: Path, fieldnames: list[str], rows: list[dict[str, object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_finding_1_parallel_different_class_road_is_not_treated_as_opposite_carriageway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A one-way tertiary street 30 m from an opposite primary road must not split or leak its count."""
    monkeypatch.setattr(sumolib.net.Net, "convertLonLat2XY", lambda self, x, y: (x, y))
    net_file = _build_net(
        tmp_path,
        [("a", 0, 0), ("b", 300, 0), ("c", 300, 30), ("d", 0, 30)],
        [("side", "a", "b", 1, "tertiary"), ("main", "c", "d", 2, "primary")],
    )
    net = sumolib.net.readNet(str(net_file))

    point = _write_table(
        tmp_path / "point.csv",
        ["geometry", "directions", "vehicles_per_day", "kind", "year", "source"],
        [{"geometry": "POINT (150 0)", "directions": "both", "vehicles_per_day": 8000, "kind": "measured", "year": 2025, "source": "g"}],
    )
    by_point = volumes_by_edge(net, point, counts_year=2026)
    assert set(by_point) == {"side"}
    assert by_point["side"][0] == 8000

    line = _write_table(
        tmp_path / "line.csv",
        ["geometry", "directions", "vehicles_per_day", "kind", "year", "source"],
        [{"geometry": "LINESTRING (0 0, 300 0)", "directions": "both", "vehicles_per_day": 8000, "kind": "modelled", "year": 2025, "source": "m"}],
    )
    by_line = volumes_by_edge(net, line)
    assert by_line["side"][0] == 8000


def test_finding_2_calibrator_shortfall_keeps_missing_counted_edges(tmp_path: Path) -> None:
    """A constrained edge absent from calibrators.xml must count as unmet, not vanish from passed_share."""
    log = tmp_path / "calibrators.xml"
    log.write_text(
        '<calibratorstats>'
        '<interval begin="0" end="900" id="cal_e1" nVehContrib="100" removed="0" inserted="100" cleared="0" '
        'flow="400" aspiredFlow="400"/>'
        '</calibratorstats>',
        encoding="utf-8",
    )
    constraints = {(0, 900, "e1"): 100, (0, 900, "e2"): 100}
    rows = {row["edge_id"]: row for row in calibrator_shortfall(log, constraints)}
    assert set(rows) == {"e1", "e2"}
    assert sum(row["counted"] for row in rows.values()) == 200
    assert sum(row["passed"] for row in rows.values()) == 100
    assert rows["e2"]["shortfall"] == 100
    assert rows["e2"]["shortfall_share"] == 1.0
    assert rows["e2"]["intervals_below_90_percent"] == 1


def test_finding_3_holdout_station_equal_to_sum_of_input_lanes_is_not_independent(tmp_path: Path) -> None:
    """A held-out station whose series equals f0 + f1 on an input edge must be screened out."""
    net_file = _build_net(
        tmp_path,
        [("a", 0, 0), ("b", 200, 0), ("c", 0, 500), ("d", 200, 500)],
        [("e_in", "a", "b", 2, "primary"), ("e_out", "c", "d", 2, "primary")],
    )
    net = sumolib.net.readNet(str(net_file))
    observed = {}
    for hour in range(6):
        at = hour * 3600
        observed[("f0", at)] = 40.0 + hour
        observed[("f1", at)] = 60.0 + 2 * hour
        observed[("h", at)] = 100.0 + 3 * hour
    run = SimpleNamespace(
        net=net,
        roles={"f0": "fit", "f1": "fit", "h": "holdout"},
        edge_of={"f0": "e_in", "f1": "e_in", "h": "e_out"},
        lanes_of={"f0": (0,), "f1": (1,), "h": (0, 1)},
        observed=observed,
        begin=0,
        end=6 * 3600,
        interval=3600,
        sections={},
        inputs={},
        screened_out={},
    )
    from collections import Counter

    run.screened_out = Counter()
    _find_sections(run)
    assert run.sections == {}
    assert run.screened_out["the_same_series_as_an_input"] == 1


def test_finding_4_gridlock_with_zero_night_speed_does_not_report_false(tmp_path: Path) -> None:
    """A standstill throughout 01:00-05:00 (median speed 0 m/s) must never report gridlock=False."""
    steps = "".join(
        f'<step time="{t}" running="100" halting="100" waiting="0" meanSpeed="0.0"/>'
        for t in range(0, 12 * 3600 + 1, 900)
    )
    summary = tmp_path / "summary.xml"
    summary.write_text(f"<summary>{steps}</summary>", encoding="utf-8")
    verdict = gridlock(summary, begin=0, end=12 * 3600)
    assert verdict.get("gridlock") is not False


def test_finding_5_unlikely_zeros_detects_multiple_dead_runs_on_one_detector() -> None:
    """Two long zero runs on one detector must not mask each other in the level estimate."""
    counts = {}
    for step in range(96):
        begin, end = step * 900, (step + 1) * 900
        for det in ("d0", "d1", "d2", "d3", "d4"):
            counts[(det, begin, end)] = 10
        counts[("d5", begin, end)] = 2 if 40 <= step < 48 else 0
    found = unlikely_zeros(counts)
    assert [(row["detector_id"], row["begin"], row["end"]) for row in found] == [
        ("d5", 0, 40 * 900),
        ("d5", 48 * 900, 96 * 900),
    ]
