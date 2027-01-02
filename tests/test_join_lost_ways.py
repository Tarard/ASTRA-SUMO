"""A join at import takes no way from cars: small maps through the whole import, built by netconvert."""

from __future__ import annotations

import math
from pathlib import Path
import shutil
from typing import Any
from xml.sax.saxutils import quoteattr

import pytest

from astra_sumo.core.lane_joins import LaneNet, _car_lane_groups, read_lane_net, undrivable_paths
from astra_sumo.core.osm_network import build_osm_network
from astra_sumo.core.split_junctions import NetView, lost_ways, osm_turn_restrictions, read_net

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

LAT, LON = 51.0, 13.7
STREET = {"highway": "residential", "sidewalk": "both"}
MAIN = {"highway": "secondary", "sidewalk": "both"}
ONE_WAY = {"highway": "secondary", "oneway": "yes"}
CROSSING = {"highway": "footway", "footway": "crossing"}
Way = tuple[str, dict[str, str]]  # its nodes in a row, its tags


def _osm(nodes: dict[str, tuple[float, float]], ways: dict[str, Way], lights: str, restriction: dict[str, str] | None) -> str:
    """``nodes`` in metres. ``restriction``: its tags, and ``from``, ``via`` and ``to`` as in "way 10", "way 10 20" or "node 2"."""
    def tags(row: dict[str, str]) -> str:
        return "".join(f"<tag k={quoteattr(key)} v={quoteattr(value)}/>" for key, value in row.items())

    text = "".join(f'<node id="{name}" lat="{LAT + y / 111229:.8f}" lon="{LON + x / (111320 * math.cos(math.radians(LAT))):.8f}">'
                   f'{tags({"highway": "traffic_signals"}) if name in lights.split() else ""}</node>' for name, (x, y) in nodes.items())
    text += "".join(f'<way id="{name}">' + "".join(f'<nd ref="{node}"/>' for node in row.split()) + tags(more) + "</way>"
                    for name, (row, more) in ways.items())
    if restriction:
        members = "".join(f'<member type="{restriction[role].split()[0]}" ref="{ref}" role="{role}"/>' for role in ("from", "via", "to")
                          for ref in restriction[role].split()[1:])
        more = {key: value for key, value in restriction.items() if key not in {"from", "via", "to"}}
        text += f'<relation id="900">{members}{tags({"type": "restriction", **more})}</relation>'
    return f'<osm version="0.6">{text}</osm>'


def _built(tmp_path: Path, nodes: dict[str, tuple[float, float]], ways: dict[str, Way], *, lights: str,
           restriction: dict[str, str] | None = None) -> tuple[dict[str, Any], LaneNet]:
    """What the import says of its signals and joins, and the network it makes."""
    source = tmp_path / "area.osm.xml"
    source.write_text(_osm(nodes, ways, lights, restriction), encoding="utf-8")
    report = build_osm_network(bbox="13.6,50.9,13.9,51.1", output_dir=tmp_path / "out", prefix="demo", source_osm_path=source,
                               netconvert_profile="multimodal", allowed_highways={"secondary", "secondary_link", "residential", "footway"})
    assert report["status"] == "pass", report
    return report["netconvert_signal_grouping"], read_lane_net(Path(report["net_file"]))


def _lost_at_joins(grouping: dict[str, Any], join_count: int = 1) -> dict[str, list[list[str]]]:
    """The ways that joins took away, by joined junction. Every join stands all the same, and no road lacks a way in the end."""
    joining = grouping["split_junction_joins"]
    assert (joining["join_count"], joining["dropped_joins"], grouping["plain_finish"]["remaining_lost_ways"]) == (join_count, [], [])
    return joining["lost_way_joins"]


def _gets_to(net: LaneNet, road: str, lane: int) -> set[str]:
    """The roads a car gets to from a lane and those beside it, as far as the next lane closed to cars."""
    groups = _car_lane_groups(net, road)
    return {other for start, targets in net.car_links(road).items() if groups[start] == groups[lane] for other, _ in targets}


