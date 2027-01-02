"""The stop line stands where the map has it, and a junction holds no more road than its paths need."""

from __future__ import annotations

import math
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.car_network import stop_lines as rule
from astra_sumo.core.car_network.model import Net, Roads, points_of
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

LON, LAT = 9.0, 53.5  # the middle meridian of its UTM zone: metres to the east and north are metres in the network
EAST_M, NORTH_M = 1 / (111319.5 * math.cos(math.radians(LAT)) * 0.9996), 1 / 111308.0
CENTRE = "0"


# Straight on and to the right.
TURNS = "".join(f'<connection from="{a}" to="{b}" fromLane="0" toLane="0"/>' for a, b in (
    ("1", "2"), ("1", "-3"), ("-2", "-1"), ("-2", "4"), ("3", "4"), ("3", "2"), ("-4", "-3"), ("-4", "-1")))


def _crossroads(tmp_path: Path, signals: dict[str, tuple[int, dict[str, str]]], *, radius: float = 25.0, turns: str = TURNS,
                more_ways: str = "", more_nodes: dict[str, tuple[float, float]] | None = None) -> tuple[Net, Path]:
    """Two roads of 400 m that cross at a light, drawn with a junction of ``radius``. ``signals``: nodes of the map on the road from the
    west, with the metres before the middle of the junction and their tags. ``more_ways``, ``more_nodes``: further roads of the map."""
    ends = {"w": (-200, 0), "e": (200, 0), "n": (0, 200), "s": (0, -200)}
    place = {CENTRE: (0, 0), **ends}
    nodes = "".join(f'<node id="{name}" x="{LON + x * EAST_M:.9f}" y="{LAT + y * NORTH_M:.9f}" type="{"traffic_light" if name == CENTRE else "priority"}"'
                    f'{f" radius={chr(34)}{radius}{chr(34)}" if name == CENTRE else ""}/>' for name, (x, y) in place.items())
    roads = {"1": ("w", CENTRE), "-1": (CENTRE, "w"), "2": (CENTRE, "e"), "-2": ("e", CENTRE), "3": ("s", CENTRE), "-3": (CENTRE, "s"),
             "4": (CENTRE, "n"), "-4": ("n", CENTRE)}
    edges = "".join(f'<edge id="{name}" from="{a}" to="{b}" numLanes="1" speed="13.89"/>' for name, (a, b) in roads.items())
    for kind, text in (("nod", f"<nodes>{nodes}</nodes>"), ("edg", f"<edges>{edges}</edges>"), ("con", f"<connections>{turns}</connections>")):
        (tmp_path / f"in.{kind}.xml").write_text(text)
    net = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "-x", str(tmp_path / "in.con.xml"),
                        "--proj.utm", "--no-turnarounds", "true", "-o", str(net)])
    assert done.returncode == 0, done.stderr
    points = {**place, **(more_nodes or {}), **{name: (-metres, 0) for name, (metres, _tags) in signals.items()}}
    tags = {name: row for name, (_metres, row) in signals.items()}
    osm = tmp_path / "map.osm.xml"
    osm.write_text("<osm>" + "".join(
        f'<node id="{name}" lon="{LON + x * EAST_M:.9f}" lat="{LAT + y * NORTH_M:.9f}">'
        + "".join(f'<tag k="{key}" v="{value}"/>' for key, value in tags.get(name, {}).items()) + "</node>" for name, (x, y) in points.items())
        + "".join(f'<way id="{way}">' + "".join(f'<nd ref="{node}"/>' for node in row) + '<tag k="highway" v="primary"/></way>' for way, row in {
            "1": ["w", *sorted(signals, key=lambda name: -signals[name][0]), CENTRE], "2": [CENTRE, "e"], "3": ["s", CENTRE], "4": [CENTRE, "n"]}.items())
        + more_ways + "</osm>")
    return Net(net, tmp_path / "out.net.xml", 60.0), osm


def _before_the_middle(net: Net, road: str) -> float:
    """Metres between the end, or the beginning, of a road and the middle of the crossroads."""
    roads = Roads(net.root)
    line = points_of(roads.edges[road].findall("lane")[0].get("shape", ""))
    last = roads.end(road) == CENTRE
    (x, y), (u, v) = line[-1 if last else 0], roads.place[CENTRE]
    return max(abs(x - u), abs(y - v))


