"""The lanes of an approach lead where the map says, on small OSM files and the networks netconvert makes of them."""

from __future__ import annotations

import math
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr

import pytest

from astra_sumo.core.car_network import turns
from astra_sumo.core.car_network.model import Net, Roads
from astra_sumo.core.car_network.street_map import StreetMap
from astra_sumo.core.car_network.turns import _Approaches, _without_crossing, apply_the_maps_turns, lanes_across
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

LAT, LON = 50.0, 9.0
LIGHT = {"highway": "traffic_signals"}
ONE_WAY = {"oneway": "yes"}
Way = tuple[list[int], dict[str, str]]


def _osm(nodes: dict[int, tuple[float, float]], lights: list[int], ways: dict[int, Way], relations: list[dict[str, str]]) -> str:
    """``relations``: tags, and ``from``, ``via`` and ``to`` as in "way 10" or "node 1"."""
    def tags(row: dict[str, str]) -> str:
        return "".join(f"<tag k={quoteattr(key)} v={quoteattr(value)}/>" for key, value in row.items())

    text = "".join(f'<node id="{name}" lat="{LAT + y / 111229:.8f}" lon="{LON + x / (111320 * math.cos(math.radians(LAT))):.8f}">'
                   f'{tags(LIGHT) if name in lights else ""}</node>' for name, (x, y) in nodes.items())
    text += "".join(f'<way id="{name}">' + "".join(f'<nd ref="{node}"/>' for node in row)
                    + tags({"highway": "primary", "lanes": "1" if more.get("oneway") else "2", **more}) + "</way>" for name, (row, more) in ways.items())
    for number, relation in enumerate(relations):
        members = "".join('<member type="{}" ref="{}" role="{}"/>'.format(*relation[role].split(), role) for role in ("from", "via", "to"))
        text += f'<relation id="{900 + number}">{members}' + tags({"type": "restriction", **{
            key: value for key, value in relation.items() if key not in {"from", "via", "to"}}}) + "</relation>"
    return f'<osm version="0.6">{text}</osm>'


def _city(tmp_path: Path, nodes: dict[int, tuple[float, float]], ways: dict[int, Way], *, lights: list[int] = (), links: str = "",
          join: str = "", relations: list[dict[str, str]] = (), paint: dict[int, dict[str, str]] | None = None, options: tuple[str, ...] = (),
          ) -> tuple[Net, Path]:
    """The network of a small city, and its map. ``relations`` and ``paint`` (tags of ways) are on the map only: the network does not
    know of them yet. ``links``: the links of an approach, where they are not to be netconvert's."""
    osm = tmp_path / "before.osm"
    osm.write_text(_osm(nodes, list(lights), ways, []))
    (tmp_path / "in.con.xml").write_text(f"<connections>{links}</connections>")
    (tmp_path / "in.nod.xml").write_text("<nodes>" + (f'<join nodes="{join}"/>' if join else "") + "</nodes>")
    net = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "--osm-files", str(osm), "-x", str(tmp_path / "in.con.xml"), "-n", str(tmp_path / "in.nod.xml"), "--proj.utm", "true",
                        "--output.original-names", "true", "--junctions.corner-detail", "0", "--no-turnarounds.except-turnlane", "true", *options,
                        "-o", str(net)])
    assert done.returncode == 0, done.stderr
    osm = tmp_path / "map.osm"
    osm.write_text(_osm(nodes, list(lights), {name: (row, {**more, **(paint or {}).get(name, {})}) for name, (row, more) in ways.items()}, list(relations)))
    return Net(net, tmp_path / "out.net.xml", 60.0), osm


def _links(start: str, *pairs: tuple[int, str, int]) -> str:
    return "".join(f'<connection from="{start}" to="{end}" fromLane="{a}" toLane="{b}"/>' for a, end, b in pairs)


def _leads_to(net: Net, name: str, kind: str = "passenger") -> dict[int, set[str]]:
    roads = Roads(net.root)
    leads: dict[int, set[str]] = {lane: set() for lane in range(len(roads.lanes[name]))}
    for (start, lane, end, _to), kinds in roads.links.items():
        if start == name and kind in kinds:
            leads[lane].add(end)
    return leads


def _draw(net: Net, name: str, points: list[tuple[float, float]], *, whole: bool = False) -> None:
    """Draw every lane of a road on over ``points``, metres from its end, or only over them."""
    edge = next(edge for edge in net.root.findall("edge") if edge.get("id") == name)
    for lane in edge.findall("lane"):
        shape = lane.get("shape", "").split()
        x, y = map(float, shape[-1].split(",")[:2])
        lane.set("shape", " ".join([*([] if whole else shape), *(f"{x + dx:.2f},{y + dy:.2f}" for dx, dy in points)]))


# A crossing with the centre 1 and a road to each side; the ring around it leads from every road to every other.
NODES = {1: (0.0, 0.0), 2: (-300.0, 0.0), 3: (300.0, 0.0), 4: (0.0, 300.0), 5: (0.0, -300.0)}
CROSS = {10: ([2, 1], {}), 20: ([1, 3], {}), 30: ([1, 4], {}), 40: ([1, 5], {})}
RING = {51: ([2, 4], {}), 52: ([4, 3], {}), 53: ([3, 5], {}), 54: ([5, 2], {})}
NO_LEFT = {"from": "way 10", "via": "node 1", "to": "way 30", "restriction": "no_left_turn"}


def _wide(**tags: str) -> dict[int, Way]:
    """The crossing with two lanes from the west and two to the east."""
    return {**CROSS, **RING, 10: ([2, 1], {"lanes": "4", "lanes:forward": "2", "lanes:backward": "2", **tags}), 20: ([1, 3], {"lanes": "4"})}


def _fork(tmp_path: Path, left: int, right: int, *, links: str = "", arrows: str = "") -> tuple[Net, Path]:
    """A road with four lanes that parts into two roads side by side, 20 on the left and 30 on the right, with so many lanes. They begin in one
    direction; by a hair the left one bends more to the right."""
    nodes = {1: (0.0, 0.0), 2: (-300.0, 0.0), 6: (20.0, 6.0), 3: (300.0, 6.0), 7: (20.0, -6.0), 4: (300.0, -6.0)}
    ways = {10: ([2, 1], {**ONE_WAY, "lanes": "4"}), 20: ([1, 6, 3], {**ONE_WAY, "lanes": str(left)}), 30: ([1, 7, 4], {**ONE_WAY, "lanes": str(right)})}
    net, osm = _city(tmp_path, nodes, ways, links=links, paint={10: {"turn:lanes": arrows}} if arrows else None)
    _draw(net, "20", [(-296.0, 2.0), (0.0, 0.0)], whole=True)
    _draw(net, "30", [(-296.0, -2.0), (0.0, 0.0)], whole=True)
    return net, osm


def test_without_an_osm_file_nothing_is_done(tmp_path: Path) -> None:
    net, _osm_file = _city(tmp_path, NODES, {**CROSS, **RING}, lights=[1])
    before = ET.tostring(net.root)
    report = apply_the_maps_turns(net, None)
    assert (report["status"], report["reason"], report["turns"]) == ("no_effect", "no_osm_file", [])
    assert ET.tostring(net.root) == before


def test_a_network_that_follows_the_map_is_left_alone(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING})
    report = apply_the_maps_turns(net, osm)
    assert report["status"] == "no_effect" and not report["turns"] and not report["refused"]
    assert not report["ways_of_the_map_without_a_lane"] and not report["approaches_not_found_on_the_map"]


