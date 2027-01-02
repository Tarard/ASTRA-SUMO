"""One edge for a road and one junction for a place, on small networks built by netconvert."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.car_network import one_road_for_cars, roads as road_rules
from astra_sumo.core.car_network.model import Net, Roads, cars_only, ends_at, line_of
from astra_sumo.core.car_network.places import _has_light, _take_over, _up_to_its_stop_line
from astra_sumo.core.car_network.roads import levels_of
from astra_sumo.core.car_network.surface import shared_ground
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

CAR = 'disallow="pedestrian"'


def _net(tmp_path: Path, nodes: dict[str, tuple[float, float, str]], edges: dict[str, tuple[str, str, int, str]],
         links: str = "", tags: dict[str, dict[str, str]] | None = None, lanes: dict[str, list[str]] | None = None, options: tuple[str, ...] = ()) -> Path:
    """``nodes``: x, y, type. ``edges``: from, to, lanes, further attributes. ``lanes``: who may use each lane of an edge."""
    texts = {
        "nod": "<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}" type="{kind}"/>' for n, (x, y, kind) in nodes.items()) + "</nodes>",
        "edg": "<edges>" + "".join(
            f'<edge id="{n}" from="{a}" to="{b}" numLanes="{count}" {more if "allow" in more else CAR + " " + more}'
            f'{"" if "speed" in more else " speed=" + chr(34) + "13.89" + chr(34)}>'
            + "".join(f'<lane index="{index}" allow="{who}"/>' for index, who in enumerate((lanes or {}).get(n, [])))
            + "".join(f'<param key="{key}" value="{value}"/>' for key, value in (tags or {}).get(n, {}).items()) + "</edge>"
            for n, (a, b, count, more) in edges.items()) + "</edges>",
        "con": f"<connections>{links}</connections>"}
    for kind, text in texts.items():
        (tmp_path / f"in.{kind}.xml").write_text(text)
    net = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "-x",
                        str(tmp_path / "in.con.xml"), "--no-turnarounds", "true", *options, "-o", str(net)])
    assert done.returncode == 0, done.stderr
    return net


def _clean(net: Path, **options: bool) -> tuple[dict, Roads]:
    report = one_road_for_cars(net, net.with_name("out.net.xml"), **options)
    assert report["status"] == "measured", report
    return report, Roads(ET.parse(report["file"]).getroot())


def _ways(roads: Roads) -> dict[str, set[str]]:
    return {name: set(following) for name, following in roads.ways.items()}


def test_a_road_cut_by_a_foot_path_and_by_tags_is_one_edge(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "p": (200, 0, "priority"), "t": (204, 0, "priority"), "b": (400, 0, "priority"),
                          "f": (200, 50, "priority")},
               {"r1": ("a", "p", 1, 'name="Long Street"'), "r2": ("p", "t", 1, 'disallow="pedestrian bicycle"'),
                "r3": ("t", "b", 1, 'name="Long Street"'), "path": ("f", "p", 1, 'allow="pedestrian"')},
               tags={"r1": {"lit": "yes"}, "r2": {"lit": "no"}})
    report, roads = _clean(net)
    (name,) = roads.edges
    assert (roads.start(name), roads.end(name)) == ("a", "b") and roads.length(name) > 380
    assert roads.edges[name].get("name") == "Long Street"
    assert report["edges_before"] == 3 and report["removed"]["edges_without_motor_vehicles"] == 1
    old = json.loads(Path(report["old_edges_file"]).read_text())
    assert {row["edge"] for row in old.values()} == {name}
    assert old["r3"]["from_m"] == pytest.approx(204, abs=3) and old["r3"]["to_m"] == pytest.approx(roads.length(name), abs=1)
    assert old["r3"]["from_m"] + 50 == pytest.approx(old["r3"]["shift_m"] + 50)  # 50 m along the old edge


@pytest.mark.parametrize("change", ["lanes", "speed", "bridge", "light", "class", "ban"])
def test_a_node_where_something_happens_for_a_car_stays(tmp_path: Path, change: str) -> None:
    """``class``: the road that comes to the next junction has another priority there. ``ban``: only emergency vehicles go straight on."""
    more = {"speed": 'speed="8.33"', "class": 'priority="7"'}.get(change, "")
    net = _net(tmp_path, {"a": (0, 0, "priority"), "m": (200, 0, "traffic_light" if change == "light" else "priority"),
                          "b": (400, 0, "priority"), "c": (600, 0, "priority")},
               {"r1": ("a", "m", 1, 'priority="3"' if change == "class" else ""), "r2": ("m", "b", 2 if change == "lanes" else 1, more),
                "r3": ("b", "c", 2 if change == "lanes" else 1, more)},
               links='<connection from="r1" to="r2" fromLane="0" toLane="0" allow="emergency"/>' if change == "ban" else "",
               tags={name: {"bridge": "yes", "layer": "1"} for name in ("r2", "r3")} if change == "bridge" else None)
    _report, roads = _clean(net)
    assert "m" in roads.incoming and "b" not in roads.incoming  # the plain node goes, the one with a change stays


@pytest.mark.parametrize(("metres", "pieces"), [(25, 1), (150, 2)])
def test_a_bridge_that_ends_just_before_the_lanes_part_does_not_cut_the_road(tmp_path: Path, metres: int, pieces: int) -> None:
    """Behind the bridge the right lane goes to the exit and the left one goes on. In SUMO a car finds its lane on the whole road, but at the
    end of a short last piece two cars that have to pass each other stand for good."""
    far = 400 + metres
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (400, 0, "priority"), "f": (far, 0, "priority"), "e": (far + 300, 0, "priority"),
                          "x": (far + 200, -150, "priority")},
               {"bridge": ("a", "b", 2, ""), "last": ("b", "f", 2, ""), "on": ("f", "e", 1, ""), "exit": ("f", "x", 1, "")},
               links='<connection from="last" to="exit" fromLane="0" toLane="0"/><connection from="last" to="on" fromLane="1" toLane="0"/>',
               tags={"bridge": {"bridge": "yes", "layer": "1"}})
    _report, roads = _clean(net)
    assert len(roads.edges) - 2 == pieces and ("b" in roads.incoming) is (pieces == 2)
    (road,) = (name for name in roads.edges if roads.start(name) == "a")
    tags = {param.get("key"): param.get("value") for param in roads.edges[road].findall("param")}
    assert (tags["layer"], tags["bridge"]) == ("1", "yes")  # for whoever asks for one level: what runs under the bridge is not on its ground
    bridge, ground = ("1", "yes", "no"), ("0", "no", "no")
    assert levels_of(roads.edges[road]) == ([(pytest.approx(400 / far, abs=0.01), bridge), (1.0, ground)] if pieces == 1 else [(1.0, bridge)])


@pytest.mark.parametrize("piece", ["13.89", "5.56"])
def test_a_short_piece_takes_speed_and_level_from_one_side_in_both_directions(tmp_path: Path, piece: str) -> None:
    """A street with 50 km/h up to x and 30 km/h behind p, and 5 m between the two that are like the one side or like neither. The streets
    on both sides are about as long as each other, one way the western, the other way the eastern a little longer."""
    speeds = {"west": "13.89", "piece": piece, "east": "8.33"}
    lengths = {"west": "200.0", "-west": "200.4", "east": "200.2", "-east": "200.2"}
    edges = {}
    for name, (start, end) in {"west": ("a", "x"), "piece": ("x", "p"), "east": ("p", "b")}.items():
        for way, row in ((name, (start, end)), (f"-{name}", (end, start))):
            edges[way] = (*row, 1, f'speed="{speeds[name]}"' + (f' length="{lengths[way]}"' if way in lengths else ""))
    net = _net(tmp_path, {"a": (0, 0, "priority"), "x": (200, 0, "priority"), "p": (205, 0, "priority"), "b": (405, 0, "priority")}, edges)
    _report, roads = _clean(net, join_places=False)
    assert len(roads.edges) == 4 and len({roads.start(name) for name in roads.edges}) == 3


def test_the_streets_that_make_one_road_are_named(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (200, 0, "priority"), "c": (400, 0, "priority")},
               {"first": ("a", "b", 1, ""), "second": ("b", "c", 1, "")}, tags={"first": {"name": "Long Street"}, "second": {"name": "Short Street"}})
    report, _roads = _clean(net)
    assert report["roads"]["several_names"] == [{"edges": ["first", "second"], "names": ["Long Street", "Short Street"]}]


def test_an_old_edge_is_where_it_lies_now_and_not_where_a_step_put_it(tmp_path: Path) -> None:
    """Three pieces before a junction and one behind it, and the same street with a wide junction. The last piece before it was merged with the road
    that now ends 30 m earlier: it has no place on it. The piece behind was taken for the junction's own, but the road out of it lies there."""
    (tmp_path / "old").mkdir()
    (tmp_path / "new").mkdir()
    old = _net(tmp_path / "old", {"a": (0, 0, "priority"), "p": (200, 0, "priority"), "q": (275, 0, "priority"), "j": (300, 0, "priority"),
                                  "k": (330, 0, "priority"), "b": (600, 0, "priority")},
               {"r1": ("a", "p", 1, ""), "r2": ("p", "q", 1, ""), "r3": ("q", "j", 1, ""), "x1": ("j", "k", 1, ""), "x2": ("k", "b", 1, "")})
    new = _net(tmp_path / "new", {"a": (0, 0, "priority"), "j": (270, 0, "priority"), "b": (600, 0, "priority")},
               {"r1": ("a", "j", 1, ""), "x2": ("j", "b", 1, "")})
    net = Net(old, tmp_path / "out.net.xml", 60.0)
    net.start_places(Roads(net.root))
    net.places |= {"r2": ("r1", 200.0, 275.0), "r3": ("r1", 275.0, 300.0), "x1": None}
    net.take(ET.parse(new))
    table = net.old_edges(Roads(net.root))
    assert table["r2"]["edge"] == "r1" and table["r2"]["from_m"] == pytest.approx(200, abs=1)
    assert table["r3"] == {"inside": "junction", "edge": "r1", "at_m": pytest.approx(270, abs=0.1)}
    assert table["x1"]["edge"] == "x2" and (table["x1"]["from_m"], table["x1"]["to_m"]) == pytest.approx((30, 60), abs=0.5)


