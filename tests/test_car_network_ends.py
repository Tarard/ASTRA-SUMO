"""Where roads end, what a joined junction takes and what it leaves, and room in front of a light, on small networks built by netconvert."""

from __future__ import annotations

import math
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.car_network import one_road_for_cars, room
from astra_sumo.core.car_network.ends import BEYOND_M, _who_goes_first, draw_to_the_ends
from astra_sumo.core.car_network.model import Net, Roads, ends_at, line_of, points_of, set_line, tell_ends
from astra_sumo.core.car_network.room import give_room
from astra_sumo.core.car_network.waiting import _stop_lines_in_the_way
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

LIGHT, PLAIN = "traffic_light", "priority"
Nodes = dict[str, tuple[float, float, str]]
Edges = dict[str, tuple[str, str, int]]


def _net(tmp_path: Path, nodes: Nodes, edges: Edges, links: list[tuple[str, int, str, int]] | None = None, shapes: dict[str, str] | None = None) -> Path:
    """One-way roads, drawn to both sides of their line. ``links``: for the roads named; netconvert sets the others."""
    texts = {
        "nod": "<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}" type="{kind}"/>' for n, (x, y, kind) in nodes.items()) + "</nodes>",
        "edg": "<edges>" + "".join(
            f'<edge id="{n}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.89" spreadType="center" disallow="pedestrian"'
            f'{f" shape={chr(34)}{shapes[n]}{chr(34)}" if n in (shapes or {}) else ""}/>' for n, (a, b, lanes) in edges.items()) + "</edges>",
        "con": "<connections>" + "".join(f'<connection from="{a}" fromLane="{i}" to="{b}" toLane="{j}"/>' for a, i, b, j in links or [])
               + "</connections>"}
    for kind, text in texts.items():
        (tmp_path / f"in.{kind}.xml").write_text(text)
    net = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "-x", str(tmp_path / "in.con.xml"),
                        "--no-turnarounds", "true", "--offset.disable-normalization", "true", "-o", str(net)])
    assert done.returncode == 0, done.stderr
    return net


def _open(net: Path) -> Net:
    opened = Net(net, net.with_name("work.net.xml"), 60.0)
    opened.start_places(Roads(opened.root))
    return opened


def _clean(net: Path) -> tuple[dict, Roads]:
    report = one_road_for_cars(net, net.with_name("out.net.xml"))
    assert report["status"] == "measured", report
    return report, Roads(ET.parse(report["file"]).getroot())


def _stop_line(roads: Roads, name: str) -> tuple[float, float]:
    """The middle of the lanes at their end."""
    ends = [points_of(lane.get("shape", ""))[-1] for lane in roads.edges[name].findall("lane")]
    return sum(x for x, _ in ends) / len(ends), sum(y for _, y in ends) / len(ends)


def _fork(tmp_path: Path, metres: float = 40.0) -> Path:
    """A road of three lanes parts ``metres`` before two lights: two lanes go straight on, the right lane bends away slowly."""
    nodes: Nodes = {"w": (-300, 0, PLAIN), "f": (-metres, 0, PLAIN), "a": (0, 0, LIGHT), "b": (0, -12, LIGHT), "e": (300, 0, PLAIN), "s": (300, -60, PLAIN),
                    "n": (0, 300, PLAIN), "z": (0, -300, PLAIN)}
    edges: Edges = {"w_f": ("w", "f", 3), "f_a": ("f", "a", 2), "f_b": ("f", "b", 1), "a_e": ("a", "e", 2), "b_s": ("b", "s", 1), "n_a": ("n", "a", 1),
                    "a_b": ("a", "b", 1), "b_z": ("b", "z", 1)}
    return _net(tmp_path, nodes, edges, [("w_f", 0, "f_b", 0), ("w_f", 1, "f_a", 0), ("w_f", 2, "f_a", 1)])


# ends