# Turns that the map does not have

def test_a_forbidden_turn_is_closed_and_written_down(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING}, relations=[NO_LEFT])
    assert _leads_to(net, "10")[0] == {"20", "30", "40"}
    report = apply_the_maps_turns(net, osm)
    assert report["status"] == "measured"
    assert _leads_to(net, "10")[0] == {"20", "40"}
    (row,) = report["turns"]
    assert (row["place"], row["approach"], row["rule"]) == ("1", "10", "turn_not_on_the_map") and not report["refused"]
    assert set(row["before"]["0"]) - set(row["after"]["0"]) == {"30"}
    assert report["ways_closed"] == [["10", "30", "a restriction forbids it", {"relation": "900"}]] and not report["ways_left_open"]


def test_a_turn_forbidden_except_for_buses_stays_for_buses(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING}, relations=[{**NO_LEFT, "except": "psv"}])
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[0] == {"20", "40"} and _leads_to(net, "10", "truck")[0] == {"20", "40"}
    assert _leads_to(net, "10", "bus")[0] == _leads_to(net, "10", "taxi")[0] == {"20", "30", "40"}


def test_only_one_way_on_closes_the_others(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING}, relations=[{**NO_LEFT, "to": "way 20", "restriction": "only_straight_on"}])
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[0] == {"20"}


def test_a_restriction_by_the_hour_closes_nothing_and_is_named(tmp_path: Path) -> None:
    relation = {key: value for key, value in NO_LEFT.items() if key != "restriction"} | {"restriction:conditional": "no_left_turn @ (Mo-Fr 07:00-09:00)"}
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING}, relations=[relation])
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[0] == {"20", "30", "40"} and list(report["restrictions_by_the_hour"]) == ["900"]


def _carriageways(apart: float = 12.0) -> dict[int, tuple[float, float]]:
    return {1: (0.0, 0.0), 6: (0.0, apart), 2: (-300.0, 0.0), 7: (-300.0, apart), 3: (300.0, 0.0), 8: (300.0, apart), 4: (0.0, 300.0), 5: (0.0, -300.0)}


def _divided(**middle: str) -> dict[int, Way]:
    """A road of two carriageways, 10 and 20 to the east, 60 and 70 to the west; 80 joins them in the middle of the crossing."""
    return {10: ([2, 1], ONE_WAY), 20: ([1, 3], ONE_WAY), 60: ([8, 6], ONE_WAY), 70: ([6, 7], ONE_WAY), 80: ([1, 6], middle), 30: ([6, 4], {}), 40: ([5, 1], {}),
            51: ([2, 7, 4, 8, 3, 5, 2], {})}


def test_a_restriction_over_the_middle_of_a_joined_junction_holds(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, _carriageways(), _divided(), join="1 6", links=_links("10", (0, "20", 0), (0, "30", 0), (0, "70", 0), (0, "-40", 0)), relations=[
        {"from": "way 10", "via": "way 80", "to": "way 70", "restriction": "no_u_turn"}])
    assert "70" in _leads_to(net, "10")[0]
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[0] == {"20", "30", "-40"}, report["turns"]


@pytest.mark.parametrize("banned", [False, True])
def test_a_restriction_for_buses_alone_does_not_hide_a_road_that_is_closed_to_cars(tmp_path: Path, banned: bool) -> None:
    """In the middle of the joined junction only buses may drive, and the turn into it may be forbidden as well: that holds for them."""
    links = _links("10", (0, "20", 0), (0, "30", 0), (0, "-40", 0))
    net, osm = _city(tmp_path, _carriageways(), _divided(), join="1 6", links=links, paint={80: {"vehicle": "no", "psv": "yes", "name": "Bridge"}},
                     relations=[{"from": "way 10", "via": "node 1", "to": "way 80", "restriction": "no_left_turn"}] if banned else [])
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[0] == {"20", "-40"} and ("30" in _leads_to(net, "10", "bus")[0]) is not banned
    assert [(row[:3], row[3]["way"]) for row in report["ways_closed"] if row[0] == "10"] == [(["10", "30", "the way there is closed to cars"], "80")]


def test_a_restriction_to_one_way_only_is_no_word_for_those_who_may_not_drive_there(tmp_path: Path) -> None:
    """Straight on from 10 lies a piece for buses alone. "Only straight on" leaves the cars their other ways, and it did stop the whole step."""
    nodes = {**_carriageways(), 11: (22.0, 0.0), 12: (22.0, 12.0)}
    ways = {**_divided(), 20: ([11, 3], ONE_WAY), 21: ([1, 11], ONE_WAY), 22: ([11, 12], {}), 60: ([8, 12], ONE_WAY), 61: ([12, 6], ONE_WAY)}
    net, osm = _city(tmp_path, nodes, ways, join="1 6 11 12", links=_links("10", (0, "20", 0), (0, "30", 0), (0, "-40", 0)), paint={21: {"vehicle": "no", "psv": "yes"}},
                     relations=[{"from": "way 10", "via": "node 1", "to": "way 21", "restriction": "only_straight_on"}])
    report = apply_the_maps_turns(net, osm)
    assert report["status"] == "measured" and _leads_to(net, "10")[0] == {"30", "-40"}


@pytest.mark.parametrize("street", ["North Street", "Bridge"])
def test_a_restriction_on_the_only_way_to_a_road_closes_the_way(tmp_path: Path, street: str) -> None:
    """It forbids the left turn into the middle of the joined junction, and from there the way goes on into the road to the north."""
    links = _links("10", (0, "20", 0), (0, "30", 0), (0, "-40", 0)) + _links("60", (0, "70", 0), (0, "30", 0))
    net, osm = _city(tmp_path, _carriageways(), _divided(), join="1 6", links=links, paint={80: {"name": street}, 30: {"name": "North Street"}},
                     relations=[{"from": "way 10", "via": "node 1", "to": "way 80", "restriction": "no_left_turn"}])
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[0] == {"20", "-40"} and "30" in _leads_to(net, "60")[0]
    assert report["ways_closed"] == [["10", "30", "a restriction forbids it", {"relation": "900", "over": ["80"]}]] and not report["ways_left_open"]


def test_a_restriction_holds_on_a_way_with_a_very_sharp_bend_too(tmp_path: Path) -> None:
    """On the map the road to the north-west is reached over a piece to the east, from where it leads back. That one may not be taken."""
    nodes = {**NODES, 11: (12.0, 2.0), 4: (-280.0, 60.0)}
    ways = {**CROSS, **RING, 30: ([11, 4], {}), 80: ([1, 11], {}), 52: ([4, 5], {})}
    net, osm = _city(tmp_path, nodes, ways, join="1 11", links=_links("-40", (0, "20", 0), (0, "-10", 0), (0, "30", 0)),
                     relations=[{"from": "way 40", "via": "node 1", "to": "way 80", "restriction": "no_right_turn"}])
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "-40")[0] == {"20", "-10"}
    assert report["ways_closed"] == [["-40", "30", "a restriction forbids it", {"relation": "900", "over": ["80"]}]]


