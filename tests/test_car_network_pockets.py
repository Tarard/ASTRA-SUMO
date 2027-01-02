"""Lanes begin in time before a light and right at a junction behind it, on small networks built by netconvert."""

from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.car_network import one_road_for_cars, pockets
from astra_sumo.core.car_network.model import Net, Roads, cars_only
from astra_sumo.core.car_network.pockets import has_lanes_of_its_own, settle_lanes
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

Lanes = str  # from right to left: ``c`` for cars, ``b`` for buses
SIDE = {"n": (0, 300, "priority"), "z": (0, -300, "priority")}
CROSSING = {"n_j": ("n", "j", "c", ""), "j_z": ("j", "z", "c", "")}


def _net(tmp_path: Path, nodes: dict[str, tuple[float, float, str]], roads: dict[str, tuple[str, str, Lanes, str]],
         links: list[tuple[str, int, str, int]]) -> Net:
    """``roads``: from, to, lanes and further attributes. ``links``: only for the roads named; netconvert sets the others."""
    lane = {"c": 'disallow="pedestrian"', "b": 'allow="bus"'}
    texts = {
        "nod": "<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}" type="{kind}"/>' for n, (x, y, kind) in nodes.items()) + "</nodes>",
        "edg": "<edges>" + "".join(
            f'<edge id="{n}" from="{a}" to="{b}" numLanes="{len(lanes)}" spreadType="{"right" if "right" in more else "center"}"'
            f'{"" if "speed" in more else " speed=" + chr(34) + "13.89" + chr(34)} {more.replace("right", "")}>'
            + "".join(f'<lane index="{index}" {lane[kind]}/>' for index, kind in enumerate(lanes)) + "</edge>"
            for n, (a, b, lanes, more) in roads.items()) + "</edges>",
        "con": "<connections>" + "".join(f'<connection from="{a}" fromLane="{i}" to="{b}" toLane="{j}"/>' for a, i, b, j in links)
               + "</connections>"}
    for kind, text in texts.items():
        (tmp_path / f"in.{kind}.xml").write_text(text)
    file = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "-x",
                        str(tmp_path / "in.con.xml"), "--no-turnarounds", "true", "--offset.disable-normalization", "true", "-o", str(file)])
    assert done.returncode == 0, done.stderr
    net = Net(file, tmp_path / "work.net.xml", 60.0)
    cars_only(net.root)
    net.start_places(Roads(net.root))
    return net


def _before_a_light(tmp_path: Path, metres: float = 12.0, *, pieces: dict[str, float] | None = None, lanes: Lanes = "cc",
                    light: str = "traffic_light", extra: tuple[dict, dict, list] = ({}, {}, [])) -> Net:
    """A road of one lane from the west, 300 m long, whose second lane begins at ``k``, ``metres`` before the light at ``j``.
    ``pieces``: further nodes that only cut the road, and how far before the light they lie."""
    nodes = {"w": (-300, 0, "priority"), "k": (-metres, 0, "priority"), "j": (0, 0, light), "e": (300, 0, "priority"), **SIDE, **extra[0]}
    cuts = sorted((pieces or {}).items(), key=lambda cut: -cut[1])
    nodes |= {name: (-at, 0, "priority") for name, at in cuts}
    on = ["w", *(name for name, _at in cuts), "k"]
    roads = {f"{a}_{b}": (a, b, "c", "") for a, b in zip(on, on[1:])} | {"k_j": ("k", "j", lanes, ""), "j_e": ("j", "e", "c", ""), **CROSSING}
    links = [(f"{a}_{b}", 0, f"{b}_{c}", 0) for a, b, c in zip(on, on[1:], on[2:])]
    links += [(f"{on[-2]}_k", 0, "k_j", 0), (f"{on[-2]}_k", 0, "k_j", 1), ("k_j", 0, "j_z", 0), ("k_j", 1, "j_e", 0)]
    return _net(tmp_path, nodes, roads | extra[1], links + extra[2])


def _ways(net: Net) -> dict[str, set[str]]:
    return {name: set(following) for name, following in Roads(net.root).ways.items()}