def test_a_fork_does_not_cut_the_road_that_runs_on(tmp_path: Path) -> None:
    net = _open(_fork(tmp_path))
    before = Roads(net.root)
    assert ends_at(before, "f")[1].road == "f_a" and ends_at(before, "f")[1].cut_m > 12
    report = draw_to_the_ends(net)
    roads = Roads(net.root)
    assert report["status"] == "measured" and report["roads_drawn_on"] >= 1
    begins = points_of(roads.edges["f_a"].findall("lane")[0].get("shape", ""))[0]
    assert abs(_stop_line(roads, "w_f")[0] - begins[0]) < 1 and roads.length("f_a") > before.length("f_a") + 7  # it begins where the road before ends
    assert roads.links == before.links and roads.lit == before.lit
    assert net.root.get("junctionsEndpointShape") in {"true", "1"}


def test_a_later_netconvert_keeps_the_ends(tmp_path: Path) -> None:
    net = _open(_fork(tmp_path))
    draw_to_the_ends(net)
    was = {name: Roads(net.root).length(name) for name in ("f_a", "f_b", "w_f")}
    net.take(net.convert("--tls.rebuild", "true"))
    assert {name: Roads(net.root).length(name) for name in was} == pytest.approx(was, abs=0.3)


def _joined_arm(tmp_path: Path, metres: float) -> Net:
    """A junction whose road from the west has its line end ``metres`` before the node, as after a join. Its lanes go on to the junction."""
    nodes: Nodes = {"w": (-300, 0, PLAIN), "j": (0, 0, LIGHT), "e": (300, 0, PLAIN), "n": (0, 300, PLAIN), "z": (0, -300, PLAIN)}
    edges: Edges = {"w_j": ("w", "j", 1), "j_w": ("j", "w", 1), "j_e": ("j", "e", 1), "n_j": ("n", "j", 1), "j_z": ("j", "z", 1)}
    net = _open(_net(tmp_path, nodes, edges, shapes={"w_j": f"-300,0 {-metres},0", "j_w": "-4,4 -300,4"}))
    return net


def test_a_stop_line_goes_back_to_the_end_of_its_line(tmp_path: Path) -> None:
    net = _joined_arm(tmp_path, 14.0)
    assert _stop_line(Roads(net.root), "w_j")[0] > -12  # netconvert gives both roads of the arm one common end
    assert draw_to_the_ends(net)["roads_drawn_back"] >= 1
    assert _stop_line(Roads(net.root), "w_j")[0] == pytest.approx(-14, abs=0.3)


def test_lanes_far_beyond_their_line_stay(tmp_path: Path) -> None:
    """More than BEYOND_M: the master has taken a piece of road into the junction, and the lanes show where it was."""
    net = _joined_arm(tmp_path, BEYOND_M + 20)
    was = _stop_line(Roads(net.root), "w_j")
    assert was[0] > -BEYOND_M
    draw_to_the_ends(net)
    assert math.dist(_stop_line(Roads(net.root), "w_j"), was) < 0.5


def _beside(tmp_path: Path, kind: str, south: float = -80.0, west: float = -280.0) -> Net:
    """A side road joins beside the main road, and some of its cars turn back into the other half of that: so the main road ends early, and its cars
    drive the last metres inside the junction, just where the side road would end."""
    nodes: Nodes = {"w": (-300, 0, PLAIN), "j": (0, 0, kind), "e": (300, 0, PLAIN), "s": (west, south, PLAIN)}
    edges: Edges = {"main": ("w", "j", 2), "back": ("j", "w", 1), "side": ("s", "j", 1), "on": ("j", "e", 2)}
    return _open(_net(tmp_path, nodes, edges, [("main", 0, "on", 0), ("main", 1, "on", 1), ("side", 0, "on", 0), ("side", 0, "back", 0)],
                      {"back": "0,6 -300,6"}))