# A road from the south (10) crosses a street with two carriageways: to the east (20) at node 2, to the west (21) at node 3, 10 m on.
TWO_CARRIAGEWAYS = {"1": (0, -200), "2": (0, 0), "3": (0, 10), "4": (0, 200), "5": (-200, 0), "6": (200, 0), "7": (200, 10), "8": (-200, 10)}
EAST, WEST = ("5 2 6", {**ONE_WAY, "lanes": "2"}), ("7 3 8", {**ONE_WAY, "lanes": "2"})
BESIDE_THE_CYCLE_LANE = {"10": ("1 2", {**ONE_WAY, "lanes": "3", "cycleway:right": "lane", "sidewalk": "both"}),
                         "11": ("2 3", {**ONE_WAY, "lanes": "3"}), "12": ("3 4", STREET), "20": EAST, "21": WEST}


def test_a_way_that_only_the_cycle_lane_keeps_goes_to_a_car_lane_too(tmp_path: Path) -> None:
    """Three car lanes beside a pavement and a cycle lane. The street straight on has one lane, and in the joined junction netconvert
    leads the cycle lane into it, the outer car lanes elsewhere and the middle one nowhere."""
    grouping, net = _built(tmp_path, TWO_CARRIAGEWAYS, BESIDE_THE_CYCLE_LANE, lights="2 3")
    assert [lane.car for lane in net.lanes["10"]] == [False, False, True, True, True]
    assert {lane: {road for road, _ in targets} for lane, targets in net.car_links("10").items()} == {2: {"20#1"}, 3: {"12"}, 4: {"21#1"}}
    assert _lost_at_joins(grouping) == {"cluster_2_3": [["10", "12"]]}


def test_a_street_that_goes_on_behind_a_crossing_street_keeps_its_way(tmp_path: Path) -> None:
    """Straight on over 10 m of the crossing street. A lane for bicycles goes off at the first node, closed to cars by a restriction
    with an exception. netconvert then keeps the links of that node alone: after a join the street only had the turn to the west."""
    nodes = {"1": (0, -200), "2": (0, 0), "3": (10, 0), "4": (10, 200), "5": (-200, 0), "6": (200, 0), "7": (-60, 200)}
    grouping, net = _built(tmp_path, nodes, {"10": ("1 2", STREET), "11": ("3 4", STREET), "12": ("7 2", STREET), "20": ("5 2 3 6", MAIN)},
                          lights="2 3", restriction={"from": "way 10", "via": "node 2", "to": "way 12", "restriction": "no_straight_on",
                                                     "except": "bicycle"})
    assert _gets_to(net, "10", 1) >= {"11", "20#2", "-20#0"} and "-12" not in _gets_to(net, "10", 1)
    assert _lost_at_joins(grouping) == {"cluster_2_3": [["10", "11"], ["10", "20#2"]]}


def test_a_road_keeps_its_way_straight_on_over_three_short_pieces(tmp_path: Path) -> None:
    """A foot crossing and two side streets cut the road behind the first node. After a join cars only got into the side street to the
    south, and back."""
    nodes = {"1": (-200, 0), "2": (0, 0), "3": (9, 0), "4": (15, 0), "5": (21, 0), "6": (200, 0), "7": (0, -200), "8": (0, 200),
             "9": (9, -15), "10": (9, 15), "11": (15, -150), "12": (21, 150)}
    grouping, net = _built(tmp_path, nodes, {
        "20": ("1 2", MAIN), "21": ("2 3 4 5 6", MAIN), "30": ("7 2", STREET), "31": ("2 8", STREET), "32": ("11 4", STREET),
        "33": ("5 12", STREET), "40": ("9 3 10", CROSSING)}, lights="2 4", restriction={
            "from": "way 20", "via": "node 2", "to": "way 31", "restriction": "no_left_turn", "except": "psv"})
    assert _gets_to(net, "20", 1) >= {"21#3", "-30", "-32", "33"} and "31" not in _gets_to(net, "20", 1)
    assert _lost_at_joins(grouping) == {"cluster_2_3_4_5": [["20", "-32"], ["20", "21#3"], ["20", "33"]]}


def test_a_way_that_comes_back_does_not_hide_that_another_one_is_missing(tmp_path: Path) -> None:
    """The cycle lane takes the way straight on, and the restriction with an exception the one to the south. The rule that opens what a cycle lane
    holds acts only where cars cannot leave a road: it has to look before the way to the south is put back."""
    nodes = {"1": (0, 0), "2": (10, 0), "3": (-180, 0), "4": (190, 0), "5": (0, 180), "6": (10, -180)}
    road = {**MAIN, "sidewalk": "both", "cycleway:both": "lane"}
    _grouping, net = _built(tmp_path, nodes, {
        "20": ("3 1", road), "13": ("1 2", {**road, "lanes": "4"}), "21": ("2 4", STREET), "11": ("1 5", STREET), "12": ("2 6", STREET),
        "30": ("3 5", MAIN), "31": ("5 4", MAIN), "32": ("3 6", MAIN), "33": ("6 4", MAIN)}, lights="1 2", restriction={
            "from": "way 20", "via": "node 1", "to": "way 11", "restriction": "no_left_turn", "except": "psv"})
    assert _gets_to(net, "20", net.car_lanes("20")[0]) >= {"21", "12"}