STOP = {"highway": "traffic_signals", "traffic_signals:direction": "forward"}


@pytest.mark.parametrize("metres", [14, 40])
def test_the_stop_line_stands_at_the_signal_node_of_the_map(tmp_path: Path, metres: int) -> None:
    """The road ends 27 m before the middle. Nearer to it the road runs on, farther away it ends earlier."""
    net, osm = _crossroads(tmp_path, {"9": (metres, STOP)})
    links = Roads(net.root).links
    assert abs(_before_the_middle(net, "1") - metres) > 5
    report = rule.draw_stop_lines(net, osm)
    assert report["status"] == "measured" and report["stop_lines_on_the_map"] == 1, report
    assert _before_the_middle(net, "1") == pytest.approx(metres, abs=0.5)
    assert Roads(net.root).links == links
    assert net.root.get("junctionsEndpointShape") in {"true", "1"}  # every later netconvert keeps the ends


def test_the_stop_line_is_found_on_the_way_over_which_a_road_was_drawn_on(tmp_path: Path) -> None:
    """A join has swallowed the last piece of the road, and the road was drawn on over it: its own way ends 43 m before the road does."""
    net, osm = _crossroads(tmp_path, {"9": (40, STOP)}, more_nodes={"m": (-70, 0)})
    whole = '<way id="1"><nd ref="w"/><nd ref="9"/><nd ref="0"/>'
    text = osm.read_text()
    assert whole in text
    osm.write_text(text.replace(whole, '<way id="11"><nd ref="m"/><nd ref="9"/><nd ref="0"/><tag k="highway" v="primary"/></way><way id="1"><nd ref="w"/><nd ref="m"/>'))
    assert rule.draw_stop_lines(net, osm)["stop_lines_on_the_map"] == 1
    assert _before_the_middle(net, "1") == pytest.approx(40, abs=0.5)


def test_a_signal_for_the_other_direction_is_no_stop_line(tmp_path: Path) -> None:
    net, osm = _crossroads(tmp_path, {"9": (40, {**STOP, "traffic_signals:direction": "backward"})})
    before = _before_the_middle(net, "1")
    report = rule.draw_stop_lines(net, osm)
    assert report.get("stop_lines_on_the_map", 0) == 0 and _before_the_middle(net, "1") <= before + 0.5


@pytest.mark.parametrize("tags", [{"highway": "crossing", "crossing": "traffic_signals"}, {"highway": "traffic_signals", "crossing": "traffic_signals"}])
def test_cars_wait_before_a_crossing_with_a_light(tmp_path: Path, tags: dict[str, str]) -> None:
    net, osm = _crossroads(tmp_path, {"9": (12, tags)})
    rule.draw_stop_lines(net, osm)
    assert _before_the_middle(net, "1") == pytest.approx(12 + rule.CROSSING_M, abs=0.5)


def test_a_stop_line_node_goes_before_the_crossing_behind_it(tmp_path: Path) -> None:
    net, osm = _crossroads(tmp_path, {"8": (21, STOP), "9": (12, {"highway": "crossing", "crossing": "traffic_signals"})})
    rule.draw_stop_lines(net, osm)
    assert _before_the_middle(net, "1") == pytest.approx(21, abs=0.5)


@pytest.mark.parametrize("side_street", [False, True])
def test_a_signal_behind_a_road_that_comes_in_is_not_the_stop_line_of_this_road(tmp_path: Path, side_street: bool) -> None:
    way = '<way id="5"><nd ref="q"/><nd ref="p"/><tag k="highway" v="residential"/></way>' if side_street else ""
    net, osm = _crossroads(tmp_path, {"p": (20, {}), "9": (12, STOP)}, more_ways=way, more_nodes={"q": (-20, 80)})
    assert rule.draw_stop_lines(net, osm)["stop_lines_on_the_map"] == (0 if side_street else 1)


def test_without_a_signal_node_a_road_runs_on_to_a_car_before_the_first_path_of_others(tmp_path: Path) -> None:
    """On the map or without one: no road is shorter, and every stop line keeps a car length to the paths of the cross road."""
    net, _osm = _crossroads(tmp_path, {})
    was = {name: _before_the_middle(net, name) for name in ("1", "-2", "3", "-4")}
    report = rule.draw_stop_lines(net)
    assert report["status"] == "measured" and report["map"] == "none"
    for name, metres in was.items():
        now = _before_the_middle(net, name)
        assert now < metres - 5 and now >= rule.CLEAR_M, (name, metres, now)
    junction = rule._Junction(Roads(net.root), CENTRE)
    paths = junction.paths()
    assert all(junction.crossing_room(arm, paths) >= rule.CLEAR_M - 1.5 for arm in junction.arms.values() if arm.last)