@pytest.mark.parametrize("kind, south, metres", [(PLAIN, -80.0, 2.0), (LIGHT, -100.0, -1.0)])
def test_a_road_that_has_to_wait_is_not_drawn_on_over_the_way_of_those_who_go_first(tmp_path: Path, kind: str, south: float, metres: float) -> None:
    net = _beside(tmp_path, kind, south)
    was = Roads(net.root)
    draw_to_the_ends(net)
    roads = Roads(net.root)
    assert roads.length("side") > was.length("side") + metres  # it is drawn on as far as it is clear; at a light it stays
    assert _stop_line(roads, "main")[0] < -8 and not _stop_lines_in_the_way(net)


@pytest.mark.parametrize("kind, waits", [(PLAIN, False), (LIGHT, True)])
def test_at_a_light_the_main_road_waits_as_well(tmp_path: Path, kind: str, waits: bool) -> None:
    net = _beside(tmp_path, kind)
    first = _who_goes_first(net, Roads(net.root))
    assert ("main", 0, "on", 0) in first["side"] and (("side", 0, "on", 0) in first["main"]) == waits


def test_where_one_road_has_an_end_of_its_own_all_get_one(tmp_path: Path) -> None:
    """netconvert stretches a road without one by tens of metres when it meets one with."""
    net = _open(_net(tmp_path, {"a": (-200, 0, PLAIN), "m": (0, 0, PLAIN), "b": (200, 8, PLAIN)}, {"a_m": ("a", "m", 2), "m_b": ("m", "b", 1)}))
    roads = Roads(net.root)
    line = line_of(roads, "a_m")
    set_line(roads.edges["a_m"], [*line[:-1], (line[-1][0] - 5, line[-1][1])])
    net.keep_ends()
    net.take(net.convert())
    roads = Roads(net.root)
    assert {end.told for end in ends_at(roads, "m")} == {True}
    assert roads.length("a_m") == pytest.approx(195, abs=1) and roads.length("m_b") < 201


@pytest.mark.parametrize("gap", [0.0, 8.0])
def test_a_two_way_road_is_not_cut_where_it_goes_on_through_a_light(tmp_path: Path, gap: float) -> None:
    """A foot crossing with a light (An der Alster, Hamburg). The lines of the two directions are not quite the same on the east side;
    netconvert cut both roads 35 m before the light, where the edges of their lanes meet, once their ends were told."""
    net = _open(_net(tmp_path, {"w": (-45.3, -26.3, PLAIN), "m": (3, -4.7, LIGHT), "e": (75.3, 37.1, PLAIN)},
                     {"w_m": ("w", "m", 2), "m_w": ("m", "w", 2), "m_e": ("m", "e", 2), "e_m": ("e", "m", 2)}))
    roads = Roads(net.root)
    x, y = 0.1 + gap * 0.897, 0.1 + gap * 0.441
    lines = {"w_m": [(-45.3, -26.3), (-31.8, -17.4), (-0.1, 0)], "m_w": [(-0.1, 0), (-31.8, -17.4), (-45.3, -26.3)],
             "m_e": [(x, y), (65, 32), (75.3, 37.1)], "e_m": [(75.3, 37.1), (x, y)]}
    for name, line in lines.items():
        set_line(roads.edges[name], line)
        roads.edges[name].set("spreadType", "right")
    net.keep_ends()
    for options in ([], ["--tls.rebuild", "true"]):
        net.take(net.convert(*options))
        drawn = Roads(net.root)
        assert {name: drawn.length(name) for name in lines} == pytest.approx(
            {name: sum(map(math.dist, line, line[1:])) for name, line in lines.items()}, abs=1.5)


def test_tell_ends_writes_the_drawn_end_or_the_one_asked_for(tmp_path: Path) -> None:
    roads = Roads(ET.parse(_fork(tmp_path)).getroot())
    drawn = {(end.road, end.last): end.cut_m for end in ends_at(roads, "a")}
    tell_ends(roads, ["a"], {("f_a", True): 3.0})
    assert math.dist(line_of(roads, "f_a")[-1], roads.place["a"]) == pytest.approx(3.0, abs=0.01)
    assert math.dist(line_of(roads, "a_e")[0], roads.place["a"]) == pytest.approx(drawn["a_e", False], abs=0.05)