def _crossroads(tmp_path: Path, *, side_street: bool = False, options: tuple[str, ...] = ()) -> Path:
    """A junction j with its light, a stop line s and a crossing x a few metres in front of it on the road from the west."""
    nodes = {"w": (-300, 0, "priority"), "s": (-18, 0, "traffic_light"), "x": (-12, 0, "priority"), "j": (0, 0, "traffic_light"),
             "e": (300, 0, "priority"), "n": (0, 300, "priority"), "z": (0, -300, "priority")}
    edges = {"w_s": ("w", "s", 1, ""), "s_x": ("s", "x", 1, ""), "x_j": ("x", "j", 1, ""), "j_e": ("j", "e", 1, ""),
             "n_j": ("n", "j", 1, ""), "j_z": ("j", "z", 1, "")}
    if side_street:  # enters behind the junction, without a light
        nodes |= {"t": (14, 0, "priority"), "q": (14, 200, "priority")}
        edges |= {"j_e": ("j", "t", 1, ""), "t_e": ("t", "e", 1, ""), "q_t": ("q", "t", 1, "")}
    return _net(tmp_path, nodes, edges, options=options)


def test_stop_line_crossing_and_junction_are_one_junction_with_one_light(tmp_path: Path) -> None:
    report, roads = _clean(_crossroads(tmp_path))
    assert report["junctions"]["junctions_joined"] == 1
    assert _ways(roads) == {"w_s": {"j_e", "j_z"}, "n_j": {"j_e", "j_z"}}
    assert len(roads.lights) == 1 and roads.end("w_s") in roads.lights
    old = json.loads(Path(report["old_edges_file"]).read_text())
    assert old["x_j"] == {"inside": "junction"}


