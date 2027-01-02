"""Every way that the car network offers can be driven lane by lane, on small networks built by netconvert."""

from __future__ import annotations

import math
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.car_network import drivable
from astra_sumo.core.car_network.drivable import Lanes, make_drivable
from astra_sumo.core.car_network.model import Net, Roads
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

Links = set[tuple[str, int, str, int]]


def _geo(x: float, y: float) -> tuple[float, float]:
    """Longitude and latitude of a place some metres from 9 degrees east, 50 degrees north."""
    return 9.0 + x / (111320 * math.cos(math.radians(50.0))), 50.0 + y / 111229


def _net(tmp_path: Path, nodes: dict[str, tuple[float, float]], roads: dict[str, tuple[str, str, str]], links: Links,
         lights: tuple[str, ...] = ()) -> Path:
    """``roads``: from, to and the lanes from right to left: ``c`` for cars, ``b`` for buses; ``|`` is a line that nobody may cross."""
    lane = {"c": 'disallow="pedestrian"', "b": 'allow="bus"'}

    def lanes_of(pattern: str) -> str:
        parts, text, index = pattern.split("|"), "", 0
        for number, part in enumerate(parts):
            for at, kind in enumerate(part):
                lines = (' changeLeft="authority"' if at == len(part) - 1 and number < len(parts) - 1 else "") + (
                    ' changeRight="authority"' if at == 0 and number else "")
                text += f'<lane index="{index}" {lane[kind]}{lines}/>'
                index += 1
        return text

    texts = {
        "nod": "<nodes>" + "".join('<node id="{}" x="{:.8f}" y="{:.8f}" type="{}"/>'.format(
            n, *_geo(*place), "traffic_light" if n in lights else "priority") for n, place in nodes.items()) + "</nodes>",
        "edg": "<edges>" + "".join(
            f'<edge id="{n}" from="{a}" to="{b}" numLanes="{len(lanes.replace("|", ""))}" speed="13.89">{lanes_of(lanes)}</edge>'
            for n, (a, b, lanes) in roads.items()) + "</edges>",
        "con": "<connections>" + "".join(f'<connection from="{a}" fromLane="{i}" to="{b}" toLane="{j}"/>' for a, i, b, j in links)
               + "</connections>"}
    for kind, text in texts.items():
        (tmp_path / f"in.{kind}.xml").write_text(text)
    net = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "-x",
                        str(tmp_path / "in.con.xml"), "--no-turnarounds", "true", "--proj.utm", "true", "-o", str(net)])
    assert done.returncode == 0, done.stderr
    return net


def _map(tmp_path: Path, nodes: dict[str, tuple[float, float]], ways: dict[str, str], *bans: str) -> Path:
    """A map. ``ways``: the nodes of each one-way road; ``bans`` as in "no_right_turn side mid right": from, over, to; @k is a node."""
    text = "".join('<node id="{}" lon="{:.8f}" lat="{:.8f}"/>'.format(n, *_geo(*place)) for n, place in nodes.items())
    text += "".join(f'<way id="{n}">' + "".join(f'<nd ref="{node}"/>' for node in row.split())
                    + '<tag k="highway" v="primary"/><tag k="oneway" v="yes"/></way>' for n, row in ways.items())
    for number, (kind, start, *over, end) in enumerate(map(str.split, bans)):
        members = [("from", start), *(("via", way) for way in over), ("to", end)]
        text += f'<relation id="{number}">' + "".join(
            f'<member type="{"node" if way[0] == "@" else "way"}" ref="{way.lstrip("@")}" role="{role}"/>' for role, way in members) + (
            f'<tag k="type" v="restriction"/><tag k="restriction" v="{kind}"/></relation>')
    (tmp_path / "map.osm").write_text(f'<osm version="0.6">{text}</osm>')
    return tmp_path / "map.osm"


def _roads(net: Path) -> Roads:
    return Roads(ET.parse(net).getroot())


def _mended(net: Path, osm_file: Path | None = None) -> tuple[dict, Links]:
    """The report of the step, and the links that the network has now and did not have before. The network is in ``out.net.xml``."""
    city = Net(net, net.with_name("work.net.xml"), 60.0)
    before = Roads(city.root).links
    report = make_drivable(city, osm_file)
    after = Roads(city.root).links
    assert report["status"] in {"measured", "no_effect"}, report
    assert all(after.get(link) == classes for link, classes in before.items())
    city.tree.write(net.with_name("out.net.xml"), encoding="utf-8", xml_declaration=True)
    return report, set(after) - set(before)