# what a join takes and what it leaves


def _side_street_at_the_light(tmp_path: Path, metres: float = 9.0) -> Path:
    """A side street enters a road so close before the light that no car has room between them."""
    nodes: Nodes = {"w": (-300, 0, PLAIN), "t": (-metres, 0, PLAIN), "j": (0, 0, LIGHT), "e": (300, 0, PLAIN), "n": (0, 300, PLAIN), "z": (0, -300, PLAIN),
                    "s": (-metres, -200, PLAIN)}
    edges: Edges = {"w_t": ("w", "t", 1), "t_j": ("t", "j", 1), "j_e": ("j", "e", 1), "n_j": ("n", "j", 1), "j_z": ("j", "z", 1), "s_t": ("s", "t", 1)}
    return _net(tmp_path, nodes, edges)


def test_in_a_joined_junction_every_link_keeps_its_own_light_or_none(tmp_path: Path) -> None:
    _report, roads = _clean(_side_street_at_the_light(tmp_path))
    (junction,) = {roads.end("w_t"), roads.end("s_t"), roads.end("n_j")}  # one place
    lit = {name for name, _lane, _to, _at in roads.lit}
    assert junction in roads.lights and lit == {"w_t", "n_j"}  # the road has its light a few metres further on, the side street has none
    assert set(roads.ways["s_t"]) == set(roads.ways["w_t"]) == {"j_e", "j_z"}


def test_a_light_is_kept_without_one_by_a_later_netconvert(tmp_path: Path) -> None:
    report, before = _clean(_side_street_at_the_light(tmp_path))
    net = _open(Path(report["file"]))
    net.take(net.convert("--tls.rebuild", "true"))
    assert Roads(net.root).lit == before.lit


def test_a_road_goes_on_over_its_own_piece_up_to_its_light(tmp_path: Path) -> None:
    """8 m before the stop line only the speed changes. The join of the stop line with the junction must not take these metres from the road."""
    nodes: Nodes = {"w": (-300, 0, PLAIN), "k": (-28, 0, PLAIN), "s": (-22, 0, LIGHT), "j": (-9, 0, LIGHT), "e": (300, 0, PLAIN), "n": (-9, 300, PLAIN),
                    "z": (-9, -300, PLAIN)}
    edges: Edges = {"w_k": ("w", "k", 1), "k_s": ("k", "s", 2), "s_j": ("s", "j", 2), "j_e": ("j", "e", 1), "n_j": ("n", "j", 1), "j_z": ("j", "z", 1)}
    report, roads = _clean(_net(tmp_path, nodes, edges, [("w_k", 0, "k_s", 0), ("w_k", 0, "k_s", 1)]))
    assert report["junctions"]["junctions_joined"] == 1
    (name,) = {name for name in roads.edges if roads.end(name) == roads.end("n_j")} - {"n_j"}
    assert _stop_line(roads, name)[0] == pytest.approx(-22, abs=4)


def test_a_stream_that_passes_a_joined_place_twice_is_not_cut(tmp_path: Path) -> None:
    """The master has joined both ends of a short road in the middle of a street: the street leaves the place where it came in."""
    nodes: Nodes = {"w": (-300, 0, PLAIN), "a": (6, -5, LIGHT), "b": (6, 5, PLAIN), "e": (300, 0, PLAIN), "n": (6, 300, PLAIN), "z": (6, -300, PLAIN)}
    edges: Edges = {"w_a": ("w", "a", 1), "a_b": ("a", "b", 1), "b_a": ("b", "a", 1), "a_e": ("a", "e", 1), "n_b": ("n", "b", 1), "a_z": ("a", "z", 1)}
    links = [("w_a", 0, "a_b", 0), ("a_b", 0, "b_a", 0), ("b_a", 0, "a_e", 0), ("n_b", 0, "b_a", 0), ("b_a", 0, "a_z", 0)]
    net = _net(tmp_path, nodes, edges, links, {"w_a": "-300,0 0,0", "a_b": "0,0 6,0", "b_a": "6,0 12,0", "a_e": "12,0 300,0"})
    report, roads = _clean(net)
    assert "a_e" in roads.ways["w_a"]
    # No link of the old light is left, and it has a program all the same.
    assert roads.lights == {roads.end("w_a")} == {light.get("id") for light in ET.parse(report["file"]).getroot().iter("tlLogic")}


