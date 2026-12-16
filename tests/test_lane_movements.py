from __future__ import annotations

import csv
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import sumolib

from astra_sumo.core.lane_movements import controllers_without_a_state_for_every_link
from astra_sumo.tools.source_tools import sumo_network_lane_movements

needs_sumo = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
J = (8.5333, 47.37)
FIELDS = ["intersection", "lane", "lon", "lat", "heading_deg", "exit_lon", "exit_lat", "exit_heading_deg"]
EAST, SOUTH, NORTH = (J[0] + 0.00015, J[1], 90), (J[0], J[1] - 0.0001, 180), (J[0], J[1] + 0.0001, 0)


@pytest.fixture
def net(tmp_path: Path) -> Path:
    """A signalised crossing: two lanes arrive from the west and from the east, one from the south; one lane leaves
    on every arm."""
    folder = tmp_path / "net"
    folder.mkdir()
    nodes = {"w": (8.5300, 47.37), "j": J, "e": (8.5366, 47.37), "s": (8.5333, 47.367), "n": (8.5333, 47.373)}
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{lon}" y="{lat}" type="{"traffic_light" if name == "j" else "priority"}"/>'
        for name, (lon, lat) in nodes.items()) + "</nodes>", encoding="utf-8")
    edges = [("w", "j", 2), ("e", "j", 2), ("s", "j", 1), ("j", "e", 1), ("j", "s", 1), ("j", "n", 1), ("j", "w", 1)]
    (folder / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}_{b}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.9"/>' for a, b, lanes in edges) + "</edges>",
        encoding="utf-8")
    target = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--proj.utm", "--no-turnarounds", "--output-file", str(target)], check=True, capture_output=True)
    return target


def _table(path: Path, rows: list[list[object]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(FIELDS)
        writer.writerows(rows)
    return path


def _movements(path: Path) -> Path:
    # From the west: the lane on the right (south) turns right only, the lane on the left goes straight on and left.
    west = [["7", "right", J[0] - 0.0001, J[1] - 0.00004, 90, *SOUTH], ["7", "left", J[0] - 0.0001, J[1] - 0.00001, 90, *EAST],
            ["7", "left", J[0] - 0.0001, J[1] - 0.00001, 90, *NORTH]]
    # From the east the city has three lanes where the network has two.
    east = [["7", name, J[0] + 0.0001, J[1] + offset, 270, J[0] - 0.00015, J[1], 270]
            for name, offset in (("a", 0.00001), ("b", 0.00004), ("c", 0.00007))]
    return _table(path, west + east)


def _connections(net_file: Path, edge_id: str) -> set[tuple[int, str]]:
    edge = sumolib.net.readNet(str(net_file)).getEdge(edge_id)
    return {(connection.getFromLane().getIndex(), other.getID())
            for other, connections in edge.getOutgoing().items() for connection in connections}


@needs_sumo
def test_an_approach_with_the_observed_lane_count_gets_the_observed_connections(net: Path, tmp_path: Path) -> None:
    before = hashlib.sha256(net.read_bytes()).hexdigest()
    stated = {(0, "j_s"), (1, "j_e"), (1, "j_n")}
    assert _connections(net, "w_j") != stated  # netconvert's guess lets the right lane go straight on
    report = sumo_network_lane_movements(net_file=str(net), movements_csv=str(_movements(tmp_path / "in/movements.csv")),
                                         output_dir=str(tmp_path / "out"))

    assert (report["status"], report["restated_approaches"]) == ("measured", 1)
    assert report["approach_states"] == {"fewer_lanes_than_observed": 1, "restated": 1}
    candidate = Path(report["candidate_net_file"])
    assert candidate.parent == tmp_path / "out" and _connections(candidate, "w_j") == stated
    # The input is as it was, and so is every approach the table does not restate.
    assert hashlib.sha256(net.read_bytes()).hexdigest() == before == report["net_sha256"]
    for edge_id in ("e_j", "s_j"):
        assert _connections(candidate, edge_id) == _connections(net, edge_id)
    assert report["connections_changed_outside_the_restated_approaches"] == []
    assert report["edges_with_another_lane_count_or_missing"] == []
    # The programs of the network still cover every link, so they stay, and SUMO takes the candidate.
    assert report["signal_programs"] == {"planned_again": False, "controllers_whose_program_lacked_a_state": []}
    loaded = subprocess.run(["sumo", "-n", str(candidate), "--end", "1", "--no-step-log"], capture_output=True, text=True)
    assert loaded.returncode == 0 and "Error" not in loaded.stderr
    rows = {row["edge_id"]: row for row in json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))["approaches"]}
    assert (rows["e_j"]["state"], rows["e_j"]["car_lanes"], rows["e_j"]["observed_lanes"]) == ("fewer_lanes_than_observed", 2, 3)
    assert [0, "j_e", 0] in rows["w_j"]["removed"] and rows["w_j"]["junction"] == "j"

    # The candidate has the observed connections, so the table changes nothing on it and no network is written.
    again = sumo_network_lane_movements(net_file=str(candidate), movements_csv=str(tmp_path / "in/movements.csv"),
                                        output_dir=str(tmp_path / "again"))
    assert (again["status"], again["approach_states"]["as_observed"]) == ("no_effect", 1)
    assert not (tmp_path / "again/network.net.xml").exists()


@needs_sumo
def test_a_table_that_binds_nowhere_or_an_output_beside_the_input_is_blocked(net: Path, tmp_path: Path) -> None:
    far = _table(tmp_path / "in/far.csv", [["1", "1", 9.99, 53.55, 90, 9.991, 53.55, 90]])
    report = sumo_network_lane_movements(net_file=str(net), movements_csv=str(far), output_dir=str(tmp_path / "out"))
    assert (report["status"], report["reason"]) == ("blocked", "no_observed_lane_binds_to_an_approach_edge")
    assert not (tmp_path / "out/network.net.xml").exists()

    beside = sumo_network_lane_movements(net_file=str(net), movements_csv=str(far), output_dir=str(net.parent))
    assert beside["status"] == "blocked" and "invalid_request" in beside["reason"]
    incomplete = tmp_path / "in/short.csv"
    incomplete.write_text("intersection,lane,lon,lat\n7,1,8.5,47.3\n", encoding="utf-8")
    short = sumo_network_lane_movements(net_file=str(net), movements_csv=str(incomplete), output_dir=str(tmp_path / "out2"))
    assert short["status"] == "blocked" and "heading_deg" in short["reason"]


@needs_sumo
def test_a_program_shorter_than_its_links_is_found(net: Path, tmp_path: Path) -> None:
    assert controllers_without_a_state_for_every_link(net) == []
    # As after netconvert adds a connection at a signal whose program it kept: a link index beyond the states.
    text = net.read_text(encoding="utf-8")
    states = len(text.split('<phase duration="', 1)[1].split('state="', 1)[1].split('"', 1)[0])
    broken = tmp_path / "broken.net.xml"
    broken.write_text(text.replace("</net>", f'    <connection from="w_j" to="j_e" fromLane="1" toLane="0" tl="j" '
                                             f'linkIndex="{states}" dir="s" state="o"/>\n</net>'), encoding="utf-8")
    assert controllers_without_a_state_for_every_link(broken) == ["j"]