def test_a_joined_junction_lies_between_its_parts_where_cars_drive_on_the_left(tmp_path: Path) -> None:
    """netconvert 1.27.1 puts it 10^9 m away when it is not told where."""
    report, roads = _clean(_crossroads(tmp_path, options=("--lefthand", "true")))
    (joined,) = roads.lights
    right = _clean(_crossroads(tmp_path))[1]
    assert report["junctions"]["junctions_joined"] == 1 and roads.left_hand
    assert roads.place[joined] == pytest.approx(right.place[next(iter(right.lights))], abs=12)


def test_a_side_street_without_a_light_does_not_get_one(tmp_path: Path) -> None:
    _report, roads = _clean(_crossroads(tmp_path, side_street=True))
    assert roads.end("q_t") == "t" and "t" not in roads.lights
    assert _ways(roads)["q_t"] == {"t_e"}


def test_a_join_does_not_reopen_a_turn_that_is_forbidden(tmp_path: Path) -> None:
    """Two halves of a junction 6 m apart: from the south the right turn at the near half is forbidden; the way over to the far half
    and back is no way around the ban."""
    net = _net(tmp_path, {"s": (0, -300, "priority"), "a": (0, 0, "priority"), "b": (0, 13, "priority"), "e": (300, 0, "priority"),
                          "n": (0, 300, "priority"), "w": (-300, 13, "priority")},
               {"s_a": ("s", "a", 1, ""), "a_b": ("a", "b", 1, ""), "b_a": ("b", "a", 1, ""), "a_e": ("a", "e", 1, ""),
                "b_n": ("b", "n", 1, ""), "w_b": ("w", "b", 1, "")},
               links='<connection from="s_a" to="a_b" fromLane="0" toLane="0"/><connection from="a_b" to="b_n" fromLane="0" toLane="0"/>'
                     '<connection from="a_b" to="b_a" fromLane="0" toLane="0"/><connection from="b_a" to="a_e" fromLane="0" toLane="0"/>'
                     '<connection from="w_b" to="b_a" fromLane="0" toLane="0"/><connection from="w_b" to="b_n" fromLane="0" toLane="0"/>')
    before = Roads(ET.parse(net).getroot())
    assert min(before.length("a_b"), before.length("b_a")) < 7.5
    _report, roads = _clean(net)
    assert _ways(roads) == {"s_a": {"b_n"}, "w_b": {"a_e", "b_n"}}