# room in front of a light


@pytest.mark.parametrize("fork", [False, True])
def test_a_place_just_before_a_light_is_moved_back(tmp_path: Path, fork: bool) -> None:
    """17 m before the light a side street enters, or a slip road leaves. The stop line and the lights stay."""
    other = {"t_s": ("t", "s", 1)} if fork else {"s_t": ("s", "t", 1)}
    nodes: Nodes = {"w": (-300, 0, PLAIN), "t": (-17, 0, PLAIN), "j": (0, 0, LIGHT), "e": (300, 0, PLAIN), "n": (0, 300, PLAIN), "z": (0, -300, PLAIN),
                    "s": (-60, -200, PLAIN)}
    edges: Edges = {"w_t": ("w", "t", 1), "t_j": ("t", "j", 1), "j_e": ("j", "e", 1), "n_j": ("n", "j", 1), "j_z": ("j", "z", 1), **other}
    net = _open(_net(tmp_path, nodes, edges))
    before = Roads(net.root)
    assert 5.1 < before.length("t_j") < 15
    report = give_room(net)
    roads = Roads(net.root)
    assert (report["status"], report["places_moved"]) == ("measured", 1) and report["furthest_m"] <= 10
    assert roads.length("t_j") >= 15 and roads.length("t_j") < 17
    assert math.dist(_stop_line(roads, "t_j"), _stop_line(before, "t_j")) < 0.3
    assert roads.links == before.links and roads.lit == before.lit and roads.lights == before.lights


def _two_lights_and_a_parting(tmp_path: Path) -> Net:
    """A two-way road parts into two carriageways at p, between the light a in the east and a stop line b in the west, each about 16 m away."""
    nodes: Nodes = {"o": (-300, -4, PLAIN), "p": (0, 0, PLAIN), "a": (17, 0, LIGHT), "e": (300, 0, PLAIN), "n": (17, 200, PLAIN), "z": (17, -200, PLAIN),
                    "b": (-16, 4, LIGHT), "v": (-300, 4, PLAIN)}
    edges: Edges = {"o_p": ("o", "p", 1), "p_a": ("p", "a", 1), "a_p": ("a", "p", 1), "p_b": ("p", "b", 1), "b_v": ("b", "v", 1), "a_e": ("a", "e", 1),
                    "e_a": ("e", "a", 1), "n_a": ("n", "a", 1), "a_z": ("a", "z", 1)}
    return _open(_net(tmp_path, nodes, edges, [("o_p", 0, "p_a", 0), ("a_p", 0, "p_b", 0)]))


def test_two_lights_that_pull_at_one_place_both_get_room(tmp_path: Path) -> None:
    net = _two_lights_and_a_parting(tmp_path)
    assert Roads(net.root).length("p_a") < 15
    give_room(net)
    roads = Roads(net.root)
    assert roads.length("p_a") >= 15 and roads.length("p_b") >= 15


def test_a_move_that_takes_room_from_another_light_is_not_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _two_lights_and_a_parting(tmp_path)
    monkeypatch.setattr(room, "_plan", lambda _roads: ({"p": (5.0, "p_b", "a_p")}, []))  # towards a
    was = ET.tostring(net.root)
    report = give_room(net)
    assert report["status"] == "no_effect" and ["p", "a light would have less room"] in report["left"] and ET.tostring(net.root) == was