def test_a_lane_that_begins_just_before_a_light_begins_35_m_before_it(tmp_path: Path) -> None:
    net = _before_a_light(tmp_path)
    ways, before = _ways(net), Roads(net.root)
    assert before.length("k_j") < 12
    report = settle_lanes(net)
    roads = Roads(net.root)
    assert (report["status"], report["lanes_lengthened"], report["lanes"]) == ("measured", 1, [["k_j", 12.0, 35.0]])
    assert roads.length("k_j") == pytest.approx(before.length("k_j") + 23, abs=1)
    assert roads.length("w_k") == pytest.approx(before.length("w_k") - 23, abs=1)
    assert len(roads.lanes["k_j"]) == 2 and len(roads.lanes["w_k"]) == 1
    assert _ways(net) == ways and roads.lit == before.lit
    assert {link[1::2] for link in roads.links if link[0] == "w_k"} == {(0, 0), (0, 1)}  # reached from the same lane


def test_a_lane_takes_at_most_half_of_the_road_behind_it(tmp_path: Path) -> None:
    """A side street joins 40 m behind the place where the lane begins."""
    net = _before_a_light(tmp_path, pieces={"t": 52.0}, extra=({"s": (-52, 200, "priority")}, {"s_t": ("s", "t", "c", "")}, []))
    settle_lanes(net)
    roads = Roads(net.root)
    assert roads.place["k"][0] == pytest.approx(-32, abs=0.1)
    assert roads.place["t"][0] == -52 and _ways(net)["s_t"] == {"t_k"}


def test_a_lane_that_begins_soon_behind_a_junction_begins_at_the_junction(tmp_path: Path) -> None:
    net = _before_a_light(tmp_path, pieces={"t": 22.0}, extra=({"s": (-22, 200, "priority")}, {"s_t": ("s", "t", "c", "")}, []))
    report = settle_lanes(net)
    roads = Roads(net.root)
    assert report["exits"] == [["t_k", 10.0]]
    assert len(roads.lanes["t_k"]) == 2
    assert {link[3] for link in roads.links if link[2] == "t_k"} == {0, 1}


def test_pieces_inside_the_longer_lane_take_its_lanes(tmp_path: Path) -> None:
    """The road is still cut at foot crossings 16 and 24 m before the light; the lane begins 35 m before it all the same."""
    net = _before_a_light(tmp_path, pieces={"p": 24.0, "q": 16.0})
    ways = _ways(net)
    settle_lanes(net)
    roads = Roads(net.root)
    assert [len(roads.lanes[name]) for name in ("w_p", "p_q", "q_k", "k_j")] == [1, 2, 2, 2]
    assert roads.place["p"][0] == pytest.approx(-35, abs=0.1) and roads.place["q"][0] == -16
    assert {link[1::2] for link in roads.links if link[0] == "p_q"} == {(0, 0), (1, 1)}
    assert {link[1::2] for link in roads.links if link[0] == "w_p"} == {(0, 0), (0, 1)}
    assert _ways(net) == ways


def test_two_lanes_that_would_begin_within_a_car_begin_together(tmp_path: Path) -> None:
    nodes = {"w": (-300, 0, "priority"), "i": (-38, 0, "priority"), "k": (-12, 0, "priority"), "j": (0, 0, "traffic_light"),
             "e": (300, 0, "priority"), **SIDE}
    roads = {"w_i": ("w", "i", "c", ""), "i_k": ("i", "k", "cc", ""), "k_j": ("k", "j", "ccc", ""), "j_e": ("j", "e", "cc", ""), **CROSSING}
    net = _net(tmp_path, nodes, roads, [("w_i", 0, "i_k", 0), ("w_i", 0, "i_k", 1), ("i_k", 0, "k_j", 0), ("i_k", 1, "k_j", 1),
                                        ("i_k", 1, "k_j", 2), ("k_j", 0, "j_z", 0), ("k_j", 1, "j_e", 0), ("k_j", 2, "j_e", 1)])
    settle_lanes(net)
    found = Roads(net.root)
    assert len(found.lanes["i_k"]) == 3 and found.place["i"][0] == -38
    assert {link[3] for link in found.links if link[0] == "w_i"} == {0, 1, 2}


def test_both_directions_of_a_road_move_with_the_node(tmp_path: Path) -> None:
    net = _before_a_light(tmp_path, extra=({}, {"-w_k": ("k", "w", "c", "right"), "-k_j": ("j", "k", "c", "right")}, [("-k_j", 0, "-w_k", 0)]))
    before = Roads(net.root)
    settle_lanes(net)
    roads = Roads(net.root)
    assert roads.length("-k_j") == pytest.approx(before.length("-k_j") + 23, abs=2)
    assert roads.length("-w_k") == pytest.approx(before.length("-w_k") - 23, abs=2)


