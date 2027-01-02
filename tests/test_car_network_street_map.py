"""The map of a build read in the coordinates of its network, on small OSM files and the networks netconvert makes of them."""

from __future__ import annotations

from pathlib import Path
import shutil

import pytest
from test_car_network_turns import CROSS, NARROWS, NODES, NO_LEFT, ONE_WAY, RING, _city, _draw, _fork, _links, _wide

from astra_sumo.core.car_network.model import MOTOR, Net, Roads
from astra_sumo.core.car_network.street_map import StreetMap

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")


def _map(net: Net, osm: Path) -> StreetMap:
    return StreetMap(osm, net.root, Roads(net.root))


def _draw_over(net: Net, osm: Path, name: str, *nodes: str) -> None:
    """Draw every lane of a road from node to node of the map."""
    place = _map(net, osm).place
    for lane in next(edge for edge in net.root.findall("edge") if edge.get("id") == name).findall("lane"):
        lane.set("shape", " ".join(f"{x:.2f},{y:.2f}" for x, y in (place[node] for node in nodes)))


def test_the_ways_on_from_a_road_by_class(tmp_path: Path) -> None:
    street_map = _map(*_city(tmp_path, NODES, {**CROSS, **RING}, relations=[{**NO_LEFT, "except": "psv"}]))
    assert street_map.front("10") == ("10", False, 1)
    exits = street_map.exits("10")
    assert exits.keys() == {"20", "30", "40"} and exits["20"] == MOTOR and exits["30"] == {"bus", "taxi"}
    assert street_map.forbidden("10") == {"30": MOTOR - {"bus", "taxi"}}


def test_a_road_drawn_on_round_a_corner_ends_where_its_way_ends(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING})
    _draw(net, "10", [(0.0, 20.0), (0.0, 60.0)])
    street_map = _map(net, osm)
    assert street_map.front("10") == ("10", False, 1) and street_map.exits("10").keys() == {"20", "30", "40"}


def test_a_stub_of_a_road_is_still_that_road(tmp_path: Path) -> None:
    """Of the road to the east a join has left the last decimetres, a little beyond the end of its way."""
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING})
    _draw(net, "20", [(4.0, 0.0), (4.3, 0.0)], whole=True)
    assert "20" in _map(net, osm).exits("10")


def test_the_roads_round_a_junction_from_the_left(tmp_path: Path) -> None:
    """Where two roads begin side by side in one direction only their place tells which is the left one."""
    street_map = _map(*_city(tmp_path, NODES, {**CROSS, **RING}))
    round_the_junction = {other: street_map.clockwise("10", other) for other in ("-10", "30", "20", "40")}
    assert list(round_the_junction) == sorted(round_the_junction, key=round_the_junction.get) and round_the_junction["-10"] < 45.0
    street_map = _map(*_fork(tmp_path, 2, 2))
    assert street_map.bend("10", "20") > street_map.bend("10", "30") and street_map.clockwise("10", "20") < street_map.clockwise("10", "30")


def test_a_road_on_the_left_is_a_turn_to_the_left_wherever_it_leads(tmp_path: Path) -> None:
    """A join has left the beginning of the road on the left of the approach, and from there it runs back to the right below it."""
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING})
    assert 80.0 < _map(net, osm).bend("10", "40") < 100.0
    _draw(net, "40", [(-60.0, 320.0), (0.0, 0.0)], whole=True)
    assert -360.0 < _map(net, osm).bend("10", "40") < -180.0


def test_the_map_tells_how_far_round_a_turn_goes(tmp_path: Path) -> None:
    """A join has drawn the road round the corner, so that it seems to begin backwards; on the map it is a turn of 130 degrees."""
    nodes = {**NODES, 4: (-230.0, 190.0)}
    net, osm = _city(tmp_path, nodes, {**CROSS, **RING})
    _draw(net, "30", [(230.0, 0.0), (0.0, 0.0)], whole=True)
    street_map = _map(net, osm)
    assert abs(street_map.bend("10", "30")) > 150.0 and not street_map.turns_back("10", "30")
    assert street_map.turns_back("10", "-10")


def test_a_short_piece_that_stands_across_makes_no_turning_back(tmp_path: Path) -> None:
    """The last three metres of the road from the west lead to the south-east, as if the road to the north led back."""
    nodes = {**NODES, 9: (-2.0, 2.5), 4: (-100.0, 280.0)}
    net, osm = _city(tmp_path, nodes, {**CROSS, **RING, 10: ([2, 9, 1], {})})
    _draw_over(net, osm, "10", "2", "9", "1")
    street_map = _map(net, osm)
    assert street_map.front("10") == ("10", False, 2) and not street_map.turns_back("10", "30")


