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
    monkeypatch.setattr(observed_signals, "_right_of_way", lambda _net: ({("j", east): {west}, ("j", west): {east}}, {}))
    clash = sumo_network_observed_signals(**request, output_dir=str(tmp_path / "out-c2"))
    assert (clash["status"], clash["controllers_left_with_their_programs"]) == (
        "no_effect", {"observed_greens_of_links_that_block_each_other": 1})

    # The through road and the road from the south cross: 30 s of green together is no recorded program.
    monkeypatch.undo()
    north = links[("s_j", "j_n")]
    assert (min(east, north), max(east, north)) in observed_signals._right_of_way(
        __import__("sumolib").net.readNet(str(net), withInternal=False))[1]["j"]
    movements, states = _tables(tmp_path / "e", south_groups=("K3", "K3"))
    crossing = sumo_network_observed_signals(net_file=str(net), movements_csv=str(movements), states_csv=str(states),
                                             output_dir=str(tmp_path / "out-e"), begin=0, end=100)
    assert (crossing["status"], crossing["controllers_left_with_their_programs"]) == (
        "no_effect", {"observed_greens_of_straight_streams_that_cross": 1})

    # The same clash in one of 200 cycles is a fault of the record: the day is replayed, those seconds amber on both.
    rows = []
    for cycle in range(200):
        at, clash_at = 100 * cycle, 20 if cycle == 120 else 50
        rows += [["7", "K1", at + 10, "G"], ["7", "K1", at + 40, "r"], ["7", "K2", at + clash_at, "G"], ["7", "K2", at + 80, "r"]]
    movements, _states = _tables(tmp_path / "f")
    states = _write(tmp_path / "f/states.csv", ["intersection", "signal_group", "time_s", "state"],
                    [["7", "K1", 0, "r"], ["7", "K2", 0, "r"], *rows])
    day = sumo_network_observed_signals(net_file=str(net), movements_csv=str(movements), states_csv=str(states),
                                        output_dir=str(tmp_path / "out-f"), begin=0, end=20000)
    assert (day["status"], day["controllers_replayed"]) == ("measured", 1)
    shown, at = {}, 0.0
    for phase in ET.parse(day["signal_program_file"]).getroot().iter("phase"):
        shown[at] = (phase.get("state")[east], phase.get("state")[north])
        at += float(phase.get("duration"))
    assert ("G", "G") not in shown.values() and shown[12020.0] == ("y", "y") and shown[12040.0] == ("r", "G")
    report = json.loads((tmp_path / "out-f/observed-signals.json").read_text(encoding="utf-8"))
    assert report["controllers"][0]["seconds_of_contradicting_greens_shown_amber"] == 20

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
def test_the_built_program_runs_where_a_group_stays_red_for_minutes(net: Path, tmp_path: Path) -> None:
    movements, _states = _tables(tmp_path / "in")
    rows = []
    for at in [*range(0, 1000, 100), *range(2000, 3000, 100)]:  # nothing is recorded from 1000 to 2000 s
        rows += [["7", "K1", at + 10, "G"], ["7", "K1", at + 40, "r"], ["7", "K2", at + 50, "G"], ["7", "K2", at + 80, "r"]]
    states = _write(tmp_path / "in/gap.csv", ["intersection", "signal_group", "time_s", "state"],
                    [["7", "K1", 0, "r"], ["7", "K2", 0, "r"], *rows])
    report = observed_signals.observed_programs(net_file=net, movements_csv=movements, states_csv=states,
                                                output_dir=tmp_path / "out", begin=0, end=3000)
    links = _links(net)
    east, north = links[("w_j", "j_e")], links[("s_j", "j_n")]
    phases = [(float(phase.get("duration")), phase.get("state")) for phase in ET.parse(report["signal_program_file"]).getroot().iter("phase")]
    assert sum(duration for duration, _state in phases) == 3000
    at, red_since, longest = 0.0, {east: 0.0, north: 0.0}, 0.0
    for duration, state in phases:
        assert not (state[east] == "G" and state[north] == "G")
        for link in red_since:
            if state[link] in "Gg":
                longest, red_since[link] = max(longest, at - red_since[link]), at + duration
        at += duration
    # Both roads get green in the gap as well, and outside it the record is shown as it is.
    assert longest < 300
    controller = json.loads((tmp_path / "out/observed-signals.json").read_text(encoding="utf-8"))["controllers"][0]
    assert controller["seconds_on_the_built_program"] == 1110  # from the last recorded green at 940 s to the next of both at 2050 s