def _map_of_the_main_road(tmp_path: Path, points: set[int], stop_lines: set[int], crossings: set[int]) -> Path:
    """A map in metres with one one-way road along y = 0: the signal nodes and the crossings with a light on it."""
    marks = {**dict.fromkeys(stop_lines, '<tag k="highway" v="traffic_signals"/>'),
             **dict.fromkeys(crossings, '<tag k="highway" v="crossing"/><tag k="crossing" v="traffic_signals"/>')}
    nodes = dict(enumerate(sorted(points | marks.keys()), start=1))
    osm = tmp_path / "map.osm.xml"
    osm.write_text("<osm>" + "".join(f'<node id="{node}" lon="{x}" lat="0">{marks.get(x, "")}</node>' for node, x in nodes.items())
                   + '<way id="9">' + "".join(f'<nd ref="{node}"/>' for node in nodes)
                   + '<tag k="highway" v="primary"/><tag k="oneway" v="yes"/></way></osm>')
    return osm


@pytest.mark.parametrize(("metres", "stop_line_at", "crossing_at", "lights"), [
    (34, 26, None, 2), (34, None, None, 1), (34, None, 34, 1), (50, 73, None, 2), (50, None, None, 1), (50, None, 50, 2), (62, None, None, 2)])
def test_a_second_light_without_a_stop_line_on_the_map_is_the_same_light(
        tmp_path: Path, metres: int, stop_line_at: int | None, crossing_at: int | None, lights: int) -> None:
    """Two lights on one road. Whether they are two or one says the map: it has a stop line for the second one, or none. With 50 m between
    them the stop line counts that lies 23 m behind the end of the road: the junction may have been drawn over it. And so far away a crossing
    with a light has one of its own; nearer it belongs to the junction. 62 m are too far."""
    net = _net(tmp_path, {"w": (-300, 0, "priority"), "a": (0, 0, "traffic_light"), "b": (metres, 0, "traffic_light"), "e": (300, 0, "priority"),
                          "n": (0, 300, "priority"), "m": (metres, 300, "priority")},
               {"w_a": ("w", "a", 1, ""), "a_b": ("a", "b", 1, ""), "b_e": ("b", "e", 1, ""), "n_a": ("n", "a", 1, ""), "m_b": ("m", "b", 1, "")})
    report = one_road_for_cars(net, tmp_path / "out.net.xml", osm_file=_map_of_the_main_road(
        tmp_path, {-300, 0, metres, 300}, {-9, *([stop_line_at] if stop_line_at else [])}, {crossing_at} if crossing_at else set()))
    roads = Roads(ET.parse(report["file"] or net).getroot())
    assert len(roads.lights) == lights
    assert ("a_b" in roads.edges) is (lights == 2)


@pytest.mark.parametrize(("stop_line_at", "lights"), [(30, 2), (14, 1)])
def test_a_road_with_room_up_to_its_stop_line_on_the_map_is_a_road(tmp_path: Path, stop_line_at: int, lights: int) -> None:
    """A wide street crosses at a flat angle at the second light. Its junction lies over the last third of the road before it, and 12 m are drawn.
    On the street cars wait on all that lies before the stop line."""
    net = _net(tmp_path, {"w": (-300, 0, "priority"), "a": (0, 0, "traffic_light"), "b": (36, 0, "traffic_light"), "e": (300, 0, "priority"),
                          "n": (0, 300, "priority"), "s": (0, -300, "priority"), "m": (282, 172, "priority"), "z": (-210, -172, "priority")},
               {"w_a": ("w", "a", 1, ""), "a_b": ("a", "b", 1, ""), "b_e": ("b", "e", 1, ""), "n_a": ("n", "a", 1, ""), "a_s": ("a", "s", 1, ""),
                **{f"{a}_{b}": (a, b, 2, "") for a, b in (("m", "b"), ("b", "z"), ("z", "b"), ("b", "m"))}})
    assert 10 < Roads(ET.parse(net).getroot()).length("a_b") < 15
    report = one_road_for_cars(net, tmp_path / "out.net.xml", osm_file=_map_of_the_main_road(
        tmp_path, {-300, 0, 36, 300}, {-9, stop_line_at}, set()))
    roads = Roads(ET.parse(report["file"] or net).getroot())
    assert len(roads.lights) == lights and ("a_b" in roads.edges) is (lights == 2)