BUS_LANE = {**ONE_WAY, "lanes": "3", "bus:lanes": "yes|designated|yes", "vehicle:lanes": "yes|no|yes"}


def test_a_car_that_comes_in_on_one_side_of_a_bus_lane_is_not_trapped_there(tmp_path: Path) -> None:
    """A side street leads only into the car lane on the right of a bus lane. On the pieces inside the junction its cars could change lanes,
    after the join they could not turn left and stood there for good. The road has the way all the same: from its left lane."""
    nodes = {**TWO_CARRIAGEWAYS, "9": (0, -150), "10": (0, -100), "11": (150, -150), "12": (150, -100)}
    grouping, net = _built(tmp_path, nodes, {
        "10": ("1 9 10 2", BUS_LANE), "11": ("2 3", {**ONE_WAY, "lanes": "3"}), "12": ("3 4", MAIN), "20": EAST, "21": WEST,
        "30": ("11 9", {**ONE_WAY, "lanes": "1"}), "31": ("10 12", {**ONE_WAY, "lanes": "1"})}, lights="2 3")
    assert net.car_links("30") == {0: {("10#1", 0)}} and net.car_lanes("10#1") == net.car_lanes("10#2") == [0, 2]
    assert _gets_to(net, "10#2", 0) == {"12", "20#1", "21#1"} and not undrivable_paths(net)
    assert ["10#2", "21#1"] in _lost_at_joins(grouping)["cluster_2_3"]


def test_cars_that_choose_their_side_of_a_bus_lane_need_no_link_across_it(tmp_path: Path) -> None:
    """The right lane leads to the right and straight on, the left lane to the left, as before many lights."""
    grouping, net = _built(tmp_path, TWO_CARRIAGEWAYS, {
        "10": ("1 2", BUS_LANE), "11": ("2 3", {**ONE_WAY, "lanes": "3"}), "12": ("3 4", MAIN), "20": EAST, "21": WEST}, lights="2 3")
    assert _gets_to(net, "10", 0) == {"12", "20#1"} and _gets_to(net, "10", 2) == {"21#1"}
    assert _lost_at_joins(grouping) == {"cluster_2_3": [["10", "12"], ["10", "21#1"]]}


@pytest.mark.parametrize("says", [
    {"restriction": "no_straight_on", "from": "way 10", "via": "way 11", "to": "way 12"},
    {"restriction": "only_left_turn", "from": "way 10", "via": "way 11", "to": "way 21"},
    {"restriction": "no_entry", "from": "way 11 21", "via": "node 3", "to": "way 12"},
    {"restriction:motor_vehicle": "no_straight_on", "from": "way 11", "via": "node 3", "to": "way 12"}])
def test_a_way_that_the_map_forbids_is_not_missed(tmp_path: Path, says: dict[str, str]) -> None:
    """netconvert reads no restriction that names a way in place of a node, or several roads, or cars alone: the network has the way before
    the join."""
    grouping, net = _built(tmp_path, TWO_CARRIAGEWAYS, BESIDE_THE_CYCLE_LANE, lights="2 3", restriction=says)
    assert "12" not in _gets_to(net, "10", 3) and _lost_at_joins(grouping) == {}


def test_a_turn_back_round_the_end_of_an_island_is_no_way(tmp_path: Path) -> None:
    """A street parts into two carriageways, and a foot crossing leads over both. Before the join cars can turn round the end of the
    island. The lights stand 200 m on, where a street crosses both carriageways: without one the import joins nothing."""
    nodes = {"1": (-200, 0), "2": (0, 0), "3": (8, -4), "4": (8, 4), "5": (200, -4), "6": (200, 4), "7": (8, -25), "8": (8, 25),
             "9": (200, -200), "10": (200, 200), "11": (400, -4), "12": (400, 4)}
    grouping, net = _built(tmp_path, nodes, {
        "20": ("1 2", {"highway": "secondary"}), "21": ("2 3 5 11", ONE_WAY), "22": ("12 6 4 2", ONE_WAY), "30": ("9 5 6 10", STREET),
        "40": ("7 3 4 8", CROSSING)}, lights="5 6")
    assert _gets_to(net, "22#1", 0) == {"-20"} and _lost_at_joins(grouping, join_count=2) == {}