def _arrived(net: Path, ways: list[str]) -> int:
    """How many cars get to the end of their way in SUMO, one for each way, all at once and nobody taken out."""
    cars = "".join(f'<vehicle id="{n}" depart="0" departLane="best"><route edges="{way}"/></vehicle>' for n, way in enumerate(ways))
    net.with_suffix(".rou.xml").write_text(f"<routes>{cars}</routes>")
    done = run_command(["sumo", "-n", str(net), "-r", str(net.with_suffix(".rou.xml")), "--time-to-teleport", "-1", "--end", "600",
                        "--tripinfo-output", str(net.with_suffix(".trips.xml")), "--no-step-log", "true"])
    assert done.returncode == 0, done.stderr
    return len(ET.parse(net.with_suffix(".trips.xml")).getroot().findall("tripinfo"))


def _behind_a_bus_lane(tmp_path: Path, feeder: str = "cc", second: bool = False) -> Path:
    """A road ``mid`` with a bus lane between its two car lanes. From ``in`` all cars come in on its left lane, ``right`` leaves from
    the other one. With ``second`` the road goes on after 150 m in a second piece with the same lanes (another speed would keep the two apart)."""
    nodes = {"a": (-300, 0), "j": (0, 0), "s": (0, -200), "k": (200, 0), "r": (200, -200), "e": (400, 0)}
    roads = {"in": ("a", "j", feeder), "side": ("s", "j", "c"), "mid": ("j", "k", "cbc"), "right": ("k", "r", "c"), "on": ("k", "e", "c")}
    links = {("in", len(feeder) - 1, "mid", 2), ("side", 0, "mid", 2), ("mid", 0, "right", 0), ("mid", 2, "on", 0)}
    return _net(tmp_path, nodes, roads, links)


def test_a_road_with_a_bus_lane_in_the_middle_is_entered_on_the_side_that_the_way_needs(tmp_path: Path) -> None:
    net = _behind_a_bus_lane(tmp_path)
    assert Lanes(_roads(net)).failing(0.0) == [("in", "mid", "right"), ("side", "mid", "right")]
    report, new = _mended(net)
    assert report["impossible"] == {"before": 2, "after": 0}
    assert new == {("in", 1, "mid", 0), ("side", 0, "mid", 0)}  # never onto lane 1, where the buses are
    assert _arrived(net, ["in mid right", "side mid right"]) == 0
    assert _arrived(net.with_name("out.net.xml"), ["in mid right", "side mid right", "in mid on", "side mid on"]) == 4


MID = {"a": (-300.0, 0.0), "j": (0.0, 0.0), "s": (0.0, -200.0), "k": (200.0, 0.0), "r": (200.0, -200.0), "e": (400.0, 0.0)}
MID_WAYS = {"in": "a j", "side": "s j", "mid": "j k", "right": "k r", "on": "k e"}


def test_a_way_that_the_map_forbids_is_named_and_not_opened(tmp_path: Path) -> None:
    osm = _map(tmp_path, MID, MID_WAYS, "no_right_turn side mid right")
    report, new = _mended(_behind_a_bus_lane(tmp_path), osm_file=osm)
    assert new == {("in", 1, "mid", 0)}
    assert report["not_offered"] == [{"way": ["side", "mid", "right"], "fault": "no lane leads there", "forbidden_by": "not side > mid > right"}]


@pytest.mark.parametrize("ban", ["no_right_turn stub mid right", "only_straight_on stub mid on"])
def test_a_ban_counts_that_starts_on_a_piece_inside_the_junction(tmp_path: Path, ban: str) -> None:
    """On the map the side street ends 7 m before the junction, and the ban starts on the stub between; the network has the stub no more."""
    osm = _map(tmp_path, {**MID, "x": (0.0, -7.0)}, {**MID_WAYS, "side": "s x", "stub": "x j"}, ban)
    report, new = _mended(_behind_a_bus_lane(tmp_path), osm_file=osm)
    assert new == {("in", 1, "mid", 0)}
    assert [(row["way"], row["forbidden_by"]) for row in report["not_offered"]] == [
        (["side", "mid", "right"], {"no": "not stub > mid > right", "only": "only stub > mid > on"}[ban.split("_")[0]])]