@pytest.mark.parametrize("light, metres", [("priority", 12.0), ("traffic_light", 60.0)])
def test_nothing_is_done_without_a_light_or_when_the_lane_is_long(tmp_path: Path, light: str, metres: float) -> None:
    net = _before_a_light(tmp_path, metres, light=light)
    was = ET.tostring(net.root)
    assert settle_lanes(net)["status"] == "no_effect"
    assert ET.tostring(net.root) == was


def _map(tmp_path: Path, light_at: float) -> Path:
    """The road from the west and the crossing road on the map; the signal node for the road lies ``light_at`` metres before the junction."""
    nodes = {"1": (-300, 0), "2": (-light_at, 0), "3": (0, 0), "4": (300, 0), "5": (0, 300), "6": (0, 15), "7": (0, -300)}
    osm = tmp_path / "map.osm.xml"
    osm.write_text("<osm>" + "".join(
        f'<node id="{node}" lon="{x}" lat="{y}">' + ('<tag k="highway" v="traffic_signals"/>' if node in "26" else "") + "</node>"
        for node, (x, y) in nodes.items()) + "".join(
        f'<way id="{way}">' + "".join(f'<nd ref="{node}"/>' for node in road) + '<tag k="highway" v="secondary"/><tag k="oneway" v="yes"/></way>'
        for way, road in {"8": "1234", "9": "5637"}.items()) + "</osm>")
    return osm


def _narrow_before_a_light(tmp_path: Path) -> Net:
    """A road of three lanes that has one lane for the last 16 m before the light."""
    nodes = {"w": (-300, 0, "priority"), "k": (-16, 0, "priority"), "j": (0, 0, "traffic_light"), "e": (300, 0, "priority"), **SIDE}
    roads = {"w_k": ("w", "k", "ccc", ""), "k_j": ("k", "j", "c", ""), "j_e": ("j", "e", "c", ""), **CROSSING}
    return _net(tmp_path, nodes, roads, [*(("w_k", lane, "k_j", 0) for lane in range(3)), ("k_j", 0, "j_e", 0), ("k_j", 0, "j_z", 0)])


def test_a_road_that_gets_narrower_just_before_a_light_does_so_in_time(tmp_path: Path) -> None:
    net = _narrow_before_a_light(tmp_path)
    ways, before = _ways(net), Roads(net.root)
    assert before.length("k_j") < 15
    report = settle_lanes(net, _map(tmp_path, 7.0))
    roads = Roads(net.root)
    assert report["lanes"] == [["k_j", 16.0, 35.0]]
    assert (len(roads.lanes["k_j"]), len(roads.lanes["w_k"])) == (1, 3) and roads.length("k_j") > 15
    assert _ways(net) == ways and roads.lit == before.lit


def test_a_join_adds_no_lane_at_a_light(tmp_path: Path) -> None:
    """The narrow piece is shorter than a car. Taken into the junction it would leave the three lanes of the road before at the stop line."""
    _narrow_before_a_light(tmp_path)
    report = one_road_for_cars(tmp_path / "in.net.xml", tmp_path / "out.net.xml", osm_file=_map(tmp_path, 7.0))
    roads = Roads(ET.parse(report["file"]).getroot())
    (name,) = [name for name in roads.edges if roads.end(name) in roads.lights and name != "n_j"]
    assert len(roads.lanes[name]) == 1 and roads.length(name) > 15


@pytest.mark.parametrize("light_at", [18.0, None])
def test_lanes_that_end_behind_the_stop_line_leave_the_wide_road_at_it(tmp_path: Path, light_at: float | None) -> None:
    """The map has the stop line at the end of the wide road: the narrow piece lies in the junction. Without a map nobody knows."""
    net = _narrow_before_a_light(tmp_path)
    was = ET.tostring(net.root)
    assert settle_lanes(net, _map(tmp_path, light_at) if light_at else None)["status"] == "no_effect"
    assert ET.tostring(net.root) == was


def _behind_a_junction(tmp_path: Path, first: Lanes, then: Lanes, *, more: str = "", links: list[tuple[str, int, str, int]] | None = None) -> Net:
    """Behind the light at ``j`` the road to the east has other lanes for 10 m than after that."""
    nodes = {"w": (-300, 0, "priority"), "j": (0, 0, "traffic_light"), "m": (10, 0, "priority"), "e": (300, 0, "priority"), **SIDE}
    roads = {"w_j": ("w", "j", "c" * len(first), ""), "j_m": ("j", "m", first, more), "m_e": ("m", "e", then, ""), **CROSSING}
    return _net(tmp_path, nodes, roads, [*((("w_j"), lane, "j_m", lane) for lane in range(len(first))), ("w_j", 0, "j_z", 0), *(links or [])])


