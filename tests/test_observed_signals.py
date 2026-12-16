from __future__ import annotations

import csv
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from astra_sumo.core import observed_signals
from astra_sumo.sources.hamburg_signals import write_hamburg_signal_states
from astra_sumo.tools.source_tools import sumo_network_observed_signals

needs_sumo = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
J = (8.5333, 47.37)
MOVEMENTS = ["intersection", "lane", "lon", "lat", "heading_deg", "exit_lon", "exit_lat", "exit_heading_deg", "signal_group"]
EAST, WEST, NORTH = (J[0] + 0.00015, J[1], 90), (J[0] - 0.00015, J[1], 270), (J[0], J[1] + 0.0001, 0)


@pytest.fixture
def net(tmp_path: Path) -> Path:
    """A signalised crossing of two one-way roads: west to east, and south to north with a left turn to the west."""
    folder = tmp_path / "net"
    folder.mkdir()
    nodes = {"w": (8.5300, 47.37), "j": J, "e": (8.5366, 47.37), "s": (8.5333, 47.367), "n": (8.5333, 47.373), "x": (8.5280, 47.37)}
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{lon}" y="{lat}" type="{"traffic_light" if name == "j" else "priority"}"/>'
        for name, (lon, lat) in nodes.items()) + "</nodes>", encoding="utf-8")
    (folder / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}_{b}" from="{a}" to="{b}" numLanes="1" speed="13.9"/>'
        for a, b in (("w", "j"), ("s", "j"), ("j", "e"), ("j", "n"), ("j", "x"))) + "</edges>", encoding="utf-8")
    (folder / "c.con.xml").write_text('<connections><connection from="w_j" to="j_e"/><connection from="s_j" to="j_n"/>'
                                      '<connection from="s_j" to="j_x"/></connections>', encoding="utf-8")
    target = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--connection-files", str(folder / "c.con.xml"), "--proj.utm", "--no-turnarounds",
                    "--output-file", str(target)], check=True, capture_output=True)
    return target


def _write(path: Path, header: list[str], rows: list[list[object]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def _tables(folder: Path, south_groups: tuple[str, str] = ("K2", "K2")) -> tuple[Path, Path]:
    movements = _write(folder / "movements.csv", MOVEMENTS, [
        ["7", "1", J[0] - 0.0001, J[1], 90, *EAST, "K1"],
        ["7", "2", J[0], J[1] - 0.0001, 0, *NORTH, south_groups[0]],
        ["7", "2", J[0], J[1] - 0.0001, 0, *WEST, south_groups[1]]])
    # K1 is green from 10 to 40 s, K2 from 50 to 80 s, K3 never; amber after each green.
    states = _write(folder / "states.csv", ["intersection", "signal_group", "time_s", "state"], [
        ["7", "K1", 0, "r"], ["7", "K1", 10, "G"], ["7", "K1", 40, "y"], ["7", "K1", 43, "r"],
        ["7", "K2", 0, "r"], ["7", "K2", 50, "G"], ["7", "K2", 80, "y"], ["7", "K2", 83, "r"], ["7", "K2", 83, "r"],
        ["7", "K3", 0, "r"], ["7", "K3", 10, "G"]])
    return movements, states


def _links(net_file: Path) -> dict[tuple[str, str], int]:
    return {(element.get("from"), element.get("to")): int(element.get("linkIndex"))
            for element in ET.parse(net_file).getroot().iter("connection") if element.get("tl")}


@needs_sumo
def test_a_junction_whose_links_all_find_their_group_gets_the_recorded_program(net: Path, tmp_path: Path) -> None:
    movements, states = _tables(tmp_path / "in")
    report = sumo_network_observed_signals(net_file=str(net), movements_csv=str(movements), states_csv=str(states),
                                           output_dir=str(tmp_path / "out"), begin=0, end=100)

    assert (report["status"], report["controllers_replayed"], report["car_links_replayed"]) == ("measured", 1, 3)
    logic = ET.parse(report["signal_program_file"]).getroot().find("tlLogic")
    phases = [(float(phase.get("duration")), phase.get("state")) for phase in logic.findall("phase")]
    links = _links(net)
    east, north, west = links[("w_j", "j_e")], links[("s_j", "j_n")], links[("s_j", "j_x")]
    # One state line per interval between two switches of any group, for the whole window, nothing added.
    assert [duration for duration, _state in phases] == [10, 30, 3, 7, 30, 3, 17]
    assert [state[east] for _duration, state in phases] == ["r", "G", "y", "r", "r", "r", "r"]
    assert [state[north].upper() for _duration, state in phases] == ["R", "R", "R", "R", "G", "Y", "R"]
    assert [state[west] for _d, state in phases] == [state[north] for _d, state in phases]
    assert (logic.get("id"), logic.get("type"), logic.get("programID")) == ("j", "static", "observed")
    row = json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))["controllers"][0]
    assert {link["signal_group"]: link["observed_green_share"] for link in row["links"]} == {"7|K1": 0.3, "7|K2": 0.3}
    # SUMO runs the program in place of the one the network has.
    done = subprocess.run(["sumo", "-n", str(net), "-a", report["signal_program_file"], "--end", "5", "--no-step-log"],
                          capture_output=True, text=True)
    assert done.returncode == 0 and "Error" not in done.stderr


