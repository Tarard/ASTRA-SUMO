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
from astra_sumo.tools.source_tools import sumo_calibrate_lane_detectors, sumo_network_lane_movements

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
def test_programs_that_lack_a_state_are_planned_again_with_the_lights_of_a_junction_together(net: Path, tmp_path: Path, monkeypatch) -> None:
    """netconvert alone would make one program of many stages for a controller that holds the lights of several nodes."""
    from astra_sumo.core import junction_lights, lane_movements

    lacking, calls, plan = iter([["j"], []]), [], junction_lights.plan_lights_again

    def planned(net_file: Path, output: Path, *, timeout_seconds: float):
        calls.append((net_file.name, output.name))
        return plan(net_file, output, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(lane_movements, "controllers_without_a_state_for_every_link", lambda _net_file: next(lacking))
    monkeypatch.setattr(junction_lights, "plan_lights_again", planned)
    report = sumo_network_lane_movements(net_file=str(net), movements_csv=str(_movements(tmp_path / "in/movements.csv")),
                                         output_dir=str(tmp_path / "out"))
    assert report["status"] == "measured" and calls == [("network.kept-programs.net.xml", "network.net.xml")]
    waiting = report["signal_programs"].pop("waiting_places")
    assert report["signal_programs"] == {"planned_again": True, "controllers_whose_program_lacked_a_state": ["j"]} and waiting["status"] == "measured"
    assert sorted(path.name for path in (tmp_path / "out").glob("*.xml")) == ["lane-movements.con.xml", "network.net.xml"]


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


M_LAT, M_LON = 1 / 110_574, 1 / 75_400  # one metre north and one metre east at this latitude, in degrees
WEST_RIGHT, WEST_LEFT = (J[0] - 0.0001, J[1] - 0.00004), (J[0] - 0.0001, J[1] - 0.00001)


def _detectors(path: Path, rows: list[tuple[str, float, float, str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["detector_id", "lon", "lat", "heading_deg", "signal", "lane_use"])
        writer.writerows([name, f"{lon:.7f}", f"{lat:.7f}", "", signal, "Links"] for name, lon, lat, signal in rows)
    return path


def _states(report: dict) -> dict[str, dict[str, str]]:
    with Path(report["detector_list_file"]).open(encoding="utf-8", newline="") as handle:
        return {row["detector_id"]: row for row in csv.DictReader(handle)}


@needs_sumo
def test_a_lane_detector_takes_the_lane_of_the_observed_lane_it_lies_on(net: Path, tmp_path: Path) -> None:
    movements = _movements(tmp_path / "in/movements.csv")
    # Two fields a metre before the stop-line points of the two lanes from the west, named by the signal "007".
    detectors = _detectors(tmp_path / "in/detectors.csv", [
        ("right", WEST_RIGHT[0] - M_LON, WEST_RIGHT[1], "007"), ("left", WEST_LEFT[0] - M_LON, WEST_LEFT[1], "007"),
        ("east", J[0] + 0.0001, J[1] + 0.00001, "007"), ("far", WEST_RIGHT[0], WEST_RIGHT[1] - 10 * M_LAT, "007"),
        ("between", WEST_RIGHT[0], (WEST_RIGHT[1] + WEST_LEFT[1]) / 2, "007"), ("other", WEST_RIGHT[0], WEST_RIGHT[1], "012")])
    before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (net, movements, detectors)}

    report = sumo_calibrate_lane_detectors(net_file=str(net), detectors_csv=str(detectors), movements_csv=str(movements),
                                           output_dir=str(tmp_path / "out"))

    assert (report["status"], report["bound_detectors"], report["edges_with_every_car_lane_counted"]) == ("measured", 2, 1)
    states = _states(report)
    assert {name: row["state"] for name, row in states.items()} == {
        "right": "lane", "left": "lane", "east": "edge_with_another_number_of_lanes",
        "far": "no_observed_lane_within_reach", "between": "between_two_observed_lanes",
        "other": "no_observed_lane_at_the_intersection"}
    assert (states["right"]["edge_id"], states["right"]["lane_index"], states["left"]["lane_index"]) == ("w_j", "0", "1")
    # Where the network has another number of lanes the edge is named for review and the detector is not bound.
    assert (states["east"]["edge_id"], states["east"]["car_lanes"], states["east"]["observed_lanes"]) == ("e_j", "2", "3")
    with Path(report["bound_detectors_csv"]).open(encoding="utf-8", newline="") as handle:
        bound = list(csv.DictReader(handle))
    assert [(row["detector_id"], row["edge_id"], row["lane_index"], row["lane_use"]) for row in bound] == [
        ("right", "w_j", "0", "Links"), ("left", "w_j", "1", "Links")]
    edge = sumolib.net.readNet(str(net)).getEdge("w_j")
    assert all(edge.getLength() - 5 < float(row["pos"]) < edge.getLength() for row in bound)
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in before} == before

    # The twin reads the table as it is: one loop on the lane of each detector, and together they count the edge.
    from astra_sumo.core.detector_twin import edge_constraints, map_detectors

    mapped = map_detectors(net, bound)
    assert [(item.edge_id, item.lane_indices, item.full_cross_section) for item in mapped] == [("w_j", (0,), False), ("w_j", (1,), False)]
    _, roles = edge_constraints(mapped, {("right", 0, 900): 3, ("left", 0, 900): 4}, passenger_lanes={"w_j": {0, 1}})
    assert roles == {"right": "fit", "left": "fit"}


@needs_sumo
def test_lane_detector_counts_are_summed_to_whole_blocks_and_a_second_detector_on_a_lane_is_left_out(net: Path, tmp_path: Path) -> None:
    movements = _movements(tmp_path / "in/movements.csv")
    detectors = _detectors(tmp_path / "in/detectors.csv", [
        ("near", WEST_RIGHT[0] - 0.5 * M_LON, WEST_RIGHT[1], "7"), ("behind", WEST_RIGHT[0] - 1.5 * M_LON, WEST_RIGHT[1], "7"),
        ("far", WEST_RIGHT[0], WEST_RIGHT[1] - 10 * M_LAT, "7")])
    counts = tmp_path / "in/counts.csv"
    rows = [("near", 0, 4), ("near", 300, 5), ("near", 600, 6), ("near", 900, 7), ("near", 1500, 9),  # 1200 was not measured
            ("behind", 0, 1), ("behind", 300, 1), ("behind", 600, 1), ("far", 0, 2), ("far", 300, 2), ("far", 600, 2)]
    counts.write_text("detector_id,begin,end,count\n" + "".join(f"{name},{begin},{begin + 300},{count}\n" for name, begin, count in rows),
                      encoding="utf-8")

    report = sumo_calibrate_lane_detectors(net_file=str(net), detectors_csv=str(detectors), movements_csv=str(movements),
                                           output_dir=str(tmp_path / "out"), counts_csv=str(counts), interval_s=900)

    assert {name: row["state"] for name, row in _states(report).items()} == {
        "near": "lane", "behind": "second_detector_on_the_lane", "far": "no_observed_lane_within_reach"}
    assert (report["source_count_interval_s"], report["count_interval_s"]) == (300, 900)
    # One whole quarter hour of the bound detector; the block with an unknown interval is unknown, not smaller.
    assert Path(report["bound_counts_csv"]).read_text(encoding="utf-8").split() == ["detector_id,begin,end,count", "near,0,900,15"]

    again = sumo_calibrate_lane_detectors(net_file=str(net), detectors_csv=str(detectors), movements_csv=str(movements),
                                          output_dir=str(tmp_path / "out"))
    assert again["status"] == "blocked" and "invalid_request" in again["reason"]
    uneven = sumo_calibrate_lane_detectors(net_file=str(net), detectors_csv=str(detectors), movements_csv=str(movements),
                                           output_dir=str(tmp_path / "uneven"), counts_csv=str(counts), interval_s=700)
    assert uneven["status"] == "blocked" and "multiple" in uneven["reason"]


@needs_sumo
def test_a_detector_beside_the_observed_lanes_keeps_the_detectors_of_that_edge_unbound(net: Path, tmp_path: Path) -> None:
    movements = _movements(tmp_path / "in/movements.csv")
    # A third field five metres to the right of the right lane: the road has a lane there that the table lacks,
    # so the two fields on the observed lanes do not add up to the flow of the edge.
    detectors = _detectors(tmp_path / "in/detectors.csv", [
        ("right", WEST_RIGHT[0] - M_LON, WEST_RIGHT[1], "7"), ("left", WEST_LEFT[0] - M_LON, WEST_LEFT[1], "7"),
        ("third", WEST_RIGHT[0] - M_LON, WEST_RIGHT[1] - 5 * M_LAT, "7"), ("south", J[0], J[1] - 0.0001 + M_LAT, "7")])
    table = _table(tmp_path / "in/with-south.csv", [
        *csv.reader(movements.read_text(encoding="utf-8").splitlines()[1:]), ["7", "s", J[0], J[1] - 0.0001, 0, *NORTH]])

    report = sumo_calibrate_lane_detectors(net_file=str(net), detectors_csv=str(detectors), movements_csv=str(table),
                                           output_dir=str(tmp_path / "out"))

    assert {name: row["state"] for name, row in _states(report).items()} == {
        "right": "edge_with_a_detector_beside_its_lanes", "left": "edge_with_a_detector_beside_its_lanes",
        "third": "beside_the_observed_lanes", "south": "lane"}
    assert (report["status"], report["bound_detectors"], report["beside_within_m"]) == ("measured", 1, 8.0)
    with Path(report["bound_detectors_csv"]).open(encoding="utf-8", newline="") as handle:
        assert [(row["detector_id"], row["edge_id"], row["lane_index"]) for row in csv.DictReader(handle)] == [("south", "s_j", "0")]


@needs_sumo
def test_a_detector_where_a_movement_leaves_the_junction_is_not_taken_for_one_on_an_arriving_lane(net: Path, tmp_path: Path) -> None:
    # A movement of another lane leaves right beside the stop-line point of the lane from the south.
    south = (J[0] + 0.00002, J[1] - 0.0001)
    table = _table(tmp_path / "in/movements.csv", [
        ["7", "s", *south, 0, *NORTH], ["7", "n", J[0] - 0.00002, J[1] + 0.0001, 180, south[0] + 0.8 * M_LON, south[1], 180]])
    detectors = _detectors(tmp_path / "in/detectors.csv", [("exit", south[0] + 0.7 * M_LON, south[1], "7")])

    report = sumo_calibrate_lane_detectors(net_file=str(net), detectors_csv=str(detectors), movements_csv=str(table),
                                           output_dir=str(tmp_path / "out"))

    assert (report["status"], report["reason"]) == ("blocked", "no_detector_binds_to_a_lane")
    assert _states(report)["exit"]["state"] == "nearer_to_where_a_movement_leaves"
    assert not (tmp_path / "out/detectors.csv").exists()


@needs_sumo
def test_a_detector_beside_an_observed_lane_that_has_no_detector_keeps_the_edge_unbound(net: Path, tmp_path: Path) -> None:
    movements = _movements(tmp_path / "in/movements.csv")
    # The left lane has a field; a second field lies five metres to the right of the right lane, which has none.
    detectors = _detectors(tmp_path / "in/detectors.csv", [
        ("left", WEST_LEFT[0] - M_LON, WEST_LEFT[1], "7"), ("third", WEST_RIGHT[0] - M_LON, WEST_RIGHT[1] - 5 * M_LAT, "7")])

    report = sumo_calibrate_lane_detectors(net_file=str(net), detectors_csv=str(detectors), movements_csv=str(movements),
                                           output_dir=str(tmp_path / "out"))

    states = _states(report)
    assert {name: row["state"] for name, row in states.items()} == {
        "left": "edge_with_a_detector_beside_its_lanes", "third": "beside_the_observed_lanes"}
    assert (states["left"]["lane_index"], report["status"], report["reason"]) == ("", "blocked", "no_detector_binds_to_a_lane")


@needs_sumo
def test_of_two_detectors_on_a_lane_the_nearer_one_is_kept_and_only_bound_detectors_set_the_blocks(net: Path, tmp_path: Path) -> None:
    movements = _movements(tmp_path / "in/movements.csv")
    # 14 cm and 6 cm from the lane's point: both are written as 0.1 m, and the nearer one has the later name.
    detectors = _detectors(tmp_path / "in/detectors.csv", [
        ("a_far", WEST_RIGHT[0] - 0.14 * M_LON, WEST_RIGHT[1], "7"), ("z_near", WEST_RIGHT[0] - 0.06 * M_LON, WEST_RIGHT[1], "7"),
        ("away", WEST_RIGHT[0], WEST_RIGHT[1] - 10 * M_LAT, "7")])
    counts = tmp_path / "in/counts.csv"
    # The detector that binds nowhere was read from 150 s on; the blocks of the bound one still start at 0.
    counts.write_text("detector_id,begin,end,count\naway,150,450,99\nz_near,0,300,4\nz_near,300,600,5\nz_near,600,900,6\n",
                      encoding="utf-8")

    report = sumo_calibrate_lane_detectors(net_file=str(net), detectors_csv=str(detectors), movements_csv=str(movements),
                                           output_dir=str(tmp_path / "out"), counts_csv=str(counts), interval_s=900)

    states = _states(report)
    assert (states["a_far"]["distance_m"], states["z_near"]["distance_m"]) == ("0.1", "0.1")
    assert {name: row["state"] for name, row in states.items()} == {
        "a_far": "second_detector_on_the_lane", "z_near": "lane", "away": "no_observed_lane_within_reach"}
    assert (states["a_far"]["lane_index"], states["a_far"]["pos"], states["z_near"]["lane_index"]) == ("", "", "0")
    assert Path(report["bound_counts_csv"]).read_text(encoding="utf-8").split() == ["detector_id,begin,end,count", "z_near,0,900,15"]

    zero = sumo_calibrate_lane_detectors(net_file=str(net), detectors_csv=str(detectors), movements_csv=str(movements),
                                         output_dir=str(tmp_path / "zero"), counts_csv=str(counts), interval_s=0)
    assert zero["status"] == "blocked" and "positive" in zero["reason"]