@pytest.mark.parametrize(("says", "roads"), [
    ({"restriction": "no_entry", "from": "way 11 21", "to": "way 12"}, {("11", "12"), ("21", "12")}),
    ({"restriction": "no_exit", "from": "way 11", "to": "way 12 21"}, {("11", "12"), ("11", "21")}),
    ({"restriction": "no_left_turn", "from": "way 11 21", "to": "way 12"}, set()),
    ({"restriction:motorcar": "no_left_turn", "from": "way 11", "to": "way 12"}, {("11", "12")}),
    # What is said to cars alone comes first, and the exception is one of the general word.
    ({"restriction:motor_vehicle": "no_left_turn", "restriction": "no_entry", "except": "motorcar", "from": "way 11", "to": "way 12"}, {("11", "12")}),
    ({"restriction": "no_left_turn", "except": "psv;motorcar", "from": "way 11", "to": "way 12"}, set()),
    ({"restriction:hgv": "no_left_turn", "from": "way 11", "to": "way 12"}, set()),
])
def test_which_restrictions_of_the_map_hold_for_cars(tmp_path: Path, says: dict[str, str], roads: set[tuple[str, str]]) -> None:
    (tmp_path / "area.osm.xml").write_text(_osm({}, {}, "", {"via": "node 3", **says}), encoding="utf-8")
    assert {(row["from"], row["to"]) for row in osm_turn_restrictions(tmp_path / "area.osm.xml")} == roads


PLACES = {"s": (0, -200), "a": (0, 0), "b": (0, 10), "n": (0, 200), "e": (200, 0), "w": (-200, 10)}
ROADS = {"10": ("s", "a"), "11": ("a", "b"), "-11": ("b", "a"), "12": ("b", "n"), "20": ("a", "e"), "30": ("w", "b")}


def _two_halves(links: str) -> NetView:
    """A junction in two halves a and b, every road with one lane. ``links``: "10>11" where the first road leads into the second."""
    view = NetView()
    for name, (start, end) in ROADS.items():
        view.edges[name] = (start, end, [math.dist(PLACES[start], PLACES[end])], True, True)
        view.car_lanes[name], view.lines[name] = {0: frozenset({0})}, [PLACES[start], PLACES[end]]
        view.outgoing.setdefault(start, []).append(name)
        view.incoming.setdefault(end, []).append(name)
    for road, following in (link.split(">") for link in links.split()):
        view.car_links.setdefault(road, set()).add((0, following, 0))
        view.passenger_links.setdefault(road, set()).add(following)
    return view


@pytest.mark.parametrize(("links", "restrictions", "lost"), [
    ("10>11 11>12 30>12", [], {("10", "12"), ("30", "12")}),
    # The right turn into 20 is forbidden at a. Over to b and back is no way round that.
    ("10>11 11>12 11>-11 -11>20", [], {("10", "12")}),
    # Beside a restriction with an exception netconvert leaves a lane open to cars.
    ("10>11 10>20 11>12", [{"restriction": "only_right_turn", "from": "10", "via": "a", "to": "20"}], {("10", "20")}),
    ("10>11 10>20 11>12", [{"restriction": "no_right_turn", "from": "10", "via": "a", "to": "20"}], {("10", "12")}),
])
def test_a_way_passes_a_node_once_and_keeps_the_restrictions_there(tmp_path: Path, links: str, restrictions: list[dict[str, str]],
                                                                  lost: set[tuple[str, str]]) -> None:
    (tmp_path / "area.osm.xml").write_text("<osm/>")
    nothing_left = NetView(junctions={"cluster_a_b": ("priority", 0.0, 5.0)})
    found = lost_ways(_two_halves(links), nothing_left, [["a", "b"]], restrictions, tmp_path / "area.osm.xml")
    assert found == {"cluster_a_b": {way: {(0, 0)} for way in lost}}


