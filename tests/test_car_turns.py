"""A turn for buses only is no way for a car, although both of its lanes are open to cars."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest
import sumolib

from astra_sumo.core.car_turns import car_connections, car_may_follow
from astra_sumo.core.lane_movements import _car_connections
from astra_sumo.core.twin_capacity import signal_capacity_check
from astra_sumo.core.twin_report import _ways


@pytest.fixture
def net_file(tmp_path: Path) -> Path:
    (tmp_path / "n.nod.xml").write_text(
        '<nodes><node id="w" x="-200" y="0"/><node id="j" x="0" y="0" type="traffic_light"/><node id="e" x="200" y="0"/>'
        '<node id="n" x="0" y="200"/></nodes>', encoding="utf-8")
    (tmp_path / "e.edg.xml").write_text(
        '<edges><edge id="in" from="w" to="j" numLanes="2" speed="13.9"/><edge id="on" from="j" to="e" numLanes="2" speed="13.9"/>'
        '<edge id="left" from="j" to="n" numLanes="1" speed="13.9"/></edges>', encoding="utf-8")
    (tmp_path / "c.con.xml").write_text(
        '<connections><connection from="in" to="on" fromLane="0" toLane="0"/>'
        '<connection from="in" to="left" fromLane="1" toLane="0" allow="bus"/></connections>', encoding="utf-8")
    net = tmp_path / "net.net.xml"
    subprocess.run([shutil.which("netconvert"), "--node-files", str(tmp_path / "n.nod.xml"), "--edge-files", str(tmp_path / "e.edg.xml"),
                    "--connection-files", str(tmp_path / "c.con.xml"), "--output-file", str(net)], check=True, capture_output=True)
    return net


@pytest.mark.skipif(not shutil.which("netconvert"), reason="netconvert required")
def test_a_turn_for_buses_only_is_no_way_for_a_car(net_file: Path) -> None:
    net = sumolib.net.readNet(str(net_file))
    edge, on, left = (net.getEdge(name) for name in ("in", "on", "left"))
    assert all(lane.allows("passenger") for name in ("in", "on", "left") for lane in net.getEdge(name).getLanes())
    assert {connection.getTo().getID() for connection in car_connections(edge)} == {"on"}
    assert car_may_follow(edge, on) and not car_may_follow(edge, left) and not car_may_follow(on, left)
    assert {to_edge for _, to_edge, _ in _car_connections(edge)} == {"on"}
    assert _ways(edge, True) == [on] and _ways(left, False) == []
    # The lane that only buses may leave gives the counted cars no room.
    [row] = signal_capacity_check(net, net_file, {"d": 100.0}, {"d": "in"})["approaches"]
    assert row["signalised_lanes"] == 1