@needs_sumo
def test_a_junction_keeps_its_program_when_a_link_finds_no_group_or_blocking_links_are_green_together(
        net: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The lane from the south has two groups and only one of its two movements is in the table.
    movements, states = _tables(tmp_path / "a")
    rows = list(csv.reader(movements.open(encoding="utf-8")))
    _write(movements, rows[0], [rows[1], rows[2]])
    whole = sumo_network_observed_signals(net_file=str(net), movements_csv=str(movements), states_csv=str(states),
                                          output_dir=str(tmp_path / "out-a"))
    assert whole["controllers_replayed"] == 1  # one group on the lane: its other connection takes it

    movements, states = _tables(tmp_path / "b", south_groups=("K2", "K9"))
    missing = sumo_network_observed_signals(net_file=str(net), movements_csv=str(movements), states_csv=str(states),
                                            output_dir=str(tmp_path / "out-b"))
    assert (missing["status"], missing["controllers_left_with_their_programs"]) == (
        "no_effect", {"a_signal_group_without_states": 1})
    assert not (tmp_path / "out-b/observed-signals.add.xml").exists()

    # K3 is green while K1 is. As built, one of the two yields to the other: that one gets the minor green.
    movements, states = _tables(tmp_path / "c", south_groups=("K2", "K3"))
    request = {"net_file": str(net), "movements_csv": str(movements), "states_csv": str(states), "begin": 0, "end": 100}
    permitted = sumo_network_observed_signals(**request, output_dir=str(tmp_path / "out-c"))
    links = _links(net)
    east, west = links[("w_j", "j_e")], links[("s_j", "j_x")]
    together = [phase.get("state") for phase in ET.parse(permitted["signal_program_file"]).getroot().iter("phase")][1]
    assert sorted([together[east], together[west]]) == ["G", "g"]
    # Were the two to block each other in the junction, the groups cannot be right and the junction keeps its program.
    monkeypatch.setattr(observed_signals, "_right_of_way", lambda _net: {("j", east): {west}, ("j", west): {east}})
    clash = sumo_network_observed_signals(**request, output_dir=str(tmp_path / "out-c2"))
    assert (clash["status"], clash["controllers_left_with_their_programs"]) == (
        "no_effect", {"observed_greens_of_links_that_block_each_other": 1})

    bad = _write(tmp_path / "d/states.csv", ["intersection", "signal_group", "time_s", "state"], [["7", "K1", 0, "green"]])
    blocked = sumo_network_observed_signals(net_file=str(net), movements_csv=str(movements), states_csv=str(bad),
                                            output_dir=str(tmp_path / "out-d"))
    assert blocked["status"] == "blocked" and "green" in blocked["reason"]


class _Service:
    def __init__(self) -> None:
        self.requests: list[str] = []

    def collection(self, path: str, *, params: dict[str, object]):
        self.requests.append(path)
        if path == "Datastreams":
            def stream(number: int, group: str, kind: str, node: str = "7") -> dict:
                return {"@iot.id": number, "properties": {"signalGroupID": group},
                        "Thing": {"properties": {"trafficLightsID": node, "laneType": kind}}}
            return [stream(3, "K1", "KFZ"), stream(1, "K1", "KFZ/Bus"), stream(2, "F1", "Fußgänger"), stream(4, "K2", "KFZ")], [], [
                "https://example.invalid/Datastreams"]
        values = {"Datastreams(1)/Observations": [("2026-12-08T05:00:10Z", 4), ("2026-12-08T05:00:11Z", 3),
                                                  ("2026-12-08T05:00:11Z", 3), ("2026-12-08T05:00:30Z", 9),
                                                  ("2026-12-08T05:00:40Z", 2), ("2026-12-08T05:00:43Z", 1)],
                  "Datastreams(4)/Observations": [("2026-12-08T05:00:00Z", 0), ("2026-12-08T05:00:20Z", 6)]}[path]
        return [{"phenomenonTime": stamp, "result": value} for stamp, value in values], [], ["https://example.invalid/" + path]


def test_hamburg_signal_states_are_one_row_per_switch_of_a_car_group(tmp_path: Path) -> None:
    service = _Service()
    report = write_hamburg_signal_states(output_dir=tmp_path / "out", bbox="9.9,53.5,10.1,53.6",
                                         window_begin="2026-12-08T06:00", window_end="2026-12-08T07:00", client=service)
    # One stream per group (the lowest id), no pedestrian group; second 0 is 06:00 local, 05:00 UTC in winter.
    assert service.requests == ["Datastreams", "Datastreams(1)/Observations", "Datastreams(4)/Observations"]
    rows = list(csv.reader((tmp_path / "out/signal-states.csv").open(encoding="utf-8")))
    assert rows[1:] == [["7", "K1", "10", "u"], ["7", "K1", "11", "G"], ["7", "K1", "40", "y"], ["7", "K1", "43", "r"],
                        ["7", "K2", "0", "O"], ["7", "K2", "20", "G"]]
    assert (report["signal_groups"], report["switches"], report["signal_groups_without_a_state_in_the_window"]) == (2, 6, 0)
    assert "dl-de/by-2-0" in json.loads((tmp_path / "out/source.json").read_text(encoding="utf-8"))["source"]


@needs_sumo
def test_a_junction_that_cannot_be_replayed_can_take_the_observed_green_shares_on_its_own_phases(
        net: Path, tmp_path: Path) -> None:
    # The city has two lanes from the west where the network has one: no replay. Each cycle of 100 s gives the
    # west 60 s of green and the south 20 s.
    movements = _write(tmp_path / "in/movements.csv", MOVEMENTS, [
        ["7", "1", J[0] - 0.0001, J[1] - 0.00002, 90, *EAST, "K1"], ["7", "1b", J[0] - 0.0001, J[1] + 0.00002, 90, *EAST, "K1"],
        ["7", "2", J[0], J[1] - 0.0001, 0, *NORTH, "K2"], ["7", "2", J[0], J[1] - 0.0001, 0, *WEST, "K2"]])
    rows = []
    for cycle in range(36):
        start = 100 * cycle
        rows += [["7", "K1", start, "G"], ["7", "K1", start + 60, "r"], ["7", "K2", start, "r"], ["7", "K2", start + 70, "G"],
                 ["7", "K2", start + 90, "r"]]
    states = _write(tmp_path / "in/states.csv", ["intersection", "signal_group", "time_s", "state"], rows)
    request = {"net_file": str(net), "movements_csv": str(movements), "states_csv": str(states), "begin": 0, "end": 3600}
    without = sumo_network_observed_signals(**request, output_dir=str(tmp_path / "out"))
    assert (without["status"], without["controllers_left_with_their_programs"]) == (
        "no_effect", {"an_approach_with_another_lane_count": 1})

    report = sumo_network_observed_signals(**request, output_dir=str(tmp_path / "out-splits"), splits=True)
    assert (report["status"], report["controllers_replayed"], report["controllers_with_observed_splits"]) == ("measured", 0, 1)
    built = [(float(phase.get("duration")), phase.get("state")) for phase in ET.parse(net).getroot().find("tlLogic")]
    logic = ET.parse(report["signal_program_file"]).getroot().find("tlLogic")
    fitted = [(float(phase.get("duration")), phase.get("state")) for phase in logic.findall("phase")]
    assert (logic.get("id"), logic.get("programID"), logic.get("type")) == ("j", "observed_splits", "static")
    # The phases of the network in their order, cycle after cycle up to the end of the window; only durations differ.
    assert [state for _duration, state in fitted[:len(built)]] == [state for _duration, state in built]
    assert sum(duration for duration, _state in fitted) == pytest.approx(3600, abs=0.5)
    assert sum(duration for duration, _state in fitted[:len(built)]) == pytest.approx(sum(d for d, _s in built), abs=0.5)
    row = json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))["split_controllers"][0]
    by_edge = {item["edge_id"]: item for item in row["approach_rows"]}
    assert by_edge["w_j"]["observed_green_share"][0] == pytest.approx(0.6) and by_edge["s_j"]["observed_green_share"][0] == pytest.approx(0.2)
    for edge_id in ("w_j", "s_j"):
        item = by_edge[edge_id]
        assert abs(item["fitted_green_share"][0] - item["observed_green_share"][0]) < abs(
            item["built_green_share"] - item["observed_green_share"][0])
    assert row["mean_green_share_error_fitted"] < row["mean_green_share_error_built"]
    assert row["replay_not_possible_because"] == "an_approach_with_another_lane_count"
    done = subprocess.run(["sumo", "-n", str(net), "-a", report["signal_program_file"], "--end", "5", "--no-step-log"],
                          capture_output=True, text=True)
    assert done.returncode == 0 and "Error" not in done.stderr