@pytest.mark.parametrize(("from_y", "metres"), [(-200, 29), (-3, 12)])
def test_the_room_up_to_a_stop_line_counts_only_where_no_other_road_lies(tmp_path: Path, from_y: int, metres: int) -> None:
    """Both roads end at the light b. Of a_b 12 m are drawn, and the map has its stop line 1 m before b."""
    root = ET.parse(_net(tmp_path, {"a": (0, 0, "priority"), "b": (30, 0, "traffic_light"), "c": (0, from_y, "priority"), "e": (300, 0, "priority")},
                         {"a_b": ("a", "b", 1, ""), "c_b": ("c", "b", 1, ""), "b_e": ("b", "e", 1, "")})).getroot()
    lane = next(edge for edge in root.iter("edge") if edge.get("id") == "a_b").find("lane")
    lane.set("shape", "0.00,-1.60 12.00,-1.60")
    lane.set("length", "12.00")

    class Map:
        def own_stop_line(self, _roads: Roads, name: str, *_more: float, line: object) -> float | None:
            return -1.0 if name == "a_b" else None

    assert _up_to_its_stop_line(Roads(root), Map(), {}) == {"a_b": pytest.approx(metres, abs=0.5)}


@pytest.mark.parametrize("both_ways", [False, True])
def test_two_lights_with_a_side_street_between_them_stay_two(tmp_path: Path, both_ways: bool) -> None:
    """16.6 m of road from light to light, and a side street that belongs to the second one: no single piece is as long as that. Where cars
    drive both ways, every road out of the mouth of the side street ends at a light. It is no fork all the same: they leave in two directions."""
    nodes = {"w": (-300, 0, "priority"), "b": (0, 0, "traffic_light"), "p": (24, 0, "priority"), "j": (39, 0, "traffic_light"), "e": (300, 0, "priority"),
             "n1": (0, 200, "priority"), "z1": (0, -200, "priority"), "q": (24, 200, "priority"), "n2": (39, 200, "priority"), "z2": (39, -200, "priority")}
    main = [("w", "b"), ("b", "p"), ("p", "j"), ("j", "e")]
    net = _net(tmp_path, nodes, {f"{a}_{b}": (a, b, 1, "") for a, b in (
        *main, *(pair[::-1] for pair in main if both_ways), ("n1", "b"), ("b", "z1"), ("q", "p"), ("n2", "j"), ("j", "z2"))})
    before = Roads(ET.parse(net).getroot())
    assert before.length("b_p") < 15 < before.length("b_p") + before.length("p_j")
    _report, roads = _clean(net)
    assert len(roads.lights) == 2 and roads.length("b_p") == pytest.approx(before.length("b_p"), abs=0.5)


def test_an_exit_is_not_drawn_back_through_a_street_that_crosses_it(tmp_path: Path) -> None:
    """The road from the west has its stop line 14 m before the crossing street and may only go straight on, so the piece between belongs
    to it alone. It stays part of the junction all the same: on a road nobody would give way to the cars that cross."""
    net = _net(tmp_path, {"w": (-300, 0, "priority"), "s": (-14, 0, "traffic_light"), "j": (0, 0, "traffic_light"), "e": (300, 0, "priority"),
                          "n": (0, 300, "priority"), "z": (0, -300, "priority")},
               {"w_s": ("w", "s", 1, ""), "s_j": ("s", "j", 1, ""), "j_e": ("j", "e", 1, ""), "n_j": ("n", "j", 1, ""), "j_z": ("j", "z", 1, "")},
               links='<connection from="s_j" to="j_e" fromLane="0" toLane="0"/><connection from="n_j" to="j_z" fromLane="0" toLane="0"/>')
    report, roads = _clean(net)
    assert report["junctions"]["junctions_joined"] == 1 and roads.length("j_e") < 300 < roads.length("w_s") + roads.length("j_e")


def _street_in_two_directions(tmp_path: Path, light: str = "priority") -> Roads:
    nodes = {"a": (-200, 0, "priority"), "p": (0, 0, light), "q": (12, 0, "priority"), "b": (200, 0, "priority")}
    edges = {f"{start}_{end}": (start, end, 1, "") for pair in ("ap", "pq", "qb") for start, end in (pair, pair[::-1])}
    return Roads(ET.parse(_net(tmp_path, nodes, edges)).getroot())