@needs_sumo
def test_a_phase_longer_than_six_digits_keeps_its_duration(net: Path, tmp_path: Path) -> None:
    movements, _states = _tables(tmp_path / "in")
    states = _write(tmp_path / "in/long.csv", ["intersection", "signal_group", "time_s", "state"], [
        ["7", "K1", 0, "G"], ["7", "K1", 100000.04, "r"], ["7", "K1", 100010, "G"], ["7", "K2", 0, "O"]])
    report = observed_signals.observed_programs(net_file=net, movements_csv=movements, states_csv=states,
                                                output_dir=tmp_path / "out", begin=0, end=120000)
    durations = [float(phase.get("duration")) for phase in ET.parse(report["signal_program_file"]).getroot().iter("phase")]
    # The phases fill the window: nothing of a long phase is rounded away.
    assert durations == pytest.approx([100000.04, 9.96, 19990.0], abs=1e-6)


def test_blank_lines_in_the_state_table_are_skipped_and_a_time_that_is_no_number_is_refused(tmp_path: Path) -> None:
    table = tmp_path / "states.csv"
    table.write_text("intersection,signal_group,time_s,state\n\n1,K1,0,G\n\n1,K1,10,r\n\n", encoding="utf-8")
    assert observed_signals.read_states(table) == {("1", "K1"): [(0.0, "G"), (10.0, "r")]}
    table.write_text("intersection,signal_group,time_s,state\n1,K1,nan,G\n", encoding="utf-8")
    with pytest.raises(ValueError, match="finite"):
        observed_signals.read_states(table)


def _split_net(folder: Path, side_road: bool = False) -> Path:
    """One intersection built as two signal nodes: the stop line from the west at ``a``, 20 m before the crossing
    ``j`` with the road from the south. ``side_road`` adds a signalled road into ``j`` that the city has no lanes for."""
    folder.mkdir(parents=True)
    a = (J[0] - 0.00027, J[1])
    nodes = {"w": (8.5300, 47.37), "a": a, "j": J, "e": (8.5366, 47.37), "s": (8.5333, 47.367), "n": (8.5333, 47.373),
             "q": (8.5366, 47.372)}
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{lon}" y="{lat}" type="{"traffic_light" if name in "aj" else "priority"}"/>'
        for name, (lon, lat) in nodes.items()) + "</nodes>", encoding="utf-8")
    edges = [("w", "a"), ("a", "j"), ("s", "j"), ("j", "e"), ("j", "n")] + ([("q", "j")] if side_road else [])
    (folder / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{start}_{end}" from="{start}" to="{end}" numLanes="1" speed="13.9"/>' for start, end in edges) + "</edges>",
        encoding="utf-8")
    stated = '<connection from="w_a" to="a_j"/><connection from="a_j" to="j_e"/><connection from="s_j" to="j_n"/>'
    side = '<connection from="q_j" to="j_n"/>' if side_road else ""
    (folder / "c.con.xml").write_text(f"<connections>{stated}{side}</connections>", encoding="utf-8")
    target = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--connection-files", str(folder / "c.con.xml"), "--proj.utm", "--no-turnarounds",
                    "--output-file", str(target)], check=True, capture_output=True)
    return target


def _split_tables(folder: Path) -> tuple[Path, Path]:
    # The lane from the west has its stop line at a and leaves the intersection east of j; K1 and K2 as in _tables.
    movements = _write(folder / "movements.csv", MOVEMENTS, [
        ["7", "1", J[0] - 0.00030, J[1], 90, *EAST, "K1"], ["7", "2", J[0], J[1] - 0.0001, 0, *NORTH, "K2"]])
    states = _write(folder / "states.csv", ["intersection", "signal_group", "time_s", "state"], [
        ["7", "K1", 0, "r"], ["7", "K1", 10, "G"], ["7", "K1", 40, "y"], ["7", "K1", 43, "r"],
        ["7", "K2", 0, "r"], ["7", "K2", 50, "G"], ["7", "K2", 80, "y"], ["7", "K2", 83, "r"]])
    return movements, states