def test_a_restriction_on_the_shortest_way_closes_nothing_where_a_longer_one_is_lawful(tmp_path: Path) -> None:
    """Who may not turn left into the middle drives round the small block beside it."""
    nodes = {**_carriageways(), 11: (22.0, 0.0), 12: (22.0, 12.0)}
    ways = {**_divided(), 20: ([11, 3], ONE_WAY), 21: ([1, 11], ONE_WAY), 22: ([11, 12], ONE_WAY), 60: ([8, 12], ONE_WAY), 61: ([12, 6], ONE_WAY)}
    links = _links("10", (0, "20", 0), (0, "30", 0), (0, "-40", 0)) + _links("60", (0, "70", 0), (0, "30", 0))
    net, osm = _city(tmp_path, nodes, ways, join="1 6 11 12", links=links,
                     relations=[{"from": "way 10", "via": "node 1", "to": "way 80", "restriction": "no_left_turn"}])
    report = apply_the_maps_turns(net, osm)
    assert "30" in _leads_to(net, "10")[0] and not report["ways_closed"]


@pytest.mark.parametrize(("middle", "buses"), [({"oneway": "-1"}, False), ({"vehicle": "no", "psv": "yes"}, True)])
def test_a_way_whose_own_tags_shut_it_to_cars_is_closed(tmp_path: Path, middle: dict[str, str], buses: bool) -> None:
    """Against a one-way road, or through a gate for buses, which a joined junction has swallowed. Buses keep their way."""
    links = _links("10", (0, "20", 0), (0, "30", 0), (0, "-40", 0))
    net, osm = _city(tmp_path, _carriageways(), _divided(), join="1 6", links=links, paint={80: middle})
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[0] == {"20", "-40"} and ("30" in _leads_to(net, "10", "bus")[0]) is buses
    assert [row for row in report["ways_closed"] if row[0] == "10"] == [["10", "30", "the way there is closed to cars", {"way": "80", "tags": middle}]]


def test_the_gate_for_buses_is_named_and_not_a_shorter_road_against_the_traffic(tmp_path: Path) -> None:
    ways = {**_divided(), 80: ([1, 16, 6], {}), 81: ([6, 1], ONE_WAY)}
    gate = {"vehicle:forward": "no", "psv:forward": "yes"}
    net, osm = _city(tmp_path, {**_carriageways(), 16: (8.0, 6.0)}, ways, join="1 6", links=_links("10", (0, "20", 0), (0, "30", 0), (0, "-40", 0)), paint={80: gate})
    report = apply_the_maps_turns(net, osm)
    assert ["10", "30", "the way there is closed to cars", {"way": "80", "tags": gate}] in report["ways_closed"]
    assert "30" in _leads_to(net, "10", "bus")[0]


def test_a_way_that_the_map_does_not_have_stays_open_and_is_named(tmp_path: Path) -> None:
    """Nothing connects the two halves of the joined junction on the map, but nothing forbids the way either."""
    links = _links("10", (0, "20", 0), (0, "30", 0), (0, "-40", 0)) + _links("60", (0, "70", 0), (0, "30", 0))
    net, osm = _city(tmp_path, _carriageways(), _divided(), join="1 6", links=links)
    text = osm.read_text()
    osm.write_text(text[:text.index('<way id="80">')] + text[text.index("</way>", text.index('<way id="80">')) + len("</way>"):])
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[0] == {"20", "30", "-40"} and not report["ways_closed"]
    ((_start, end, why, evidence),) = [row for row in report["ways_left_open"] if row[0] == "10"]
    assert (end, why, evidence["way"]) == ("30", "the map has no way there", "10") and evidence["metres"] >= 0.0


# Painted lanes

def test_painted_lanes_lead_where_they_are_painted(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=_links("10", (0, "40", 0), (0, "20", 0), (1, "20", 1), (1, "30", 0)),
                     paint={10: {"turn:lanes:forward": "left|through;right"}})
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"30"}}
    assert [row["rule"] for row in report["turns"] if row["approach"] == "10"] == ["painted_lanes"]


def test_a_new_link_has_the_light_of_its_road(tmp_path: Path) -> None:
    """The link to the south never had a light and keeps none; the new ones take that of the others."""
    links = _links("10", (0, "20", 0), (1, "20", 1)) + '<connection from="10" to="40" fromLane="0" toLane="0" uncontrolled="true"/>'
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=links, paint={10: {"turn:lanes:forward": "left|through;right"}})
    apply_the_maps_turns(net, osm)
    roads = Roads(net.root)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"30"}}
    assert {link[2]: link in roads.lit for link in roads.links if link[0] == "10"} == {"20": True, "30": True, "40": False}


@pytest.mark.parametrize("arrows", ["left|", "left|none"])
def test_a_lane_without_an_arrow_goes_straight_on_and_a_road_without_one_stays(tmp_path: Path, arrows: str) -> None:
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=_links("10", (0, "40", 0), (1, "20", 1), (1, "30", 0)),
                     paint={10: {"turn:lanes:forward": arrows}})
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"30"}} and not report["ways_closed"]


def test_arrows_on_every_lane_state_all_ways(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=_links("10", (0, "40", 0), (0, "20", 0), (1, "20", 1), (1, "30", 0)),
                     paint={10: {"turn:lanes:forward": "left|through"}})
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20"}, 1: {"30"}}
    assert report["ways_closed"] == [["10", "40", "no arrow names it", {"way": "10", "turn_lanes": "left|through"}]]


def _bus_lane(net: Net, name: str, lane: int) -> None:
    row = next(edge for edge in net.root.findall("edge") if edge.get("id") == name).findall("lane")[lane]
    row.attrib.pop("disallow", None)
    row.set("allow", "bus taxi")


def test_arrows_on_a_lane_that_is_closed_to_cars_close_nothing_for_them(tmp_path: Path) -> None:
    """Straight on and right are painted on the bus lane alone, and yet cars must get there: the bus lane ends before the stop line."""
    tags = {"turn:lanes:forward": "left|through;right", "vehicle:lanes:forward": "yes|no", "psv:lanes:forward": "yes|designated"}
    links = _links("10", (0, "40", 0), (0, "20", 0), (1, "20", 1), (1, "30", 0), (1, "40", 0))
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=links, paint={10: tags})
    _bus_lane(net, "10", 0)
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[1] == {"20", "30", "40"} and not report["ways_closed"]


def test_arrows_close_nothing_where_their_number_is_not_that_of_the_lanes(tmp_path: Path) -> None:
    """Two arrows for the lanes of cars, and the road has a bus lane as well."""
    ways = {**_wide(), 10: ([2, 1], {"lanes": "5", "lanes:forward": "3", "lanes:backward": "2"})}
    links = _links("10", (0, "20", 0), (1, "40", 0), (1, "20", 1), (2, "30", 0))
    net, osm = _city(tmp_path, NODES, ways, lights=[1], links=links, paint={10: {"turn:lanes:forward": "left|through"}})
    _bus_lane(net, "10", 0)
    report = apply_the_maps_turns(net, osm)
    assert "40" in _leads_to(net, "10")[1] and not report["ways_closed"]


@pytest.mark.parametrize(("lanes", "closed"), [("4", True), ("6", False)])
def test_arrows_before_a_change_of_lanes_close_nothing(tmp_path: Path, lanes: str, closed: bool) -> None:
    """The joined junction has swallowed the last twelve metres, where nothing is painted; there the road has as many lanes, or one more."""
    ways = {**_wide(), 10: ([2, 9], {"lanes": "4"}), 11: ([9, 1], {"lanes": "4"})}
    net, osm = _city(tmp_path, {**NODES, 9: (-12.0, 0.0)}, ways, lights=[1], join="1 9", paint={10: {"turn:lanes:forward": "left|through"}, 11: {"lanes": lanes}},
                     links=_links("10", (0, "40", 0), (0, "20", 0), (1, "20", 1), (1, "30", 0)))
    report = apply_the_maps_turns(net, osm)
    assert ("40" not in _leads_to(net, "10")[0]) is closed and len(report["ways_closed"]) == closed