def test_a_lane_that_ends_behind_a_junction_ends_at_it(tmp_path: Path) -> None:
    net = _behind_a_junction(tmp_path, "cc", "c", links=[("j_m", 1, "m_e", 0)])
    ways = _ways(net)
    report = settle_lanes(net)
    roads = Roads(net.root)
    assert report["exits_evened_out"] == 1 and len(roads.lanes["j_m"]) == 1
    assert {link[1::2] for link in roads.links if link[0] == "w_j" and link[2] == "j_m"} == {(0, 0), (1, 0)}  # no lane is left without a way
    assert _ways(net) == ways and all(link in roads.lit for link in roads.links if link[0] == "w_j")


def test_a_lane_that_begins_behind_a_junction_begins_at_it(tmp_path: Path) -> None:
    net = _behind_a_junction(tmp_path, "c", "cc", links=[("j_m", 0, "m_e", 0), ("j_m", 0, "m_e", 1)])
    settle_lanes(net)
    roads = Roads(net.root)
    assert len(roads.lanes["j_m"]) == 2
    assert {link[3] for link in roads.links if link[0] == "w_j" and link[2] == "j_m"} == {0, 1}


def test_three_lanes_go_straight_on_into_three_when_only_the_first_metres_had_two(tmp_path: Path) -> None:
    """Every lane has a lane of its own behind the junction; no two links cross, and none runs into the lane of another."""
    nodes = {"w": (-300, 0, "priority"), "j": (0, 0, "traffic_light"), "m": (10, 0, "priority"), "e": (300, 0, "priority"), **SIDE}
    roads = {"w_j": ("w", "j", "ccc", ""), "j_m": ("j", "m", "cc", ""), "m_e": ("m", "e", "ccc", ""), **CROSSING}
    net = _net(tmp_path, nodes, roads, [("w_j", 0, "j_m", 0), ("w_j", 1, "j_m", 1), ("w_j", 2, "j_m", 1), ("w_j", 0, "j_z", 0), ("j_m", 0, "m_e", 0),
                                        ("j_m", 1, "m_e", 1), ("j_m", 1, "m_e", 2)])
    settle_lanes(net)
    assert {link[1::2] for link in Roads(net.root).links if link[0] == "w_j" and link[2] == "j_m"} == {(0, 0), (1, 1), (2, 2)}


def test_the_first_metres_behind_a_junction_take_the_speed_of_the_road(tmp_path: Path) -> None:
    net = _behind_a_junction(tmp_path, "c", "c", more='speed="8.33"', links=[("j_m", 0, "m_e", 0)])
    settle_lanes(net)
    roads = Roads(net.root)
    assert {roads.edges[name].find("lane").get("speed") for name in ("j_m", "m_e")} == {"13.89"}


def test_a_bus_lane_that_begins_behind_a_junction_takes_no_lane_from_the_cars_before_it(tmp_path: Path) -> None:
    net = _behind_a_junction(tmp_path, "ccc", "bc", links=[("j_m", 1, "m_e", 1), ("j_m", 2, "m_e", 1)])
    report = settle_lanes(net)
    assert report["status"] == "no_effect" and report["refused"] == [["j_m", 10.0, "a lane for others begins there"]]


def test_behind_a_junction_a_car_still_gets_to_the_lane_beyond_a_bus_lane(tmp_path: Path) -> None:
    """On the first 10 m cars could change to the left lane. On the road after it a bus lane lies between the two car lanes."""
    net = _behind_a_junction(tmp_path, "cc", "cbc", links=[("j_m", 0, "m_e", 0), ("j_m", 1, "m_e", 2)])
    links = net.root.findall("connection")
    for link in links:  # only one lane leads into the road, to the right lane
        if link.get("from") == "w_j" and link.get("to") == "j_m" and link.get("fromLane") == "1":
            net.root.remove(link)
    settle_lanes(net)
    roads = Roads(net.root)
    assert ["passenger" in lane for lane in roads.lanes["j_m"]] == [True, False, True]
    assert {link[1::2] for link in roads.links if link[0] == "w_j" and link[2] == "j_m"} == {(0, 0), (0, 2)}


def test_a_lane_that_only_changes_its_users_behind_a_junction_stays(tmp_path: Path) -> None:
    assert settle_lanes(_behind_a_junction(tmp_path, "cc", "bc", links=[("j_m", 1, "m_e", 1)]))["status"] == "no_effect"