@needs_sumo
def test_an_intersection_built_as_two_signal_nodes_runs_the_one_recorded_program(tmp_path: Path) -> None:
    net_file = _split_net(tmp_path / "net")
    movements, states = _split_tables(tmp_path / "in")

    report = sumo_network_observed_signals(net_file=str(net_file), movements_csv=str(movements), states_csv=str(states),
                                           output_dir=str(tmp_path / "out"), begin=0, end=100)

    assert (report["status"], report["controllers_replayed"], report["car_links_inside_an_intersection"]) == ("measured", 2, 1)
    assert report["controllers_left_with_their_programs"] == {}
    links = _links(net_file)
    programs = {logic.get("id"): [(float(phase.get("duration")), phase.get("state")) for phase in logic.findall("phase")]
                for logic in ET.parse(report["signal_program_file"]).getroot().findall("tlLogic")}
    # The stop line shows what K1 showed, although the lane's movement leaves the intersection beyond the next node.
    stop_line = links[("w_a", "a_j")]
    assert [(duration, state[stop_line]) for duration, state in programs["a"]] == [(10, "r"), (30, "G"), (3, "y"), (57, "r")]
    # At the crossing the road from the stop line has no signal of its own: open the whole time, never red or amber,
    # while the approach from the south shows K2.
    inside, south = links[("a_j", "j_e")], links[("s_j", "j_n")]
    assert {state[inside] for _duration, state in programs["j"]} <= {"G", "g"}
    assert [state[south] for _duration, state in programs["j"]] == ["r", "G", "y", "r"]
    detail = {row["controller"]: row for row in json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))["controllers"]}
    assert (detail["j"]["links_inside_the_intersection"], detail["j"]["signal_groups"], detail["a"]["links_inside_the_intersection"]) == (1, 1, 0)


@needs_sumo
def test_a_signalled_road_from_outside_without_observed_lanes_still_keeps_the_built_program(tmp_path: Path) -> None:
    net_file = _split_net(tmp_path / "net", side_road=True)
    movements, states = _split_tables(tmp_path / "in")

    report = sumo_network_observed_signals(net_file=str(net_file), movements_csv=str(movements), states_csv=str(states),
                                           output_dir=str(tmp_path / "out"), begin=0, end=100)

    # The road from q is some 290 m long and nobody recorded a signal for it: the crossing is not replayed, the
    # stop line is.
    assert report["controllers_replayed"] == 1
    assert report["controllers_left_with_their_programs"] == {"an_approach_without_observed_lanes": 1}
    assert [logic.get("id") for logic in ET.parse(report["signal_program_file"]).getroot().findall("tlLogic")] == ["a"]


@needs_sumo
def test_two_lanes_on_one_signal_index_cannot_show_two_signal_groups(tmp_path: Path) -> None:
    from astra_sumo.core.lane_movements import controllers_with_lanes_on_one_signal_index

    # Two lanes from the west into two lanes to the east; netconvert is told to give connections with the same
    # states one link index, as an edit does that adds a lane and keeps the programs.
    folder = tmp_path / "net"
    folder.mkdir()
    nodes = {"w": (8.5300, 47.37), "j": J, "e": (8.5366, 47.37), "s": (8.5333, 47.367), "n": (8.5333, 47.373)}
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{lon}" y="{lat}" type="{"traffic_light" if name == "j" else "priority"}"/>'
        for name, (lon, lat) in nodes.items()) + "</nodes>", encoding="utf-8")
    (folder / "e.edg.xml").write_text(
        '<edges><edge id="w_j" from="w" to="j" numLanes="2" speed="13.9"/><edge id="j_e" from="j" to="e" numLanes="2" speed="13.9"/>'
        '<edge id="s_j" from="s" to="j" numLanes="1" speed="13.9"/><edge id="j_n" from="j" to="n" numLanes="1" speed="13.9"/></edges>',
        encoding="utf-8")
    net_file = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--proj.utm", "--no-turnarounds", "--no-left-connections", "--tls.group-signals",
                    "--output-file", str(net_file)], check=True, capture_output=True)
    assert controllers_with_lanes_on_one_signal_index(net_file) == ["j"]

    def run(name: str, right_lane_group: str) -> dict:
        movements = _write(tmp_path / name / "movements.csv", MOVEMENTS, [
            ["7", "1", J[0] - 0.0001, J[1] - 0.00003, 90, *EAST, right_lane_group],
            ["7", "2", J[0] - 0.0001, J[1], 90, *EAST, "K1"], ["7", "3", J[0], J[1] - 0.0001, 0, *NORTH, "K2"]])
        states = _write(tmp_path / name / "states.csv", ["intersection", "signal_group", "time_s", "state"], [
            ["7", group, 0, "r"] for group in ("K1", "K2", "K3")] + [["7", "K1", 10, "G"], ["7", "K3", 20, "G"], ["7", "K1", 40, "r"],
                                                                      ["7", "K3", 45, "r"], ["7", "K2", 50, "G"], ["7", "K2", 80, "r"]])
        return sumo_network_observed_signals(net_file=str(net_file), movements_csv=str(movements), states_csv=str(states),
                                             output_dir=str(tmp_path / name / "out"), begin=0, end=100)

    # Both lanes under one signal group: the shared index shows it. Two groups: nothing is replayed there.
    assert run("same", "K1")["controllers_replayed"] == 1
    apart = run("apart", "K3")
    assert apart["controllers_left_with_their_programs"] == {"lanes_of_two_signal_groups_on_one_signal_index": 1}
    assert apart["status"] == "no_effect"