def test_a_road_that_parts_before_its_stop_line_stays(tmp_path: Path) -> None:
    """The road to the north begins before the stop line, as a slip road does: cars would have to drive back to it."""
    net, osm = _crossroads(tmp_path, {"9": (4, STOP)})
    for edge in net.root.findall("edge"):
        if edge.get("id") == "4":  # leaves 24 m before the middle
            for element in (edge, *edge.findall("lane")):
                if element.get("shape"):
                    element.set("shape", " ".join(f"{x - 24:.2f},{y:.2f}" for x, y in points_of(element.get("shape", ""))))
    before = _before_the_middle(net, "1")
    report = rule.draw_stop_lines(net, osm)
    rows = [row for row in report["refused"] if row[1] == "1"]
    assert rows and rows[0][-1] == "the road parts before its stop line"
    assert _before_the_middle(net, "1") >= before - 15.0


@pytest.mark.parametrize("reason", ["the junction is no simple polygon", "netconvert ends a road elsewhere", "a corner in a lane",
                                    "two paths of one road cross", "two roads on the same ground", "a link changed"])
def test_a_junction_that_fails_keeps_its_old_drawing_and_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    net, osm = _crossroads(tmp_path, {"9": (14, STOP)})
    was = {name: Roads(net.root).length(name) for name in ("1", "-1", "2", "3")}
    monkeypatch.setattr(rule, "_faults", lambda junction, *_others: [(reason, set())])
    report = rule.draw_stop_lines(net, osm)
    assert report["status"] == "no_effect" and {row[3] for row in report["refused"]} == {reason}
    assert {name: Roads(net.root).length(name) for name in was} == was


def test_what_is_wrong_with_a_drawing_is_seen(tmp_path: Path) -> None:
    net, osm = _crossroads(tmp_path, {"9": (14, STOP)})
    roads = Roads(net.root)
    streets = rule._Map(osm, net.root, {"1", "2", "3", "4"})
    junction = rule._plan(roads, CENTRE, streets)
    assert junction.moved() and any(reason == "netconvert ends a road elsewhere" for reason, _names in rule._faults(junction, roads, roads, (set(), set())))
    crossing = ("1", 0, "4", 0), ("1", 1, "2", 0)
    fault = "two paths of one road cross"
    assert (fault, {"1", "4", "2"}) in rule._faults(junction, roads, roads, (set(), {crossing}))
    assert fault not in {reason for reason, _names in rule._faults(junction, roads, roads, ({crossing}, {crossing}))}  # it was there before
    bow = ET.Element("junction", shape="0,0 10,10 10,0 0,10")
    assert rule._loops(bow) == pytest.approx(25.0) and rule._loops(ET.Element("junction", shape="0,0 0,10 10,10 10,0")) == 0.0
    assert not rule._on_each_other(junction, roads)
    lane = roads.edges["3"].find("lane")
    lane.set("shape", roads.edges["1"].find("lane").get("shape"))  # two roads on one line
    assert rule._on_each_other(junction, roads)["1", "3"] > 100
    assert rule._corner([(0, 0), (10, 0), (10, 10)], 15.0) == pytest.approx(90.0) and rule._corner([(0, 0), (10, 0), (10, 10)], 5.0) == 0.0


def test_a_network_without_lights_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "a.nod.xml").write_text('<nodes><node id="a" x="0" y="0"/><node id="b" x="200" y="0"/><node id="c" x="400" y="0"/></nodes>')
    (tmp_path / "a.edg.xml").write_text('<edges><edge id="1" from="a" to="b"/><edge id="2" from="b" to="c"/></edges>')
    path = tmp_path / "a.net.xml"
    assert run_command(["netconvert", "-n", str(tmp_path / "a.nod.xml"), "-e", str(tmp_path / "a.edg.xml"), "-o", str(path)]).returncode == 0
    assert rule.draw_stop_lines(Net(path, tmp_path / "b.net.xml", 60.0))["status"] == "no_effect"
