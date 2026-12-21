from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import sumolib

from astra_sumo.core.twin_capacity import lane_continuity

needs_sumo = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
EDGES = ["w_a", "a_b", "b_c", "c_d", "d_e"]


def _net(folder: Path, connections: str) -> sumolib.net.Net:
    """A road of two lanes: 300 m, then three pieces of 20 m, then 300 m."""
    folder.mkdir(parents=True)
    places = {"w": 0, "a": 300, "b": 320, "c": 340, "d": 360, "e": 660}
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{x}" y="0"/>' for name, x in places.items()) + "</nodes>", encoding="utf-8")
    (folder / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{edge}" from="{edge[0]}" to="{edge[2]}" numLanes="2" speed="13.9"/>' for edge in EDGES) + "</edges>",
        encoding="utf-8")
    (folder / "c.con.xml").write_text(f"<connections>{connections}</connections>", encoding="utf-8")
    target = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--connection-files", str(folder / "c.con.xml"), "--no-turnarounds", "--output-file", str(target)],
                   check=True, capture_output=True)
    return sumolib.net.readNet(str(target), withInternal=False)


@needs_sumo
def test_a_chain_of_short_edges_that_lets_one_lane_through_is_named(tmp_path: Path) -> None:
    # Between the second and the third short piece only the left lane goes on.
    squeezed = _net(tmp_path / "squeezed", '<connection from="b_c" to="c_d" fromLane="1" toLane="1"/>'
                                           '<delete from="b_c" to="c_d" fromLane="0" toLane="0"/>')
    routes = [tuple(EDGES)] * 10
    report = lane_continuity(squeezed, routes, {"w_a"}, peak_flow_per_hour={"w_a": 1200.0})
    assert (report["status"], report["counted_edges_checked"], report["chains_with_fewer_lanes_through"]) == ("measured", 1, 1)
    chain = report["chains"][0]
    assert (chain["from_edge"], chain["to_edge"], chain["edges_in_chain"]) == ("w_a", "d_e", 5)
    assert (chain["lanes_of_the_narrowest_edge"], chain["lanes_that_carry_through"]) == (2, 1)
    assert (chain["fewest_after_edge"], chain["at_junction"]) == ("b_c", "c")
    assert chain["chain_m"] == pytest.approx(60, abs=1) and chain["share_of_its_vehicles"] == 1.0
    assert chain["counted_peak_per_hour_per_lane_through"] == 1200
    assert report["junctions"] == ["c"]

    # With every lane going on there is nothing to name; nor when the pieces are long enough to change lane on.
    whole = _net(tmp_path / "whole", "")
    assert lane_continuity(whole, routes, {"w_a"})["chains"] == []
    assert lane_continuity(squeezed, routes, {"w_a"}, change_m=10.0)["chains"] == []
    assert lane_continuity(squeezed, [], {"w_a"})["status"] == "no_effect"


@needs_sumo
def test_a_route_that_comes_back_over_the_chain_counts_its_vehicles_once(tmp_path: Path) -> None:
    squeezed = _net(tmp_path / "squeezed", '<connection from="b_c" to="c_d" fromLane="1" toLane="1"/>'
                                           '<delete from="b_c" to="c_d" fromLane="0" toLane="0"/>')
    # Every vehicle passes the last edge of the chain twice; the share of the counted edge's vehicles stays 1.
    report = lane_continuity(squeezed, [(*EDGES, *EDGES[1:])] * 10, {"w_a"}, peak_flow_per_hour={"w_a": 1200.0})
    chain = report["chains"][0]
    assert (chain["share_of_its_vehicles"], chain["counted_peak_per_hour_per_lane_through"]) == (1.0, 1200)