TWICE = {40: ([5, 1], {"lanes": "4"}), 80: ([1, 6], {"lanes": "4"}), 30: ([6, 4], {"lanes": "4"})}


@pytest.mark.parametrize(("second", "closed"), [("left|through", False), ("|through", False), ("through|through", True)])
def test_the_last_painted_line_before_a_turn_tells_whether_it_is_closed(tmp_path: Path, second: str, closed: bool) -> None:
    """From the south over two carriageways: before the first one nobody is told to turn left, for there it goes to the right only. Between
    the two a line of its own says who may."""
    links = _links("40", (0, "20", 0), (0, "30", 0), (1, "30", 1), (1, "70", 0))
    net, osm = _city(tmp_path, _carriageways(), {**_divided(), **TWICE}, lights=[1, 6], join="1 6", links=links,
                     paint={40: {"turn:lanes:forward": "through|through;right"}, 80: {"turn:lanes:forward": second}})
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "40") == {0: {"20", "30"}, 1: {"30"} if closed else {"30", "70"}}
    assert report["ways_closed"] == ([["40", "70", "no arrow names it", {"way": "80", "turn_lanes": second}]] if closed else [])


def test_an_arrow_speaks_for_the_first_turn_at_a_crossing_with_an_offset(tmp_path: Path) -> None:
    """The road ahead goes on twelve metres further left: one turns left onto the cross street and right again, and nobody paints that."""
    nodes = {1: (0.0, 0.0), 6: (0.0, 12.0), 2: (-300.0, 0.0), 3: (300.0, 12.0), 4: (0.0, 300.0), 5: (0.0, -300.0)}
    ways = {10: ([2, 1], {"lanes": "4"}), 80: ([1, 6], {}), 20: ([6, 3], {}), 30: ([6, 4], {}), 40: ([1, 5], {}), 51: ([2, 4, 3, 5, 2], {})}
    links = _links("10", (0, "40", 0), (1, "30", 0), (1, "20", 0))
    net, osm = _city(tmp_path, nodes, ways, lights=[1, 6], join="1 6", links=links, paint={10: {"turn:lanes:forward": "left|right"}})
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"40"}, 1: {"20", "30"}} and not report["ways_closed"]


def test_a_painted_line_behind_the_turn_opens_nothing(tmp_path: Path) -> None:
    """From the west nobody is told to turn left. The arrows between the carriageways are for those who come from the south."""
    ways = {**_divided(), **TWICE, 10: ([2, 1], {**ONE_WAY, "lanes": "2"}), 20: ([1, 3], {**ONE_WAY, "lanes": "2"})}
    net, osm = _city(tmp_path, _carriageways(), ways, lights=[1, 6], join="1 6", links=_links("10", (0, "-40", 0), (0, "20", 0), (1, "20", 1), (1, "30", 1)),
                     paint={10: {"turn:lanes": "through|through;right"}, 80: {"turn:lanes:forward": "left|through"}})
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "-40"}, 1: {"20"}}
    assert report["ways_closed"] == [["10", "30", "no arrow names it", {"way": "10", "turn_lanes": "through|through;right"}]]