@pytest.mark.parametrize(("light", "lies_on"), [("priority", {"p_q": "a_p", "q_p": "p_a"}), ("traffic_light", {"p_q": "q_b", "q_p": "b_q"})])
def test_both_directions_of_a_street_take_a_piece_from_one_side(tmp_path: Path, light: str, lies_on: dict[str, str]) -> None:
    """Each of the two roads that come in could be drawn on over the piece: past each other, they would lie side by side and both be cut.
    The road whose light stands at the end of the piece goes first."""
    roads = _street_in_two_directions(tmp_path, light)
    now = _take_over(roads, {"p_q", "q_p"}, {"a_p", "b_q"}, set())
    assert {piece: now[piece][0] for piece in ("p_q", "q_p")} == lies_on


def test_a_turn_just_before_a_light_keeps_it_when_nobody_else_drives_there(tmp_path: Path) -> None:
    """The road bends off at p, 12 m before its light at q. A side street that comes to p has no light: it drives behind the stop line. Unless
    the map has the stop line between p and q: then it stops there, too."""
    nodes = {"a": (-200, 0, "priority"), "p": (0, 0, "priority"), "q": (0, -12, "traffic_light"), "b": (0, -200, "priority"), "s": (200, 0, "priority")}
    edges = {"road": ("a", "p", 1, ""), "piece": ("p", "q", 1, ""), "on": ("q", "b", 1, "")}
    alone = Roads(ET.parse(_net(tmp_path, nodes, edges)).getroot())
    assert _has_light(alone, ["road", "piece", "on"], {})
    shared = Roads(ET.parse(_net(tmp_path, nodes, {**edges, "side": ("s", "p", 1, "")})).getroot())
    assert not _has_light(shared, ["side", "piece", "on"], {})
    assert _has_light(shared, ["side", "piece", "on"], {"piece": 9.0})


def test_a_place_that_no_road_leads_into_is_joined_too(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (12, 0, "priority"), "x": (0, 200, "priority"), "y": (12, -200, "priority")},
               {"a_b": ("a", "b", 1, ""), "b_a": ("b", "a", 1, ""), "a_x": ("a", "x", 1, ""), "b_y": ("b", "y", 1, "")})
    report, roads = _clean(net)
    assert not report["steps_blocked"] and set(roads.edges) == {"a_x", "b_y"}


def test_a_street_with_ten_side_streets_close_together_still_leads_on(tmp_path: Path) -> None:
    nodes = {"w": (-200, 0, "priority"), "e": (280, 0, "priority"), **{f"k{at}": (at * 7.9, 0, "priority") for at in range(10)},
             **{f"s{at}": (at * 7.9, -100 if at % 2 else 100, "priority") for at in range(10)}}
    row = ["w", *(f"k{at}" for at in range(10)), "e"]
    edges = {f"m{at}": (start, end, 1, 'priority="5"') for at, (start, end) in enumerate(zip(row, row[1:]))}
    net = _net(tmp_path, nodes, edges | {f"side{at}": (f"s{at}", f"k{at}", 1, 'priority="1"') for at in range(10)})
    _report, roads = _clean(net)
    assert "m10" in roads.ways["m0"] or any("m10" in roads.ways.get(name, {}) for name in roads.ways["m0"])


def test_lanes_keep_their_way_through_a_joined_junction(tmp_path: Path) -> None:
    """Two lanes become three just before the junction: the left lane leads into the pocket and into the middle lane."""
    net = _net(tmp_path, {"w": (-300, 0, "priority"), "k": (-14, 0, "priority"), "j": (0, 0, "priority"), "e": (300, 0, "priority"),
                          "n": (0, 300, "priority"), "z": (0, -300, "priority")},
               {"w_k": ("w", "k", 2, ""), "k_j": ("k", "j", 3, ""), "j_e": ("j", "e", 2, ""), "j_n": ("j", "n", 1, ""),
                "z_j": ("z", "j", 1, "")},
               links='<connection from="w_k" to="k_j" fromLane="0" toLane="0"/><connection from="w_k" to="k_j" fromLane="1" toLane="1"/>'
                     '<connection from="w_k" to="k_j" fromLane="1" toLane="2"/><connection from="k_j" to="j_e" fromLane="0" toLane="0"/>'
                     '<connection from="k_j" to="j_e" fromLane="1" toLane="1"/><connection from="k_j" to="j_n" fromLane="2" toLane="0"/>')
    assert Roads(ET.parse(net).getroot()).length("k_j") < 7.5
    _report, roads = _clean(net)
    assert {link for link in roads.links if link[0] == "w_k"} == {("w_k", 0, "j_e", 0), ("w_k", 1, "j_e", 1), ("w_k", 1, "j_n", 0)}