@needs_sumo
def test_an_approach_with_another_lane_count_is_replayed_by_movement_when_each_exit_has_one_group(
        net: Path, tmp_path: Path) -> None:
    # Two observed lanes from the west on one network lane, both of group K1 into the same road.
    two = [["7", "1", J[0] - 0.0001, J[1] - 0.00002, 90, *EAST, "K1"], ["7", "1b", J[0] - 0.0001, J[1] + 0.00002, 90, *EAST, "K1"]]
    south = [["7", "2", J[0], J[1] - 0.0001, 0, *NORTH, "K2"], ["7", "2", J[0], J[1] - 0.0001, 0, *WEST, "K2"]]
    _movements, states = _tables(tmp_path / "in")
    movements = _write(tmp_path / "in/two.csv", MOVEMENTS, two + south)
    request = {"net_file": str(net), "movements_csv": str(movements), "states_csv": str(states), "begin": 0, "end": 100}
    strict = sumo_network_observed_signals(**request, output_dir=str(tmp_path / "strict"))
    assert strict["controllers_left_with_their_programs"] == {"an_approach_with_another_lane_count": 1}
    loose = sumo_network_observed_signals(**request, output_dir=str(tmp_path / "loose"), by_movement=True)
    assert (loose["status"], loose["controllers_replayed"], loose["controllers_replayed_by_movement"]) == ("measured", 1, 1)
    row = json.loads(Path(loose["report_file"]).read_text(encoding="utf-8"))["controllers"][0]
    assert row["matched"] == "by_movement"
    east = _links(net)[("w_j", "j_e")]
    states_of_east = [phase.get("state")[east] for phase in ET.parse(loose["signal_program_file"]).getroot().iter("phase")]
    assert states_of_east == ["r", "G", "y", "r", "r", "r", "r"]

    # Two groups for the one exit (a lane with a phase of its own): the network cannot say which lane is which.
    two[1][-1] = "K3"
    mixed = _write(tmp_path / "in/mixed.csv", MOVEMENTS, two + south)
    unsure = sumo_network_observed_signals(**{**request, "movements_csv": str(mixed)}, output_dir=str(tmp_path / "unsure"),
                                           by_movement=True)
    assert unsure["controllers_left_with_their_programs"] == {"a_connection_without_one_signal_group": 1}