def test_a_restriction_that_the_network_has_set_aside_does_not_count_on_the_way_there(tmp_path: Path) -> None:
    """The map allows only ``on`` at the end of ``mid``, and ``mid`` leads to ``right`` all the same, because an arrow on the road names that
    turn (``turns``). A car that comes from further back has the same right. (The step asks the map only if a restriction on it runs over
    a road, as one does behind ``on``.)"""
    osm = _map(tmp_path, {**MID, "f": (500.0, 0.0), "g": (600.0, 0.0)}, {**MID_WAYS, "on2": "e f", "on3": "f g"},
               "only_straight_on mid @k on", "no_straight_on on on2 on3")
    report, new = _mended(_behind_a_bus_lane(tmp_path), osm_file=osm)
    assert new == {("in", 1, "mid", 0), ("side", 0, "mid", 0)} and not report["not_offered"]


@pytest.mark.parametrize(("lanes", "line"), [("cbc", False), ("c|cbc", True)])
def test_no_link_opens_a_forbidden_way_beside_the_one_it_is_for(tmp_path: Path, lanes: str, line: bool) -> None:
    """From ``in`` cars may go over ``mid`` to ``right`` but not to ``back``, and they come in beyond the bus lane. Where one lane leads to
    both roads there is no link that gives the one without the other; where a line parts the two lanes there is."""
    nodes = {**MID, "b": (60.0, -200.0)}
    last = len(lanes.replace("|", "")) - 1
    roads = {"in": ("a", "j", "c"), "side": ("s", "j", "c"), "mid": ("j", "k", lanes), "right": ("k", "r", "c"), "back": ("k", "b", "c"),
             "on": ("k", "e", "c")}
    links = {("in", 0, "mid", last), ("side", 0, "mid", 0), ("mid", 0, "back", 0), ("mid", 1 if line else 0, "right", 0), ("mid", last, "on", 0)}
    osm = _map(tmp_path, nodes, {**MID_WAYS, "back": "k b"}, "no_right_turn in mid back")
    report, new = _mended(_net(tmp_path, nodes, roads, links), osm_file=osm)
    wanted = [row for row in report["not_offered"] if row["way"] == ["in", "mid", "right"]]
    if line:
        assert ("in", 0, "mid", 1) in new and ("in", 0, "mid", 0) not in new and not wanted
    else:
        assert not {link for link in new if link[0] == "in"} and wanted[0]["forbidden_by"] == "not in > mid > back"


def test_no_link_opens_a_forbidden_way_that_comes_from_further_back(tmp_path: Path) -> None:
    """``first`` and ``other`` both come over ``in`` to ``mid`` beyond the bus lane. From ``first`` nobody may go to ``right``; a link for the
    cars of ``other`` would let them as well."""
    nodes = {**MID, "f": (-500.0, 0.0), "o": (-300.0, -200.0)}
    roads = {"first": ("f", "a", "c"), "other": ("o", "a", "c"), "in": ("a", "j", "c"), "side": ("s", "j", "c"), "mid": ("j", "k", "cbc"),
             "right": ("k", "r", "c"), "on": ("k", "e", "c")}
    links = {("first", 0, "in", 0), ("other", 0, "in", 0), ("in", 0, "mid", 2), ("side", 0, "mid", 0), ("mid", 0, "right", 0), ("mid", 2, "on", 0)}
    ways = {**MID_WAYS, "first": "f a", "other": "o a"}
    net = _net(tmp_path, nodes, roads, links)
    _report, new = _mended(net, osm_file=_map(tmp_path, nodes, ways))
    assert ("in", 0, "mid", 0) in new
    report, new = _mended(net, osm_file=_map(tmp_path, nodes, ways, "no_right_turn first in mid right"))
    assert ("in", 0, "mid", 0) not in new
    assert [row["forbidden_by"] for row in report["not_offered"] if row["way"] == ["in", "mid", "right"]] == ["not first > in > mid > right"]