def test_an_arrow_keeps_every_road_open_that_it_may_mean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Round this junction the road straight on lies further left than the one to the left, so the arrows cannot be given out in order."""
    place = {"20": 120.0, "30": 150.0, "40": 270.0}
    clockwise = StreetMap.clockwise
    monkeypatch.setattr(StreetMap, "clockwise", lambda self, name, other: place[other] if name == "10" and other in place else clockwise(self, name, other))
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=_links("10", (0, "40", 0), (0, "20", 0), (1, "20", 1), (1, "30", 0)),
                     paint={10: {"turn:lanes:forward": "left|through;right"}})
    report = apply_the_maps_turns(net, osm)
    assert set().union(*_leads_to(net, "10").values()) == {"20", "30", "40"} and not report["ways_closed"]


def test_an_arrow_at_the_kerb_is_right_against_a_restriction_that_allows_only_another_way(tmp_path: Path) -> None:
    """No other road answers to the arrow: the map contradicts itself. Across the oncoming traffic the restriction is right."""
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=_links("10", (0, "40", 0), (0, "20", 0), (1, "20", 1)),
                     paint={10: {"turn:lanes:forward": "left|through;right"}}, relations=[{**NO_LEFT, "to": "way 20", "restriction": "only_straight_on"}])
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"20"}}
    assert report["ways_left_open"] == [["10", "40", "an arrow names it, against a restriction that allows only another way", {
        "relation": "900", "way": "10", "turn_lanes": "left|through;right"}]]


BEND = {1: (0.0, 0.0), 2: (-300.0, 0.0), 3: (236.0, 185.0), 5: (0.0, -300.0)}


@pytest.mark.parametrize(("arrows", "nodes", "relations", "right"), [
    ("slight_left|through|through;right", BEND, [{"from": "way 10", "via": "node 1", "to": "way 20", "restriction": "only_straight_on"}], {"20", "40"}),
    ("slight_left|through|through;right", BEND, [], {"20", "40"}), ("through|slight_right|slight_right;right", {**BEND, 3: (300.0, 0.0)}, [], {"20", "40"}),
    ("slight_left|through|right", BEND, [], {"40"})])
def test_a_lane_painted_for_two_ways_keeps_both_where_two_arrows_mean_one_road(tmp_path: Path, arrows: str, nodes: dict[int, tuple[float, float]],
                                                                               relations: list[dict[str, str]], right: set[str]) -> None:
    """The road ahead answers to the arrow of the left lane, or to that of the lane beside. The same arrow at the kerb, beside that for the
    turn, means no less. A lane painted for the turn alone has the turn alone."""
    ways = {10: ([2, 1], {**ONE_WAY, "lanes": "3"}), 20: ([1, 3], {**ONE_WAY, "lanes": "3"}), 40: ([1, 5], ONE_WAY), 50: ([5, 3], ONE_WAY)}
    links = _links("10", (0, "20", 0), (1, "20", 1), (2, "20", 2), *([] if relations else [(0, "40", 0)]))
    net, osm = _city(tmp_path, nodes, ways, lights=[1], links=links, relations=relations, paint={10: {"turn:lanes": arrows}})
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: right, 1: {"20"}, 2: {"20"}}


def test_straight_on_is_not_the_road_that_another_lane_is_painted_to_turn_into(tmp_path: Path) -> None:
    """The road straight on is not in the network. That to the right goes off with 58 degrees, and the right lane is painted for it."""
    ways = {10: ([2, 1], {**ONE_WAY, "lanes": "3"}), 30: ([1, 4], ONE_WAY), 40: ([1, 5], ONE_WAY), 50: ([4, 2, 5], {})}
    net, osm = _city(tmp_path, {**BEND, 4: (0.0, 300.0), 5: (254.0, -159.0)}, ways, lights=[1], paint={10: {"turn:lanes": "left|left;through|right"}},
                     links=_links("10", (0, "40", 0), (1, "40", 0), (1, "30", 0), (2, "30", 0)))
    assert _leads_to(net, "10")[1] == {"30", "40"}
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"40"}, 1: {"30"}, 2: {"30"}}


def test_an_arrow_opens_no_way_over_the_yard_beside_the_junction(tmp_path: Path) -> None:
    """To turn left is forbidden, and the network knows it. That one could drive over the yard at the corner makes no turn of it."""
    nodes = {**NODES, 14: (-8.0, 0.0), 15: (0.0, 8.0), 16: (-8.0, 8.0)}
    ways = {**CROSS, **RING, 10: ([2, 14, 1], {}), 30: ([1, 15, 4], {})}
    net, osm = _city(tmp_path, nodes, ways, lights=[1], links=_links("10", (0, "20", 0), (0, "40", 0)), relations=[NO_LEFT],
                     paint={10: {"turn:lanes:forward": "left;through;right"}})
    yard = '<way id="90"><nd ref="14"/><nd ref="16"/><nd ref="15"/><tag k="highway" v="service"/><tag k="access" v="destination"/></way>'
    osm.write_text(osm.read_text().replace("<relation", yard + "<relation", 1))
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[0] == {"20", "40"}


def test_the_arrows_are_those_at_the_stop_line(tmp_path: Path) -> None:
    """The joined junction has swallowed the last twelve metres of the road, and only there the lanes are painted."""
    ways = {**_wide(), 10: ([2, 9], {"lanes": "4"}), 11: ([9, 1], {"lanes": "4"})}
    net, osm = _city(tmp_path, {**NODES, 9: (-12.0, 0.0)}, ways, lights=[1], join="1 9", paint={11: {"turn:lanes:forward": "left|through;right"}},
                     links=_links("10", (0, "40", 0), (0, "20", 0), (1, "20", 1), (1, "30", 0)))
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"30"}}


def test_arrows_on_a_road_that_runs_on_speak_of_a_later_junction(tmp_path: Path) -> None:
    """A side street before the painted junction: the right arrow does not mean it."""
    nodes, ways = {**NODES, 6: (-100.0, 0.0), 7: (-100.0, -200.0)}, {**_wide(), 10: ([2, 6, 1], {"lanes": "4"}), 60: ([6, 7], {}), 61: ([7, 5], {})}
    net, osm = _city(tmp_path, nodes, ways, lights=[1], paint={10: {"turn:lanes:forward": "left;through|right"}})
    before = _leads_to(net, "10#0")
    assert before[0] >= {"10#1", "60"}
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10#0") == before and _leads_to(net, "10#1") == {0: {"40"}, 1: {"20", "30"}}
    assert {row["approach"] for row in report["turns"]} == {"10#1"}


def test_a_painted_lane_never_gets_a_forbidden_turn(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=_links("10", (0, "40", 0), (0, "20", 0), (1, "20", 1)), relations=[NO_LEFT],
                     paint={10: {"turn:lanes:forward": "left|through;right"}})
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"20"}}


def test_on_the_left_side_of_the_road_it_is_the_other_way_round(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=_links("10", (0, "30", 0), (0, "20", 0), (1, "20", 1), (1, "40", 0)),
                     paint={10: {"turn:lanes:forward": "left;through|right"}}, options=("--lefthand", "true"))
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "30"}, 1: {"40"}}  # lane 0 is at the kerb, on the left


def test_at_a_fork_the_place_of_the_roads_tells_which_is_the_left_one(tmp_path: Path) -> None:
    """Every lane had the wrong one of them."""
    net, osm = _fork(tmp_path, 3, 1, links=_links("10", (0, "20", 0), (1, "30", 0), (2, "30", 0), (3, "30", 0)), arrows="|||slight_right")
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"30"}, 1: {"20"}, 2: {"20"}, 3: {"20"}}


@pytest.mark.parametrize(("left", "right"), [(1, 3), (3, 1)])
def test_a_road_gets_no_more_lanes_than_it_has_where_the_arrows_leave_a_choice(tmp_path: Path, left: int, right: int) -> None:
    arrows = "left|through|through|through;slight_right" if left < right else "through|through|through|slight_right"
    net, osm = _fork(tmp_path, left, right, links=_links("10", (0, "30", 0), (1, "20", 0), (2, "20", 0), (3, "20", left - 1)), arrows=arrows)
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"30"}, 1: {"30"} if left < right else {"20"}, 2: {"30"} if left < right else {"20"}, 3: {"20"}}


def test_of_two_answers_the_one_with_all_ways_of_the_other_counts(tmp_path: Path) -> None:
    """Two roads to the left, and ``slight_left`` may mean the nearer one alone or both: both stay, and the right lane turns right."""
    nodes = {**NODES, 4: (130.0, 260.0), 6: (-145.0, 260.0)}
    ways = {**_wide(), 20: ([1, 6], {}), 30: ([1, 4], {}), 52: ([4, 5], {}), 53: ([6, 2], {})}
    everywhere = _links("10", *((lane, road, 0) for lane in (0, 1) for road in ("20", "30", "40")))
    net, osm = _city(tmp_path, nodes, ways, lights=[1], links=everywhere, paint={10: {"turn:lanes:forward": "slight_left|right"}})
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"40"}, 1: {"20", "30"}}


def test_a_left_arrow_does_not_mean_a_road_that_leads_back_on_the_right(tmp_path: Path) -> None:
    nodes = {**NODES, 5: (-280.0, -110.0)}
    net, osm = _city(tmp_path, nodes, {10: _wide()[10], 20: _wide()[20], 40: ([1, 5], {}), 51: ([2, 5], {}), 52: ([5, 3], {})},
                     links=_links("10", (0, "20", 0), (0, "40", 0), (1, "20", 1)), paint={10: {"turn:lanes:forward": "left|through;right"}})
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"20"}}


# Lanes that cross

def test_two_lanes_of_one_approach_do_not_cross(tmp_path: Path) -> None:
    """Nothing is painted, and straight on there is one lane for two: the turns stay with the outer lanes."""
    ways = {**_wide(), 20: ([1, 3], {})}
    net, osm = _city(tmp_path, NODES, ways, lights=[1], links=_links("10", *((lane, road, 0) for lane in (0, 1) for road in ("20", "30", "40"))))
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"20", "30"}}
    assert report["changed_by"] == {"lanes_do_not_cross": 1} and not report["ways_closed"]


def test_only_the_lane_beside_the_other_direction_turns_back(tmp_path: Path) -> None:
    ways = {**_wide(), 20: ([1, 3], {})}
    net, osm = _city(tmp_path, NODES, ways, links=_links("10", (0, "40", 0), (0, "20", 0), (0, "-10", 0), (1, "20", 0), (1, "-10", 1)))
    assert "-10" in _leads_to(net, "10")[0]
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"20", "-10"}}


@pytest.mark.parametrize(("leads", "price", "then"), [
    ([{0, 1}, {1, 2}], [1, 1, 1], [{0, 1}, {1, 2}]),  # nothing crosses
    ([{0, 1, 2}, {0, 1, 2}], [1, 2, 1], [{0, 1}, {1, 2}]),  # the turns go to the outer lanes, the dearer road keeps both
    ([{0, 1}, {0}, {2}], [1.4, 1.6, 1.6], [{0, 1}, {1}, {2}]),  # the lane in the middle had a road of the left one only
    ([{1, 2}, {0, 3}], [1, 1, 1, 1], [{0, 1, 2}, {3}]),  # the road on the far left goes to the left lane
    ([{1}, {0}, {0, 1}], [2, 1.2], [{0}, {0}, {0, 1}]),
])
def test_lanes_are_sorted_with_the_least_change(leads: list[set[int]], price: list[float], then: list[set[int]]) -> None:
    assert _without_crossing(leads, price) == then


# Lanes that nobody painted, and turning back

def test_without_arrows_all_lanes_go_straight_on_and_the_outer_ones_turn(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=_links("10", (0, "40", 0), (0, "20", 0), (1, "30", 0)))
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"20", "30"}}
    assert report["changed_by"] == {"no_arrows_straight_on": 1}


NARROWS = {10: ([2, 1], {"lanes": "4"}), 20: ([1, 3], {}), 51: ([2, 4, 3], {})}


def test_a_lane_that_leads_nowhere_goes_with_the_lane_beside_it(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, NARROWS, links=_links("10", (0, "20", 0)))
    assert _leads_to(net, "10") == {0: {"20"}, 1: set()}
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20"}, 1: {"20"}}
    assert [row["rule"] for row in report["turns"] if row["approach"] == "10"] == ["every_lane_leads_on"]


def test_an_approach_keeps_its_light_where_no_old_link_of_it_stays(tmp_path: Path) -> None:
    """A foot crossing with a light on a one-way street, where only the right lane leads on, and into the left one. netconvert drops a light all of
    whose links are written anew, and writes a file that nobody can read then."""
    street = {10: ([2, 1], {**ONE_WAY, "lanes": "2"}), 20: ([1, 3], {**ONE_WAY, "lanes": "2"})}
    net, osm = _city(tmp_path, NODES, street, lights=[1], links=_links("10", (0, "20", 1)))
    assert Roads(net.root).lights == {"1"}
    assert apply_the_maps_turns(net, osm)["status"] == "measured"
    assert {link[1::2] for link in Roads(net.root).lit} == {(0, 0), (1, 1)}
    assert {link.get("tl") for link in net.root.findall("connection") if link.get("from") == "10"} == {light.get("id") for light in net.root.findall("tlLogic")}


@pytest.mark.parametrize("light", [True, False])
def test_two_lanes_turn_into_one_only_at_a_light(tmp_path: Path, light: bool) -> None:
    net, osm = _city(tmp_path, NODES, {**NARROWS, 30: ([1, 4], {}), 40: ([1, 5, 3], {})}, lights=[1] if light else [], links=_links("10", (0, "40", 0), (0, "30", 0)))
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"30", "40"}, 1: {"30"} if light else set()}


def test_a_lane_painted_for_a_road_that_is_closed_to_cars_is_none_of_theirs(tmp_path: Path) -> None:
    ways = {**NARROWS, 30: ([1, 4], {"access": "no", "bus": "yes"})}
    net, osm = _city(tmp_path, NODES, ways, links=_links("10", (0, "20", 0), (1, "30", 0)), paint={10: {"turn:lanes:forward": "left|through"}})
    assert _leads_to(net, "10", "bus")[1] == {"30"}
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20"}, 1: set()} and _leads_to(net, "10", "bus")[1] == {"30"}


@pytest.mark.parametrize(("apart", "stays"), [(8.0, False), (24.0, True)])
def test_a_car_turns_back_at_a_light_where_it_gets_round_in_one_go(tmp_path: Path, apart: float, stays: bool) -> None:
    ways = {name: way for name, way in _divided().items() if name != 30} | {51: ([2, 7, 8, 3, 5, 2], {})}
    net, osm = _city(tmp_path, _carriageways(apart), ways, lights=[1, 6], join="1 6", links=_links("10", (0, "20", 0), (0, "70", 0), (0, "-40", 0)))
    assert "70" in _leads_to(net, "10")[0]
    apply_the_maps_turns(net, osm)
    assert ("70" in _leads_to(net, "10")[0]) is stays


def test_the_metres_across_are_the_evidence_for_a_turning_back(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, _carriageways(8.0), _divided(), lights=[1, 6], join="1 6", links=_links("10", (0, "20", 0), (0, "70", 0), (0, "-40", 0)))
    ((*way, why, evidence),) = apply_the_maps_turns(net, osm)["ways_closed"]
    assert (way, why, list(evidence)) == (["10", "70"], "nobody turns back at a light into a lane so near", ["metres"]) and 4.0 < evidence["metres"] < 11.0


def test_a_street_of_another_name_that_leads_off_backwards_is_a_turn_like_any_other(tmp_path: Path) -> None:
    """Near as it is, if no other road lies on that side."""
    ways = {name: way for name, way in _divided().items() if name != 30} | {51: ([2, 7, 8, 3, 5, 2], {})}
    net, osm = _city(tmp_path, _carriageways(8.0), ways, lights=[1, 6], join="1 6", paint={10: {"name": "Quay"}, 70: {"name": "Old Lane"}},
                     links=_links("10", (0, "20", 0), (0, "70", 0), (0, "-40", 0)))
    report = apply_the_maps_turns(net, osm)
    assert "70" in _leads_to(net, "10")[0] and not report["ways_closed"]


@pytest.mark.parametrize(("more", "open_"), [({}, False), ({10: {"turn:lanes": "left|through;right"}}, False), ({10: {"turn:lanes": "reverse;left|through;right"}}, True),
                                             ({80: {"highway": "primary_link"}, 30: {"name": "Side Street"}}, False), ({70: {"name": "Old Lane"}}, True)])
def test_nobody_turns_back_at_a_light_past_another_road_on_the_same_side(tmp_path: Path, more: dict[int, dict[str, str]], open_: bool) -> None:
    """Wide as the street is. An arrow to that side means the other road, and a link road that leads into that one as well says nothing. An
    arrow for turning back does. And a sharp turn into another street is a turn."""
    ways = {**_divided(), 10: ([2, 1], {**ONE_WAY, "lanes": "2"}), 20: ([1, 3], {**ONE_WAY, "lanes": "2"})}
    links = _links("10", (0, "-40", 0), (0, "20", 0), (1, "20", 1), (1, "30", 0), (1, "70", 0))
    net, osm = _city(tmp_path, _carriageways(24.0), ways, lights=[1, 6], join="1 6", links=links, paint=more)
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[1] - {"20"} == {"30"} | ({"70"} if open_ else set())
    told = [[*row[:3], row[3].get("other_road")] for row in report["ways_closed"]]
    assert told == ([] if open_ else [["10", "70", "nobody turns back at a light past another road on that side", "30"]])


@pytest.mark.parametrize(("link", "side", "open_"), [(True, False, True), (False, False, False), (True, True, False)])
def test_a_link_road_that_is_there_for_turning_round_keeps_its_turn(tmp_path: Path, link: bool, side: bool, open_: bool) -> None:
    """Narrow as the middle of the street is. It leads from one half into the other, and nowhere else."""
    ways = {name: way for name, way in _divided().items() if name not in {30, 40}} | {51: ([2, 7, 8, 3, 2], {}), **({30: ([6, 4, 7], {})} if side else {})}
    net, osm = _city(tmp_path, _carriageways(8.0), ways, lights=[1, 6], join="1 6", links=_links("10", (0, "20", 0), (0, "70", 0)),
                     paint={**({80: {"highway": "primary_link"}} if link else {}), **({30: {"name": "Side Street"}} if side else {})})
    report = apply_the_maps_turns(net, osm)
    assert ("70" in _leads_to(net, "10")[0]) is open_ and len(report["ways_closed"]) == (not open_)


@pytest.mark.parametrize(("arrows", "open_"), [("", False), ("left;through", True), ("through", False)])
def test_an_arrow_names_the_other_half_of_a_street_where_it_goes_off_like_any_road(tmp_path: Path, arrows: str, open_: bool) -> None:
    """The half that leads back begins at the same node with a turn of 120 degrees, and only then runs beside the first one."""
    nodes = {1: (0.0, 0.0), 2: (-300.0, 0.0), 3: (300.0, 0.0), 5: (0.0, -300.0), 16: (-2.5, 4.3), 7: (-300.0, 57.0)}
    ways = {10: ([2, 1], ONE_WAY), 20: ([1, 3], ONE_WAY), 70: ([1, 16, 7], ONE_WAY), 40: ([5, 1], ONE_WAY), 51: ([3, 7, 2, 5], {})}
    links = _links("10", (0, "20", 0), (0, "70", 0)) + _links("40", (0, "20", 0), (0, "70", 0))
    net, osm = _city(tmp_path, nodes, ways, lights=[1], links=links, paint={10: {"turn:lanes": arrows}} if arrows else None)
    apply_the_maps_turns(net, osm)
    assert ("70" in _leads_to(net, "10")[0]) is open_


def test_a_turn_into_the_other_end_of_a_ring_street_is_no_turning_back(tmp_path: Path) -> None:
    """One way of the map comes from the west, runs round the block and ends where it began to: who turns left drives against its direction."""
    nodes = {1: (0.0, 0.0), 2: (-300.0, 0.0), 3: (300.0, 0.0), 4: (0.0, 300.0), 5: (0.0, -300.0)}
    ways = {10: ([2, 1, 3, 4, 1], {}), 40: ([1, 5], {}), 51: ([2, 4], {}), 53: ([3, 5], {})}
    net, osm = _city(tmp_path, nodes, ways, lights=[1], links=_links("10#0", (0, "40", 0), (0, "10#1", 0), (0, "-10#3", 0)))
    assert "-10#3" in _leads_to(net, "10#0")[0]
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10#0")[0] == {"40", "10#1", "-10#3"} and not report["ways_closed"]


@pytest.mark.parametrize(("light", "arrow", "stays"), [(True, "", False), (True, "reverse;left;through;right", True), (False, "", True)])
def test_nobody_turns_back_at_a_light_unless_it_is_painted(tmp_path: Path, light: bool, arrow: str, stays: bool) -> None:
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING}, lights=[1] if light else [], paint={10: {"turn:lanes:forward": arrow}} if arrow else None,
                     links=_links("10", (0, "40", 0), (0, "20", 0), (0, "30", 0), (0, "-10", 0)))
    assert "-10" in _leads_to(net, "10")[0]
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[0] == {"20", "30", "40"} | ({"-10"} if stays else set())


ONLY_ON = {**NO_LEFT, "to": "way 20", "restriction": "only_straight_on"}


@pytest.mark.parametrize(("arrows", "relations", "then"), [("left|through;right", [ONLY_ON], "20"), ("", [], "20"), ("reverse|through;right", [], "-10")])
def test_a_lane_that_could_only_turn_back_goes_with_the_lane_beside_it(tmp_path: Path, arrows: str, relations: list[dict[str, str]], then: str) -> None:
    """Its left turn is forbidden, and the network had left it nothing but the way back. At a light that is no way on, unless the lane is painted
    for it."""
    net, osm = _city(tmp_path, NODES, {**_wide(), 20: ([1, 3], {})}, lights=[1], links=_links("10", (0, "40", 0), (0, "20", 0), (1, "-10", 1)),
                     relations=relations, paint={10: {"turn:lanes:forward": arrows}} if arrows else None)
    assert _leads_to(net, "10")[1] == {"-10"}
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[1] == {then} and not report["refused"]
    assert [row[:2] for row in report["ways_closed"]] == ([] if then == "-10" else [["10", "-10"]])


def test_an_arrow_to_a_side_without_a_road_means_turning_back(tmp_path: Path) -> None:
    """Where the map lets cars turn back there. So it is with every lane of the kind in Zurich, and with two in Hamburg (January 2027)."""
    ways = {**{name: way for name, way in _wide().items() if name not in {30, 51, 52}}, 20: ([1, 3], {})}
    net, osm = _city(tmp_path, NODES, ways, lights=[1], links=_links("10", (0, "40", 0), (0, "20", 0), (1, "-10", 1)),
                     paint={10: {"turn:lanes:forward": "left|through;right"}})
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20", "40"}, 1: {"-10"}} and not report["refused"] and not report["ways_closed"]


NO_U_TURN = {"from": "way 10", "via": "way 80", "to": "way 70", "restriction": "no_u_turn"}


@pytest.mark.parametrize(("relations", "ahead", "then"), [([NO_U_TURN], "2", {"20"}), ([NO_U_TURN], "1", {"70"}), ([], "2", {"20", "70"})])
def test_without_a_light_it_does_so_only_where_turning_back_is_forbidden_and_the_road_ahead_has_a_lane_for_it(
        tmp_path: Path, relations: list[dict[str, str]], ahead: str, then: set[str]) -> None:
    ways = {**_divided(), 10: ([2, 1], {**ONE_WAY, "lanes": "2"}), 20: ([1, 3], {**ONE_WAY, "lanes": ahead})}
    net, osm = _city(tmp_path, _carriageways(), ways, join="1 6", links=_links("10", (0, "20", 0), (0, "-40", 0), (1, "70", 0)), relations=relations)
    assert _leads_to(net, "10")[1] == {"70"}
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10")[1] == then


@pytest.mark.parametrize("arrows", ["left|through", ""])
def test_the_other_half_of_a_street_stays_the_way_of_a_lane_where_it_goes_off_like_any_turn(tmp_path: Path, arrows: str) -> None:
    """It begins at the same node with a turn of 120 degrees. No other road lies on that side, and the lane has no other way."""
    nodes = {1: (0.0, 0.0), 2: (-300.0, 0.0), 3: (300.0, 0.0), 5: (0.0, -300.0), 16: (-2.5, 4.3), 7: (-300.0, 57.0)}
    ways = {10: ([2, 1], {**ONE_WAY, "lanes": "2"}), 20: ([1, 3], ONE_WAY), 70: ([1, 16, 7], ONE_WAY), 40: ([5, 1], ONE_WAY), 51: ([3, 7, 2, 5], {})}
    net, osm = _city(tmp_path, nodes, ways, lights=[1], links=_links("10", (0, "20", 0), (1, "70", 0)) + _links("40", (0, "20", 0), (0, "70", 0)),
                     paint={10: {"turn:lanes": arrows}} if arrows else None)
    apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {0: {"20"}, 1: {"70"}}


# What a correction may not do

def _refused(net: Net, osm: Path, approach: str) -> str:
    before = _leads_to(net, approach)
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, approach) == before
    (reason,) = {row["left_as_it_was"] for row in report["approaches_left_as_they_were"] if row["approach"] == approach}
    return reason


def test_no_way_of_the_map_is_closed(tmp_path: Path) -> None:
    """No rule asks for it; whatever one may ask, this check is the last word."""
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING})
    roads = Roads(net.root)
    work = _Approaches(roads, StreetMap(osm, net.root, roads))
    links = dict(work.links["10"])
    work.correct("10", "a_rule", {link: kinds for link, kinds in links.items() if link[2] != "30"})
    assert [row["left_as_it_was"] for row in work.rows] == ["a_way_of_the_map_would_be_closed"] and work.links["10"] == links


def test_nobody_is_given_a_way_that_the_map_does_not_have(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, {**CROSS, **RING}, links=_links("10", (0, "20", 0), (0, "40", 0)), relations=[{**NO_LEFT, "except": "psv"}])
    roads = Roads(net.root)
    work = _Approaches(roads, StreetMap(osm, net.root, roads))
    links = dict(work.links["10"])
    for kinds, reasons in ((frozenset({"bus"}), []), (frozenset({"bus", "passenger"}), ["the_map_has_no_such_way"])):
        work.rows.clear()
        work.correct("10", "a_rule", {**links, ("10", 0, "30", 0): kinds})
        assert [row["left_as_it_was"] for row in work.rows if "left_as_it_was" in row] == reasons


def test_no_lane_loses_its_last_way(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=_links("10", (0, "40", 0), (0, "20", 0), (1, "30", 0)), relations=[NO_LEFT],
                     paint={10: {"turn:lanes:forward": "left|through;right"}})
    assert _refused(net, osm, "10") == "a_lane_would_lose_its_last_way"


def test_no_road_is_left_without_an_entry(tmp_path: Path) -> None:
    ways = {10: ([2, 1], ONE_WAY), 20: ([1, 3], ONE_WAY), 30: ([1, 4], ONE_WAY), 40: ([5, 1], ONE_WAY)}
    links = _links("10", (0, "20", 0), (0, "30", 0)) + _links("40", (0, "20", 0))
    net, osm = _city(tmp_path, NODES, ways, links=links, relations=[NO_LEFT])
    assert _refused(net, osm, "10") == "no_other_way_to_the_road"


def test_a_turning_back_stays_if_there_is_no_other_way_to_the_road(tmp_path: Path) -> None:
    """The road from the south enters it as well, but from the west nobody comes there but by turning back."""
    ways = {10: ([2, 1], {}), 20: ([1, 3], ONE_WAY), 40: ([5, 1], ONE_WAY)}
    links = _links("10", (0, "20", 0), (0, "-10", 0)) + _links("40", (0, "20", 0), (0, "-10", 0))
    net, osm = _city(tmp_path, NODES, ways, lights=[1], links=links)
    assert _refused(net, osm, "10") == "no_other_way_to_the_road"


# Two roads side by side behind a junction, 30 on the left and 20 on the right.
BESIDE = {1: (0.0, 0.0), 2: (-300.0, 0.0), 8: (12.0, 8.0), 3: (300.0, 8.0), 9: (12.0, -8.0), 4: (300.0, -8.0)}


def _crossing(net: Net, name: str) -> list[list[tuple[str, int, str, int]]]:
    return [sorted(pair) for pair in lanes_across(net)[0] if next(iter(pair))[0] == name]


@pytest.mark.parametrize("left", ["30", "20"])
@pytest.mark.parametrize("arrows", ["", "through|through"])
def test_the_left_lane_leads_into_the_road_that_begins_on_the_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arrows: str, left: str) -> None:
    """Two roads that go off in nearly one direction can lie in another order further on than where they begin: here the map says that 20 is the left one."""
    ways = {10: ([2, 1], {**ONE_WAY, "lanes": "2"}), 18: ([1, 8], ONE_WAY), 19: ([1, 9], ONE_WAY), 30: ([8, 3], ONE_WAY), 20: ([9, 4], ONE_WAY)}
    links = _links("10", (1, left, 0), (0, "20" if left == "30" else "30", 0))
    net, osm = _city(tmp_path, BESIDE, ways, join="1 8 9", links=links, paint={10: {"turn:lanes": arrows}} if arrows else None)
    clockwise = StreetMap.clockwise
    monkeypatch.setattr(StreetMap, "clockwise", lambda streets, name, other: clockwise(streets, name, {"20": "30", "30": "20"}.get(other, other)))
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {1: {"30"}, 0: {"20"}} and not _crossing(net, "10") and not report["ways_that_cross"]


def _drawn_across(monkeypatch: pytest.MonkeyPatch, one: tuple[str | int, ...], other: tuple[str | int, ...]) -> None:
    """Have two ways cross wherever a network has both; each is a road, a lane, the road it leads to, and the lane there if that counts."""
    def across(net: Net, known: set[frozenset[tuple[str, int, str, int]]]) -> tuple[set[frozenset[tuple[str, int, str, int]]], set[object]]:
        links = Roads(net.root).links
        return {frozenset((a, b)) for a in links for b in links if (a[:len(one)], b[:len(other)]) == (one, other)} - known, set()

    monkeypatch.setattr(turns, "lanes_across", across)


@pytest.mark.parametrize("light", [True, False])
@pytest.mark.parametrize("before", [True, False])
def test_a_way_back_that_swings_over_the_lane_beside_it_is_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, light: bool, before: bool) -> None:
    """Where the other half of the street begins ahead of the stop line the way back is a bow over the lanes beside it. The network may have it, or
    the arrow of the lane would open it."""
    ways = {name: way for name, way in _divided().items() if name != 30} | {10: ([2, 1], {**ONE_WAY, "lanes": "2"}), 20: ([1, 3], {**ONE_WAY, "lanes": "2"})}
    links = _links("10", *([(1, "70", 0)] if before else []), (0, "20", 0))
    net, osm = _city(tmp_path, _carriageways(), ways, join="1 6", lights=[1, 6] if light else [], links=links, paint={10: {"turn:lanes": "left|through"}})
    _drawn_across(monkeypatch, ("10", 1, "70"), ("10", 0, "20"))
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == {1: {"20"}, 0: {"20"}} and not report["ways_that_cross"]
    assert report["ways_closed"] == ([["10", "70", "the way back cuts across the lane beside it", {"way_of_that_lane": "20"}]] if before else [])
    assert any(row["rule"] == "ways_do_not_cross" for row in report["turns"])


def test_a_lane_keeps_the_one_of_its_two_links_into_a_road_that_does_not_cross(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Where a road begins just behind the stop line, the way to its far lane may cut across that of the lane beside it."""
    ways = {**_wide(), 30: ([1, 4], {"lanes": "4"})}
    net, osm = _city(tmp_path, NODES, ways, links=_links("10", (1, "30", 0), (1, "30", 1), (0, "20", 0)), paint={10: {"turn:lanes:forward": "left|through"}})
    _drawn_across(monkeypatch, ("10", 1, "30", 0), ("10", 0, "20"))
    report = apply_the_maps_turns(net, osm)
    assert {link[1:] for link in Roads(net.root).links if link[0] == "10"} == {(1, "30", 1), (0, "20", 0)}
    assert not report["ways_closed"] and not report["ways_that_cross"]


@pytest.mark.parametrize("arrows", ["left|through", ""])
def test_where_the_arrows_are_against_the_order_of_the_drawing_the_lanes_stay_and_are_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arrows: str) -> None:
    net, osm = _city(tmp_path, NODES, _wide(), lights=[1], links=_links("10", (1, "30", 0), (0, "20", 0)), paint={10: {"turn:lanes:forward": arrows}} if arrows else None)
    _drawn_across(monkeypatch, ("10", 1, "30"), ("10", 0, "20"))
    report = apply_the_maps_turns(net, osm)
    assert _leads_to(net, "10") == ({1: {"30"}, 0: {"20"}} if arrows else {1: {"20"}, 0: {"30"}})
    assert report["ways_that_cross"] == ([[["10", 0, "20", 0], ["10", 1, "30", 0]]] if arrows else [])