def test_a_car_still_gets_to_the_lane_beyond_a_bus_lane(tmp_path: Path) -> None:
    """One lane leads to the left lane of a short piece with three car lanes; on the road after it the middle lane is for buses. On the
    short piece a car could change to the right lane. Without the piece it needs a link: nobody changes across a bus lane."""
    net = _net(tmp_path, {"w": (-300, 0, "priority"), "k": (-6, 0, "priority"), "m": (0, 0, "priority"), "e": (300, 0, "priority")},
               {"w_k": ("w", "k", 1, ""), "k_m": ("k", "m", 3, ""), "m_e": ("m", "e", 3, "")},
               links='<connection from="w_k" to="k_m" fromLane="0" toLane="2"/><connection from="k_m" to="m_e" fromLane="0" toLane="0"/>'
                     '<connection from="k_m" to="m_e" fromLane="1" toLane="1"/><connection from="k_m" to="m_e" fromLane="2" toLane="2"/>',
               lanes={"m_e": ["passenger", "bus", "passenger"]})
    assert Roads(ET.parse(net).getroot()).length("k_m") < 7.5
    _report, roads = _clean(net)
    assert {link[3] for link, classes in roads.links.items() if link[0] == "w_k" and "passenger" in classes} == {0, 2}


def test_lanes_of_one_road_do_not_change_sides_inside_a_junction(tmp_path: Path) -> None:
    net = _net(tmp_path, {"w": (-300, 0, "priority"), "k": (-6, 0, "priority"), "m": (0, 0, "priority"), "e": (300, 0, "priority"),
                          "n": (0, 300, "priority")},
               {"w_k": ("w", "k", 2, ""), "k_m": ("k", "m", 2, ""), "m_e": ("m", "e", 2, ""), "n_m": ("n", "m", 1, "")},
               links='<connection from="w_k" to="k_m" fromLane="0" toLane="1"/><connection from="w_k" to="k_m" fromLane="1" toLane="0"/>'
                     '<connection from="k_m" to="m_e" fromLane="0" toLane="0"/><connection from="k_m" to="m_e" fromLane="1" toLane="1"/>')
    _report, roads = _clean(net)
    assert {link[1::2] for link in roads.links if link[0] == "w_k"} == {(0, 0), (1, 1)}


def test_a_way_that_goes_on_through_two_interlocked_places_stays(tmp_path: Path) -> None:
    """Two older joins lie in each other: a road to the east leads from place a to b and through a again. Nobody turns round there."""
    net = _net(tmp_path, {"w": (-300, 0, "priority"), "a": (12, -4, "traffic_light"), "b": (12, 4, "traffic_light"), "e": (300, 0, "priority"),
                          "n": (12, 300, "priority"), "z": (24, -300, "priority")},
               {"w_a": ("w", "a", 1, 'shape="-300,0 0,0"'), "a_b": ("a", "b", 1, 'shape="0,0 12,0"'), "b_a": ("b", "a", 1, 'shape="12,0 24,0"'),
                "a_e": ("a", "e", 1, 'shape="24,0 300,0"'), "n_b": ("n", "b", 1, ""), "a_z": ("a", "z", 1, 'shape="24,0 24,-300"')},
               links='<connection from="w_a" to="a_b" fromLane="0" toLane="0"/><connection from="a_b" to="b_a" fromLane="0" toLane="0"/>'
                     '<connection from="b_a" to="a_e" fromLane="0" toLane="0"/><connection from="b_a" to="a_z" fromLane="0" toLane="0"/>'
                     '<connection from="n_b" to="b_a" fromLane="0" toLane="0"/>')
    _report, roads = _clean(net)
    assert _ways(roads) == {"w_a": {"a_e", "a_z"}, "n_b": {"a_e", "a_z"}}


def test_a_loop_round_a_block_is_no_turning_round(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (-200, 0, "priority"), "x": (0, 0, "priority"), "y": (200, 0, "priority"), "b": (400, 0, "priority"),
                          "q": (200, 100, "priority"), "r": (190, 100, "priority")},
               {"a_x": ("a", "x", 1, ""), "x_y": ("x", "y", 1, ""), "y_b": ("y", "b", 1, ""), "y_q": ("y", "q", 1, ""),
                "q_r": ("q", "r", 1, ""), "r_x": ("r", "x", 1, "")})
    _report, roads = _clean(net)
    loop = next(name for name in roads.edges if roads.start(name) == "y" and roads.end(name) == "x")
    assert roads.ways["x_y"].keys() == {"y_b", loop}


def test_a_road_whose_merge_would_change_a_link_stays_in_pieces_and_the_others_are_merged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "p": (200, 0, "priority"), "b": (400, 0, "priority"),
                          "c": (0, 90, "priority"), "q": (200, 90, "priority"), "d": (400, 90, "priority")},
               {"a_p": ("a", "p", 1, ""), "p_b": ("p", "b", 1, ""), "c_q": ("c", "q", 1, ""), "q_d": ("q", "d", 1, "")})
    merge = road_rules._merge_once
    monkeypatch.setattr(road_rules, "_merge_once", lambda net: merge(net) if net.in_pieces else {
        "status": "blocked", "reason": "a_link_between_two_roads_changed", "wrong_roads": ["a_p", "p_b"]})
    report, roads = _clean(net)
    assert {"a_p", "p_b"} < roads.edges.keys() and len(roads.edges) == 3
    assert report["roads"]["roads_left_in_pieces"] == ["a_p", "p_b"]