def test_a_bus_lane_and_a_line_part_the_car_lanes_of_a_road(tmp_path: Path) -> None:
    net = tmp_path / "line.net.xml"
    lanes = "".join(f'<lane id="r_{index}" index="{index}" length="50" shape="0,{3 * index} 50,{3 * index}" {more}/>' for index, more in enumerate(
        ("", 'changeRight="bus"', 'allow="bus"', "")))
    net.write_text(f'<net><edge id="r" from="a" to="b">{lanes}</edge></net>', encoding="utf-8")
    assert read_net(net).car_lanes == {"r": {0: {0, 1}, 1: {1}, 3: {3}}}


# A street of two carriageways, to the east (20 and 22) and to the west (21), is crossed by another (30) at the lit nodes 2 and 3. Seven metres
# before the first a link road (25) leaves for the other carriageway in a half circle round the end of the island.
ISLAND = {"1": (-200, -3), "2": (0, -3), "3": (0, 3), "4": (200, -3), "5": (200, 3), "6": (-200, 3), "7": (0, -200), "8": (0, 200),
          **{f"1{at}": (-7 + 2 * math.sin(math.pi * at / 8) + at / 8, -3 * math.cos(math.pi * at / 8)) for at in range(9)}}
RING = {**ONE_WAY, "lanes": "2", "name": "Ring"}


def _street_with_an_island(link: dict[str, str], **more: str) -> dict[str, Way]:
    return {"20": ("1 10", {**RING, **more}), "22": ("10 2 4", RING), "21": ("5 3 18 6", RING), "30": ("7 2 3 8", MAIN),
            "25": (" ".join(f"1{at}" for at in range(9)), {"oneway": "yes", "lanes": "1", "name": "Ring", **link})}


@pytest.mark.parametrize(("link", "painted", "there"), [
    ({"highway": "secondary_link"}, {}, True),
    ({"highway": "secondary_link"}, {"turn:lanes": "left|through"}, True),
    # Straight-on arrows on all lanes before the link forbid turning onto it.
    ({"highway": "secondary_link"}, {"turn:lanes": "through|through"}, False),
    # Any other piece of road is an accident of the map, unless an arrow for turning back leads over it.
    ({"highway": "secondary"}, {}, False),
    ({"highway": "secondary"}, {"turn:lanes": "reverse;left|through"}, True),
])
def test_a_road_made_for_turning_round_keeps_its_way(tmp_path: Path, link: dict[str, str], painted: dict[str, str], there: bool) -> None:
    """The join takes up the link road with both its ends, and netconvert makes no way back at a junction."""
    grouping, net = _built(tmp_path, ISLAND, _street_with_an_island(link, **painted), lights="2 3")
    assert _lost_at_joins(grouping) == ({"cluster_10_18_2_3": [["20", "21#2"]]} if there else {})
    assert ("21#2" in _gets_to(net, "20", 1)) == there


@pytest.mark.parametrize(("more", "there"), [
    ({}, True),
    # From the end of the link a street goes on, or another street comes onto it: then it is there for a turn to the left.
    ({"street": ((-6, 3), (-6, 200))}, False), ({"street": ((-7, -200), (-7, -3))}, False),
])
def test_a_link_road_that_others_use_is_not_made_for_turning_round(tmp_path: Path, more: dict[str, tuple[tuple[float, float], ...]],
                                                                   there: bool) -> None:
    roads = {"in": ((-200, -3), (-7, -3)), "link": ((-7, -3), (-6, 3)), "back": ((-6, 3), (-200, 3)), "on": ((-7, -3), (200, -3)), **more}
    view = NetView(link_roads={"link"}, junctions={"cluster_-6,3_-7,-3": ("priority", 0.0, 0.0)})
    for name, line in roads.items():
        start, end = (f"{x},{y}" for x, y in line)
        view.edges[name], view.car_lanes[name], view.lines[name] = (start, end, [math.dist(*line)], True, True), {0: frozenset({0})}, [*line]
        view.incoming.setdefault(end, []).append(name)
    for name in roads:
        view.passenger_links[name] = {other for other in roads if view.edges[other][0] == view.edges[name][1]}
        view.car_links[name] = {(0, other, 0) for other in view.passenger_links[name]}
    (tmp_path / "area.osm.xml").write_text("<osm/>")
    joined = NetView(junctions=view.junctions)
    lost = lost_ways(view, joined, [["-6,3", "-7,-3"]], [], tmp_path / "area.osm.xml")
    assert (("in", "back") in lost["cluster_-6,3_-7,-3"]) == there