def test_an_end_of_the_network_just_before_a_light_is_moved_outward(tmp_path: Path) -> None:
    nodes: Nodes = {"w": (-14, 0, PLAIN), "j": (0, 0, LIGHT), "e": (300, 0, PLAIN), "n": (0, 300, PLAIN), "z": (0, -300, PLAIN)}
    net = _open(_net(tmp_path, nodes, {"w_j": ("w", "j", 1), "j_e": ("j", "e", 1), "n_j": ("n", "j", 1), "j_z": ("j", "z", 1)}))
    was = Roads(net.root)
    assert was.length("w_j") < 15
    assert give_room(net)["ends_of_the_network_moved"] >= 1
    roads = Roads(net.root)
    assert roads.length("w_j") >= 15 and roads.place["w"][0] < -14
    assert math.dist(_stop_line(roads, "w_j"), _stop_line(was, "w_j")) < 0.3


def test_an_end_of_the_network_is_not_moved_onto_another_road(tmp_path: Path) -> None:
    """The build was cut off 14 m before the light, and the main road beside it runs 20 m before it."""
    nodes: Nodes = {"w": (-14, 0, PLAIN), "j": (0, 0, LIGHT), "e": (300, 0, PLAIN), "n": (0, 300, PLAIN), "z": (0, -300, PLAIN),
                    "a": (-20, 300, PLAIN), "b": (-20, -300, PLAIN)}
    net = _open(_net(tmp_path, nodes, {"w_j": ("w", "j", 1), "j_e": ("j", "e", 1), "n_j": ("n", "j", 1), "j_z": ("j", "z", 1), "a_b": ("a", "b", 1),
                                       "b_a": ("b", "a", 1)}))
    was = ET.tostring(net.root)
    report = give_room(net)
    assert [row[::2] for row in report["left"]] == [["w_j", "another road lies in front of the end of the network"]] and ET.tostring(net.root) == was


@pytest.mark.parametrize("case, reason", [
    ("two lights", "another light"), ("corner", "no road runs straight on to it"), ("far", "too much is missing"),
    ("short road", "the road before is too short"), ("other direction", "the other direction of the road before would be short")])
def test_a_road_that_cannot_get_room_is_named_with_the_reason(tmp_path: Path, case: str, reason: str) -> None:
    at = 12.0 if case == "far" else 17.0
    nodes: Nodes = {"w": (-300, 0, PLAIN), "t": (-at, 0, LIGHT if case == "two lights" else PLAIN), "j": (0, 0, LIGHT), "e": (300, 0, PLAIN),
                    "n": (0, 300, PLAIN), "z": (0, -300, PLAIN), "s": (-at, -200, PLAIN), "u": (-at, 200, PLAIN)}
    edges: Edges = {"t_j": ("t", "j", 1), "j_e": ("j", "e", 1), "n_j": ("n", "j", 1), "j_z": ("j", "z", 1), "s_t": ("s", "t", 1)}
    if case == "corner":
        edges["u_t"] = "u", "t", 1
    elif case == "short road":  # the next side street is 20 m behind
        nodes |= {"v": (-at - 20, 0, PLAIN), "x": (-at - 20, 200, PLAIN)}
        edges |= {"w_v": ("w", "v", 1), "v_t": ("v", "t", 1), "x_v": ("x", "v", 1)}
    elif case == "other direction":  # it leads to a light of its own, 34 m away
        nodes |= {"w": (-at - 34, 0, LIGHT), "q": (-300, 0, PLAIN), "x": (-at - 34, 200, PLAIN)}
        edges |= {"q_w": ("q", "w", 1), "w_t": ("w", "t", 1), "t_w": ("t", "w", 1), "w_q": ("w", "q", 1), "x_w": ("x", "w", 1)}
    else:
        edges["w_t"] = "w", "t", 1
    net = _open(_net(tmp_path, nodes, edges))
    was = ET.tostring(net.root)
    left = {row[0]: row[2] for row in give_room(net)["left"]}
    assert left.get("t_j") == reason, left
    if case != "other direction":
        assert ET.tostring(net.root) == was