def test_a_turn_is_measured_from_the_node_and_not_from_where_a_road_is_cut_back(tmp_path: Path) -> None:
    """The road goes off at 127 degrees and bends on behind its first ten metres, and only there the network has it begin."""
    nodes = {**NODES, 16: (-6.0, 8.0), 4: (-300.0, 60.0)}
    net, osm = _city(tmp_path, nodes, {**CROSS, **RING, 30: ([1, 16, 4], {})})
    _draw_over(net, osm, "30", "16", "4")
    street_map = _map(net, osm)
    assert abs(street_map.bend("10", "30")) > 160.0 and not street_map.turns_back("10", "30")


def test_a_road_that_begins_on_the_piece_where_the_other_ends_is_a_way_on(tmp_path: Path) -> None:
    """The network parts the road a little behind a node of the map, so both roads lie on one piece of a way."""
    net, osm = _city(tmp_path, {**NODES, 9: (-20.0, 0.0)}, {**CROSS, **RING, 10: ([2, 9], {}), 11: ([9, 1], {})})
    _draw(net, "10", [(8.0, 0.0)])
    edge = next(edge for edge in net.root.findall("edge") if edge.get("id") == "10")
    for lane in edge.findall("lane"):
        for param in lane.findall("param"):
            param.set("value", "10 11")
    street_map = _map(net, osm)
    assert street_map.front("10") == ("11", False, 1) and "passenger" in street_map.exits("10")["11"]


def test_to_drive_on_and_come_back_is_no_way_round_a_restriction(tmp_path: Path) -> None:
    """The joined junction holds a small block, and round it a car comes to the forbidden road from the other side."""
    nodes = {**NODES, 11: (22.0, 0.0), 12: (22.0, 22.0), 13: (0.0, 22.0), 14: (-15.0, 15.0)}
    ways = {**CROSS, **RING, 20: ([11, 3], {}), 30: ([1, 14, 4], {}), 81: ([1, 11], {}), 82: ([11, 12], ONE_WAY), 83: ([12, 13], ONE_WAY), 84: ([13, 1], ONE_WAY)}
    net, osm = _city(tmp_path, nodes, ways, join="1 11 12 13", links=_links("10", (0, "20", 0), (0, "30", 0), (0, "40", 0)), relations=[NO_LEFT])
    street_map = _map(net, osm)
    assert street_map.exits("10").keys() == {"20", "40", "-10"} and street_map.forbidden("10") == {"30": MOTOR}


@pytest.mark.parametrize(("tags", "arrows", "all_ways"), [
    ({"turn:lanes:forward": "left|through;right"}, [["left"], ["through", "right"]], True),
    ({"turn:lanes:forward": "left|"}, [["left"], []], False),
    ({"turn:lanes:forward": "left|through|right", "cycleway:right": "lane"}, [["left"], ["through"]], False),  # the last is that of the cycle lane
    ({"turn:lanes:forward": "left|through|right"}, [], False),
    ({"turn:lanes:forward": "left|merge_to_left"}, [["left"], []], False),
])
def test_the_arrows_of_the_car_lanes(tmp_path: Path, tags: dict[str, str], arrows: list[list[str]], all_ways: bool) -> None:
    street_map = _map(*_city(tmp_path, NODES, _wide(), lights=[1], paint={10: tags}))
    paint = street_map.paint("10", 2)
    assert (paint.arrows, paint.complete) == (arrows, all_ways) and street_map.arrows("10", 2) == arrows


def test_a_third_arrow_of_a_road_with_three_lanes_is_no_cycle_lane(tmp_path: Path) -> None:
    """Behind the end of a road of two lanes the map has three, and a cycle lane beside them."""
    ways = {**_wide(), 10: ([2, 9], {"lanes": "4"}), 11: ([9, 1], {"lanes": "4"})}
    painted = {11: {"lanes": "5", "lanes:forward": "3", "turn:lanes:forward": "through|through|right", "cycleway:right": "lane"}}
    net, osm = _city(tmp_path, {**NODES, 9: (-12.0, 0.0)}, ways, lights=[1], join="1 9", paint=painted)
    assert _map(net, osm).arrows("10", 2) == []


def test_roads_that_are_closed_to_cars(tmp_path: Path) -> None:
    ways = {**NARROWS, 30: ([1, 4], {"access": "no", "bus": "yes"}), 40: ([5, 1], ONE_WAY)}
    (bend,) = _map(*_city(tmp_path, NODES, ways)).closed_roads("10")
    assert bend == pytest.approx(-90.0, abs=3.0)