@pytest.mark.parametrize("name", ["nowhere.osm.xml.gz", "not_packed.osm.xml.gz", "cut_off.osm.xml"])
def test_a_map_that_cannot_be_read_blocks_the_step_and_changes_nothing(tmp_path: Path, name: str) -> None:
    (tmp_path / "not_packed.osm.xml.gz").write_bytes(b"<osm/>")
    (tmp_path / "cut_off.osm.xml").write_text('<osm><node id="1" ')
    net = Net(_behind_a_bus_lane(tmp_path), tmp_path / "out.net.xml", 60.0)
    before = ET.tostring(net.root)
    report = make_drivable(net, tmp_path / name)
    assert (report["status"], report["reason"]) == ("blocked", "the_map_could_not_be_read")
    assert ET.tostring(net.root) == before


def test_a_link_for_buses_only_is_not_opened_to_cars(tmp_path: Path) -> None:
    """The only lane of ``in`` has a link to the right side of ``mid`` already, for buses. Cars get none there, and the way is named."""
    net = _behind_a_bus_lane(tmp_path, feeder="c")
    buses = tmp_path / "buses.con.xml"
    buses.write_text('<connections><connection from="in" to="mid" fromLane="0" toLane="0" allow="bus"/></connections>')
    done = run_command(["netconvert", "-s", str(net), "-x", str(buses), "-o", str(tmp_path / "buses.net.xml")])
    assert done.returncode == 0, done.stderr
    report, new = _mended(tmp_path / "buses.net.xml")
    after = _roads(tmp_path / "out.net.xml").links
    assert "passenger" not in after["in", 0, "mid", 0] and {link[0] for link in new} == {"side"}
    assert [row["way"] for row in report["not_offered"]] == [["in", "mid", "right"]]


@pytest.mark.parametrize(("pieces", "side"), [(7, 0), (10, 0), (10, 2), (15, 0), (15, 2)])
def test_the_link_lies_in_sight_of_the_place_where_the_lanes_part(tmp_path: Path, pieces: int, side: int) -> None:
    """A bus lane runs between the car lanes over many junctions, and the exit at its end leaves from the other side. A car in SUMO looks
    eight roads ahead; a link further away looks the same to it as the one that leads into the trap."""
    nodes, roads, links = {"a": (-300.0, 0.0), "r": (pieces * 60.0, -200.0), "e": (pieces * 60.0 + 200, 0.0), "m0": (0.0, 0.0)}, {}, set()
    for number in range(pieces):
        nodes |= {f"m{number + 1}": ((number + 1) * 60.0, 0.0), f"s{number}": (number * 60.0, -150.0)}
        roads |= {f"p{number}": (f"m{number}", f"m{number + 1}", "cbc"), f"s{number}": (f"s{number}", f"m{number}", "c")}
        links |= {(f"s{number}", 0, f"p{number}", side)}
        links |= {(f"p{number - 1}", lane, f"p{number}", lane) for lane in range(3)} if number else set()
    roads |= {"in": ("a", "m0", "c"), "right": (f"m{pieces}", "r", "c"), "on": (f"m{pieces}", "e", "cb")}
    links |= {("in", 0, "p0", 2 - side), (f"p{pieces - 1}", side, "right", 0), (f"p{pieces - 1}", 2 - side, "on", 0)}
    net = _net(tmp_path, nodes, roads, links)
    way = " ".join(["in", *(f"p{number}" for number in range(pieces)), "right"])
    assert _arrived(net, [way]) == 0
    report, _new = _mended(net)
    assert report["impossible"]["after"] == 0
    assert _arrived(tmp_path / "out.net.xml", [way]) == 1


def _two_streams(tmp_path: Path, metres: float) -> Path:
    """Two roads of one lane that come together on a piece of two lanes and part again behind it: who comes in on the right and wants
    to go left has to pass the cars that do it the other way round."""
    nodes = {"a1": (-200, -60), "a2": (-200, 60), "p": (0, 0), "q": (metres, 0), "c": (metres + 200, -60), "d": (metres + 200, 60)}
    roads = {"a1": ("a1", "p", "c"), "a2": ("a2", "p", "c"), "piece": ("p", "q", "cc"), "c": ("q", "c", "c"), "d": ("q", "d", "c")}
    return _net(tmp_path, nodes, roads, {("a1", 0, "piece", 0), ("a2", 0, "piece", 1), ("piece", 0, "c", 0), ("piece", 1, "d", 0)})