def test_a_road_that_is_drawn_in_another_way_before_the_lane_stays(tmp_path: Path) -> None:
    net = _before_a_light(tmp_path)
    next(edge for edge in net.root.findall("edge") if edge.get("id") == "w_k").set("spreadType", "right")
    assert settle_lanes(net)["refused"] == [["k_j", 12.0, "the road before it is drawn in another way"]]


@pytest.mark.parametrize("fault, reason", [
    ("way", "a way between two roads changed"), ("lane", "a lane would lead nowhere"), ("stop line", "the stop line would lose a lane")])
def test_a_place_whose_change_does_harm_stays_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str, reason: str) -> None:
    """Two places; the change of one is made wrong on purpose. Only the other is done."""
    net = _before_a_light(tmp_path, extra=(
        {"w2": (-300, 500, "priority"), "k2": (-12, 500, "priority"), "j2": (0, 500, "traffic_light"), "e2": (300, 500, "priority"),
         "n2": (0, 800, "priority"), "z2": (0, 320, "priority")},
        {"w2_k2": ("w2", "k2", "c", ""), "k2_j2": ("k2", "j2", "cc", ""), "j2_e2": ("j2", "e2", "c", ""), "n2_j2": ("n2", "j2", "c", ""),
         "j2_z2": ("j2", "z2", "c", "")},
        [("w2_k2", 0, "k2_j2", 0), ("w2_k2", 0, "k2_j2", 1), ("k2_j2", 0, "j2_z2", 0), ("k2_j2", 1, "j2_e2", 0)]))
    apply = pockets._apply

    def harm(trial: Net, changes: list) -> None:
        apply(trial, changes)
        if "k2_j2" not in {change.name for change in changes}:
            return
        for link in trial.root.findall("connection"):
            if link.get("from") == "k2_j2" and (fault != "lane" and link.get("to") == "j2_z2" or fault == "lane" and link.get("fromLane") == "1"):
                trial.root.remove(link)
        edge = next(edge for edge in trial.root.findall("edge") if edge.get("id") == "k2_j2")
        if fault == "lane":  # the lane stays, its way goes; the other lane takes the road
            ET.SubElement(trial.root, "connection", {"from": "k2_j2", "to": "j2_e2", "fromLane": "0", "toLane": "0"})
        if fault == "stop line":
            edge.remove(edge.findall("lane")[1])
            for link in [link for link in trial.root.findall("connection") if "k2_j2" in (link.get("from"), link.get("to"))]:
                trial.root.remove(link)
            for start, end in (("w2_k2", "k2_j2"), ("k2_j2", "j2_e2"), ("k2_j2", "j2_z2")):
                ET.SubElement(trial.root, "connection", {"from": start, "to": end, "fromLane": "0", "toLane": "0"})

    monkeypatch.setattr(pockets, "_apply", harm)
    report = settle_lanes(net)
    roads = Roads(net.root)
    assert report["refused"] == [["k2_j2", 12.0, reason]] and [row[0] for row in report["lanes"]] == ["k_j"]
    assert roads.length("k_j") > 20 and roads.length("k2_j2") < 12


def test_a_failed_netconvert_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _before_a_light(tmp_path)
    was = ET.tostring(net.root)
    monkeypatch.setattr(Net, "convert", lambda self, *options, **more: None)
    assert (settle_lanes(net)["status"], ET.tostring(net.root)) == ("blocked", was)


@pytest.mark.parametrize("metres, before, own", [(20.0, "c", True), (20.0, "cc", False), (12.0, "c", False)])
def test_only_a_piece_that_can_get_room_keeps_its_lanes_out_of_the_junction(tmp_path: Path, metres: float, before: Lanes, own: bool) -> None:
    """A side street enters where the second lane begins. 12 m before the light the junctions leave less than 5 m of it: then the join is
    the lesser evil."""
    nodes = {"w": (-300, 0, "priority"), "k": (-metres, 0, "priority"), "j": (0, 0, "traffic_light"), "e": (300, 0, "priority"),
             "s": (-metres, 200, "priority"), **SIDE}
    roads = {"w_k": ("w", "k", before, ""), "s_k": ("s", "k", "c", ""), "k_j": ("k", "j", "cc", ""), "j_e": ("j", "e", "c", ""), **CROSSING}
    roads_now = Roads(_net(tmp_path, nodes, roads, []).root)
    assert has_lanes_of_its_own(roads_now, "k_j") is own