def test_lanes_that_only_share_the_bicycle_are_not_linked_for_cars(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (200, 0, "priority"), "c": (400, 0, "priority")},
               {"a_b": ("a", "b", 1, 'allow="bus bicycle"'), "b_c": ("b", "c", 1, 'allow="passenger bicycle"')})
    root = ET.parse(net).getroot()
    assert any(link.get("from") == "a_b" for link in root.findall("connection"))
    cars_only(root)
    assert not any(link.get("from") == "a_b" for link in root.findall("connection"))


def test_relative_paths_are_taken_from_the_folder_of_the_caller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _crossroads(tmp_path)
    (tmp_path / "made").mkdir()
    monkeypatch.chdir(tmp_path)
    report = one_road_for_cars(Path("in.net.xml"), Path("made/out.net.xml"))
    assert report["status"] == "measured" and (tmp_path / "made" / "out.net.xml").is_file()


def test_roads_that_lie_on_each_other_are_drawn_side_by_side(tmp_path: Path) -> None:
    """A road of four lanes parts into two roads of two lanes whose lines on the map run almost together for 60 m."""
    net = _net(tmp_path, {"a": (0, 0, "priority"), "f": (200, 0, "priority"), "b": (260, 3, "priority"), "c": (260, -3, "priority"),
                          "d": (500, 60, "priority"), "e": (500, -60, "priority")},
               {"in": ("a", "f", 4, ""), "up": ("f", "b", 2, 'spreadType="center"'), "down": ("f", "c", 2, 'spreadType="center"'),
                "up2": ("b", "d", 2, 'speed="8"'), "down2": ("c", "e", 2, 'speed="8"')})
    before = sum(row.m2 for row in shared_ground(Roads(ET.parse(net).getroot())))
    report, roads = _clean(net, keep_apart=True)
    assert before > 20
    assert report["surface"]["m2_after"] < 0.1 * report["surface"]["m2_before"]
    assert sum(row.m2 for row in shared_ground(roads)) < 0.1 * before


def test_pavements_are_taken_out_also_where_there_is_nothing_to_join(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (200, 0, "priority")}, {"r": ("a", "b", 2, 'spreadType="center"')},
               lanes={"r": ["pedestrian", "passenger"]})
    report, roads = _clean(net)
    assert report["removed"]["pavements_and_cycle_lanes"] == 1 and len(roads.lanes["r"]) == 1


def test_a_step_that_fails_is_left_out_and_named(tmp_path: Path) -> None:
    """The map cannot be read: the steps that ask it are blocked, the others do their work."""
    (tmp_path / "broken.osm.xml.gz").write_text("no gzip file")
    net = _crossroads(tmp_path)
    report = one_road_for_cars(net, tmp_path / "out.net.xml", osm_file=tmp_path / "broken.osm.xml.gz")
    assert report["status"] == "measured" and "named_lights" in report["steps_blocked"]
    assert report["named_lights"]["reason"] == "the_step_failed" and report["roads"]["status"] != "blocked"


def test_a_network_without_short_pieces_is_left_alone(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "j": (200, 0, "priority"), "b": (400, 0, "priority"), "c": (200, 200, "priority")},
               {name: (start, end, 1, 'spreadType="center"') for name, start, end in (("r1", "a", "j"), ("r2", "j", "b"), ("r3", "c", "j"))})
    report = one_road_for_cars(net, tmp_path / "out.net.xml")
    assert report["status"] == "no_effect" and report["file"] is None and not (tmp_path / "out.net.xml").exists()


def test_a_road_whose_line_has_one_point_runs_from_node_to_node() -> None:
    """netconvert writes one point for a road of 30 cm between two joined junctions; the steps that look at ends of roads need two."""
    root = ET.fromstring('<net><edge id="a" from="1" to="2" shape="5.00,5.00"><lane id="a_0" index="0" length="0.30" shape="5.00,5.00 5.20,5.00"/></edge>'
                         '<junction id="1" type="priority" x="5" y="5"/><junction id="2" type="priority" x="5.3" y="5"/></net>')
    roads = Roads(root)
    assert line_of(roads, "a") == [(5.0, 5.0), (5.3, 5.0)]
    assert [end.road for end in ends_at(roads, "2")] == ["a"]