def test_a_piece_without_room_for_a_lane_change_is_entered_on_the_lane_that_the_way_needs(tmp_path: Path) -> None:
    net = _two_streams(tmp_path, 20.0)
    assert 7.5 < _roads(net).length("piece") < 30.0
    lanes = Lanes(_roads(net))
    assert lanes.failing(0.0) == [] and lanes.failing(30.0) == [("a1", "piece", "d"), ("a2", "piece", "c")]
    report, new = _mended(net)
    assert new == {("a1", 0, "piece", 1), ("a2", 0, "piece", 0)}
    assert report["no_room"] == {"before": 2, "after": 0} and report["impossible"] == {"before": 0, "after": 0}


def test_a_piece_with_room_for_a_lane_change_stays_as_it_is(tmp_path: Path) -> None:
    net = _two_streams(tmp_path, 80.0)
    assert _roads(net).length("piece") > 30.0
    report, new = _mended(net)
    assert report["status"] == "no_effect" and not new


def test_lanes_keep_their_order_when_a_road_gets_a_link(tmp_path: Path) -> None:
    """Two lanes lead into the two right lanes of a short piece; its third lane is needed for the left turn. The left lane gets the link,
    because the right one would change sides with it inside the junction."""
    nodes = {"a": (-300, 0), "p": (0, 0), "q": (22, 0), "s": (0, -200), "c": (200, -60), "d": (200, 60)}
    roads = {"in": ("a", "p", "cc"), "side": ("s", "p", "c"), "piece": ("p", "q", "ccc"), "c": ("q", "c", "cc"), "d": ("q", "d", "c")}
    links = {("in", 0, "piece", 0), ("in", 0, "piece", 1), ("in", 1, "piece", 1), ("side", 0, "piece", 2), ("piece", 0, "c", 0),
             ("piece", 1, "c", 1), ("piece", 2, "d", 0)}
    _report, new = _mended(_net(tmp_path, nodes, roads, links))
    assert ("in", 1, "piece", 2) in new and ("in", 0, "piece", 2) not in new


