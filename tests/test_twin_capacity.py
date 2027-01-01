"""Counted flow against signal capacity: the share of green as written and the largest an actuated program allows."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from astra_sumo.core.twin_capacity import green_shares, signal_capacity_check


def test_an_actuated_green_can_stretch_while_the_other_greens_shrink() -> None:
    fixed = [{"state": "Gr", "duration": 18.0, "min": 18.0, "max": 18.0},
             {"state": "yr", "duration": 3.0, "min": 3.0, "max": 3.0},
             {"state": "rG", "duration": 66.0, "min": 66.0, "max": 66.0},
             {"state": "ry", "duration": 3.0, "min": 3.0, "max": 3.0}]
    assert green_shares(fixed, {0}) == (0.2, 0.2)
    actuated = [{**fixed[0], "min": 5.0, "max": 50.0}, fixed[1], {**fixed[2], "min": 5.0, "max": 50.0}, fixed[3]]
    written, largest = green_shares(actuated, {0})
    # 50 s of its own green against 3 + 5 + 3 s of everything else.
    assert written == 0.2 and largest == pytest.approx(50 / 61)


@pytest.mark.skipif(not shutil.which("netconvert"), reason="netconvert required")
def test_a_counted_flow_above_the_green_capacity_of_the_next_signal_is_named(tmp_path: Path) -> None:
    import sumolib

    (tmp_path / "n.nod.xml").write_text(
        '<nodes><node id="c" x="0" y="0" type="traffic_light"/><node id="w" x="-300" y="0"/><node id="m" x="-150" y="0"/>'
        '<node id="e" x="300" y="0"/><node id="n" x="0" y="300"/><node id="s" x="0" y="-300"/></nodes>', encoding="utf-8")
    (tmp_path / "e.edg.xml").write_text(
        '<edges><edge id="wm" from="w" to="m" numLanes="1" speed="13.9"/><edge id="mc" from="m" to="c" numLanes="1" '
        'speed="13.9"/><edge id="ce" from="c" to="e" numLanes="1" speed="13.9"/><edge id="nc" from="n" to="c" '
        'numLanes="1" speed="13.9"/><edge id="cs" from="c" to="s" numLanes="1" speed="13.9"/></edges>', encoding="utf-8")
    net_file = tmp_path / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(tmp_path / "n.nod.xml"), "--edge-files",
                    str(tmp_path / "e.edg.xml"), "--output-file", str(net_file)], check=True, capture_output=True)
    net = sumolib.net.readNet(str(net_file), withInternal=False)
    # The detector stands one edge before the signalised edge; one lane passes at most 1800 vehicles an hour of green.
    report = signal_capacity_check(net, net_file, {"busy": 1700.0, "quiet": 200.0, "uncounted": 0.0},
                                   {"busy": "wm", "quiet": "nc", "uncounted": "mc"})
    rows = {row["detector_id"]: row for row in report["approaches"]}
    assert set(rows) == {"busy", "quiet"} and rows["busy"]["signal_edge"] == "mc"
    assert rows["busy"]["capacity_as_written_per_hour"] < 1700 and rows["busy"]["ratio_as_written"] > 1
    assert rows["quiet"]["ratio_as_written"] < 1
    assert report["above_capacity_as_written"] == 1 and report["approaches"][0]["detector_id"] == "busy"
    # Near capacity is a reason to look at the place, not a verdict.
    assert [row["detector_id"] for row in report["places_to_audit"]] == ["busy"] and report["status"] == "measured"
    near = 0.9 * rows["quiet"]["capacity_as_written_per_hour"]
    again = signal_capacity_check(net, net_file, {"quiet": near}, {"quiet": "nc"})
    assert again["above_capacity_as_written"] == 0 and [row["detector_id"] for row in again["places_to_audit"]] == ["quiet"]


def test_a_link_without_a_signal_index_is_never_green() -> None:
    # Link index -1 is a connection no signal controls; it must not read the last character of the state.
    phases = [{"state": "rG", "duration": 30.0, "min": 30.0, "max": 30.0}, {"state": "Gr", "duration": 30.0, "min": 30.0, "max": 30.0}]
    assert green_shares(phases, {-1}) == (0.0, 0.0)
    assert green_shares(phases, {-1, 0}) == green_shares(phases, {0}) == (0.5, 0.5)