def test_a_link_that_a_junction_cannot_take_is_left_out_and_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same fault at two junctions; the one in the west has as many links as SUMO loads already. The other gets its link."""
    nodes, roads, links = {}, {}, set()
    for name, x in (("w", 0), ("e", 1000)):
        nodes |= {f"{name}a": (x - 300, 0), f"{name}j": (x, 0), f"{name}k": (x + 200, 0), f"{name}r": (x + 200, -200), f"{name}o": (x + 400, 0)}
        roads |= {f"{name}in": (f"{name}a", f"{name}j", "c"), f"{name}mid": (f"{name}j", f"{name}k", "cbc"),
                  f"{name}right": (f"{name}k", f"{name}r", "c"), f"{name}on": (f"{name}k", f"{name}o", "c")}
        links |= {(f"{name}in", 0, f"{name}mid", 2), (f"{name}mid", 0, f"{name}right", 0), (f"{name}mid", 2, f"{name}on", 0)}
    nodes |= {"wn": (0, 200), "ws": (0, -200)}
    roads |= {"wside": ("wn", "wj", "c"), "waway": ("wj", "ws", "c")}
    links |= {("wside", 0, "wmid", 2), ("wside", 0, "waway", 0), ("win", 0, "waway", 0)}
    monkeypatch.setattr(drivable, "LINK_LIMIT", 4)
    report, new = _mended(_net(tmp_path, nodes, roads, links))
    assert new == {("ein", 0, "emid", 0)}
    assert report["links_refused_count"] == 2 and {row[0] for row in report["links_refused"]} == {"win", "wside"}
    assert {(tuple(row["way"]), row["forbidden_by"]) for row in report["not_offered"]} == {(("win", "wmid", "wright"), None),
                                                                                         (("wside", "wmid", "wright"), None)}


def test_no_turn_is_opened_and_no_lane_gets_a_new_direction(tmp_path: Path) -> None:
    """The left lane of ``in`` leads straight on only. The way to ``right`` starts on the lane that leads into ``mid``, and no other."""
    net = _behind_a_bus_lane(tmp_path)
    before = _roads(net)
    _report, new = _mended(net)
    leads = {(road, lane, other) for road, lane, other, _end in before.links}
    assert {(road, lane, other) for road, lane, other, _end in new} <= leads


def test_a_bus_lane_that_goes_on_is_crossed_at_the_junction_and_not_in_the_middle_of_the_road(tmp_path: Path) -> None:
    nodes = {"a": (-300, 0), "j": (0, 0), "s": (0, -200), "m": (150, 0), "k": (300, 0), "r": (300, -200), "e": (500, 0)}
    roads = {"in": ("a", "j", "c"), "side": ("s", "j", "c"), "mid1": ("j", "m", "cbc"), "mid2": ("m", "k", "cbcc"),
             "right": ("k", "r", "c"), "on": ("k", "e", "cc")}
    links = {("in", 0, "mid1", 2), ("side", 0, "mid1", 0), *(("mid1", lane, "mid2", lane) for lane in range(3)), ("mid1", 2, "mid2", 3),
             ("mid2", 0, "right", 0), ("mid2", 2, "on", 0), ("mid2", 3, "on", 1)}
    net = _net(tmp_path, nodes, roads, links)
    assert Lanes(_roads(net)).failing(0.0) == [("in", "mid1", "mid2", "right"), ("side", "mid1", "mid2", "on")]
    _report, new = _mended(net)
    assert new == {("in", 0, "mid1", 0), ("side", 0, "mid1", 2)}


@pytest.mark.parametrize("light", [True, False])
def test_at_a_light_a_car_crosses_a_bus_lane_behind_the_bus(tmp_path: Path, light: bool) -> None:
    """The bus lane at the kerb goes on over the junction, a lane for right turns begins on its right. Bus and car have the same green."""
    nodes = {**MID, "n": (0.0, 200.0)}
    roads = {"in": ("a", "j", "bc"), "side": ("s", "j", "c"), "north": ("j", "n", "c"), "mid": ("j", "k", "cbc"), "right": ("k", "r", "c"),
             "on": ("k", "e", "bc")}
    links = {("in", 0, "mid", 1), ("in", 1, "mid", 2), ("side", 0, "mid", 2), ("side", 0, "north", 0), ("mid", 0, "right", 0),
             ("mid", 1, "on", 0), ("mid", 2, "on", 1)}
    _report, new = _mended(_net(tmp_path, nodes, roads, links, ("j",) if light else ()))
    assert ("in", 1, "mid", 0) in new
    root = ET.parse(tmp_path / "out.net.xml").getroot()
    speed = {(link.get("from"), int(link.get("fromLane", "0")), link.get("to"), int(link.get("toLane", "0"))): link.get("speed")
             for link in root.findall("connection")}
    assert speed["in", 1, "mid", 0] == ("4.17" if light else None)
    assert speed["side", 0, "mid", 0] is None and speed["in", 1, "mid", 2] is None  # nobody is crossed there


def test_a_lane_that_begins_behind_a_bus_lane_is_entered_in_the_middle_of_the_road(tmp_path: Path) -> None:
    """The bus lane runs at the kerb; 40 m before the junction a lane for right turns begins on its right, and nobody leads there."""
    nodes = {"a": (-300, 0), "m": (0, 0), "k": (60, 0), "r": (60, -200), "e": (300, 0)}
    roads = {"in": ("a", "m", "bc"), "mid": ("m", "k", "cbc"), "right": ("k", "r", "c"), "on": ("k", "e", "bc")}
    links = {("in", 0, "mid", 1), ("in", 1, "mid", 2), ("mid", 0, "right", 0), ("mid", 1, "on", 0), ("mid", 2, "on", 1)}
    net = _net(tmp_path, nodes, roads, links)
    _report, new = _mended(net)
    assert new == {("in", 1, "mid", 0)}


def test_a_zipper_in_front_of_a_short_road_whose_lanes_part_becomes_an_ordinary_merge(tmp_path: Path) -> None:
    """The left two of three lanes merge 16 m before the lanes part. In SUMO a car on the left lane that wants to go right cannot get to
    the middle lane near a zipper, and stands at the merge for good."""
    nodes = {"a": (-300, 0), "z": (0, 0), "k": (25, 0), "r": (200, -100), "e": (200, 100)}
    roads = {"in": ("a", "z", "ccc"), "short": ("z", "k", "cc"), "right": ("k", "r", "c"), "left": ("k", "e", "c")}
    links = {("in", 0, "short", 0), ("in", 1, "short", 1), ("in", 2, "short", 1), ("short", 0, "right", 0), ("short", 1, "left", 0)}
    net = _net(tmp_path, nodes, roads, links)
    text = net.read_text()
    net.write_text(text.replace('<junction id="z" type="priority"', '<junction id="z" type="zipper"'))
    assert net.read_text() != text
    report, new = _mended(net)
    assert report["zippers_to_merges"] == ["z"] and not new
    kinds = {junction.get("id"): junction.get("type") for junction in ET.parse(net.with_name("out.net.xml")).getroot().findall("junction")}
    assert kinds["z"] == "priority"


@pytest.mark.parametrize(("pieces", "mended"), [((20.0, 20.0), True), ((25.0, 25.0), False)])
def test_the_metres_of_a_road_that_is_cut_into_pieces_add_up(tmp_path: Path, pieces: tuple[float, float], mended: bool) -> None:
    """Two streams against each other on a road cut by another speed: 42 m in all are too short, 52 m are enough, 30 m has no piece."""
    first, second = pieces
    nodes = {"a1": (-200, -60), "a2": (-200, 60), "p": (0, 0), "m": (first, 0), "q": (first + second, 0), "c": (first + second + 200, -60),
             "d": (first + second + 200, 60)}
    roads = {"a1": ("a1", "p", "c"), "a2": ("a2", "p", "c"), "one": ("p", "m", "cc"), "two": ("m", "q", "cc"), "c": ("q", "c", "c"),
             "d": ("q", "d", "c")}
    links = {("a1", 0, "one", 0), ("a2", 0, "one", 1), ("one", 0, "two", 0), ("one", 1, "two", 1), ("two", 0, "c", 0), ("two", 1, "d", 0)}
    net = _net(tmp_path, nodes, roads, links)
    text = net.read_text().split('<edge id="two"')
    net.write_text('<edge id="two"'.join([text[0], text[1].replace('speed="13.89"', 'speed="8.33"', 2)]))
    lanes = Lanes(_roads(net))
    assert max(lanes.length["one"], lanes.length["two"]) < 30.0 and (lanes.length["one"] + lanes.length["two"] < 45.0) == mended
    _report, new = _mended(net)
    assert new == ({("a1", 0, "one", 1), ("a2", 0, "one", 0)} if mended else set())


@pytest.mark.parametrize("across", [True, False])
def test_no_link_lets_a_lane_cut_across_the_lane_beside_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, across: bool) -> None:
    """The left lane needs the right lane of the short road for the turn behind it. Where the way there crosses that of the lane beside it, as it is
    drawn, it gets no link and is named: SUMO gives no right of way between the lanes of one road, and lets their cars hit each other."""
    nodes = {"west": (-200.0, 0.0), "fork": (0.0, 0.0), "next": (22.0, 0.0), "east": (250.0, 0.0), "south": (40.0, -200.0), "side": (-60.0, -200.0)}
    roads = {"in": ("west", "fork", "cc"), "mid": ("fork", "next", "ccc"), "on": ("next", "east", "cc"), "right": ("next", "south", "c"), "side": ("fork", "side", "c")}
    net = _net(tmp_path, nodes, roads, {("in", 1, "mid", 2), ("mid", 2, "on", 1), ("mid", 1, "on", 0), ("mid", 0, "right", 0), ("in", 0, "side", 0)})
    pair = frozenset({("in", 1, "mid", 0), ("in", 0, "side", 0)})
    monkeypatch.setattr(drivable, "lanes_across", lambda net, links: ({pair} if across and pair <= Roads(net.root).links.keys() else set(), set()))
    report, new = _mended(net)
    assert new == (set() if across else {("in", 1, "mid", 0)})
    assert [row["way"] for row in report["not_offered"]] == ([["in", "mid", "right"]] if across else [])
    assert report["links_refused"] == ([["in", 1, "mid", 0]] if across else [])
