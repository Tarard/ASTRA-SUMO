"""Cars stop at bollards, closed gates and roads closed by any word, and come out again in front of them."""
from __future__ import annotations

from pathlib import Path
import shutil

import pytest
import sumolib

from astra_sumo.core.car_network.street_map import _open_by_tags
from astra_sumo.core.osm_access import closed_to_cars, lane_closures
from astra_sumo.core.osm_dead_ends import PART, dead_ends, stops_cars, ways_back_at_ends
from astra_sumo.core.osm_network import build_osm_network

# A block of streets, 400 m by 300 m, and a street through its middle from node 5 to node 6. The lights at 5 and 13 are one junction.
#            4 --------- 3
#   9 -- 13 -5 -- 7 -- 8 6
#            1 --------- 2
METRES = {1: (0, 0), 2: (400, 0), 3: (400, 300), 4: (0, 300), 5: (0, 150), 6: (400, 150), 7: (200, 150), 8: (300, 150), 9: (-200, 150), 13: (-10, 150),
          14: (800, 150)}  # beyond the edge in the tests that use it
STREET = {"highway": "residential"}
AROUND = {10: ([5, 1, 2, 6], STREET), 11: ([6, 3, 4, 5], STREET), 12: ([9, 13, 5], STREET)}


def _place(node: int) -> tuple[float, float]:
    x, y = METRES[node]
    return 8.5 + x / 75_400, 47.38 + y / 110_574


def _osm(path: Path, ways: dict[int, tuple[list[int], dict[str, str]]], nodes: dict[int, dict[str, str]], relations: str = "") -> Path:
    def tags(row: dict[str, str]) -> str:
        return "".join(f'<tag k="{key}" v="{value}"/>' for key, value in row.items())

    places = {node: _place(node) for node in METRES}
    path.write_text('<osm version="0.6">' + "".join(f'<node id="{node}" lon="{lon:.7f}" lat="{lat:.7f}">{tags(nodes.get(node, {}))}</node>'
                                                    for node, (lon, lat) in places.items())
                    + "".join(f'<way id="{way}">' + "".join(f'<nd ref="{node}"/>' for node in row) + tags(named) + "</way>"
                              for way, (row, named) in ways.items()) + relations + "</osm>", encoding="utf-8")
    return path


def _build(tmp_path: Path, ways, nodes=(), relations: str = "", bbox: str = "8.4,47.3,8.6,47.5", **options) -> tuple[sumolib.net.Net, dict]:
    nodes = {**dict.fromkeys((5, 13), {"highway": "traffic_signals"}), **dict(nodes)}
    report = build_osm_network(bbox=bbox, output_dir=tmp_path / "build", prefix="demo", netconvert_profile="multimodal",
                               source_osm_path=_osm(tmp_path / "input.osm.xml", {**AROUND, **ways}, nodes, relations),
                               allowed_highways={"residential", "tertiary", "primary"}, **options)
    assert report["status"] == "pass" and report["netconvert_signal_grouping"]["plain_finish"]["status"] == "pass", report
    return sumolib.net.readNet(report["net_file"], withInternal=True), report


def _reached(net: sumolib.net.Net, start: str, vehicle: str = "passenger") -> set[str]:
    """The edges that a vehicle can come to from one, over links that its class may take."""
    todo, seen = [net.getEdge(start)], {start}
    while todo:
        for links in todo.pop().getOutgoing().values():
            for link in links:
                end = link.getTo()
                if link.getFromLane().allows(vehicle) and link.getToLane().allows(vehicle) and end.getID() not in seen:
                    seen.add(end.getID())
                    todo.append(end)
    return seen


def _for_cars(net: sumolib.net.Net) -> set[str]:
    return {edge.getID() for edge in net.getEdges(withInternal=False) if edge.allows("passenger")}


@pytest.mark.parametrize("tags,stops", [
    ({"barrier": "bollard"}, True), ({"barrier": "block"}, True), ({"barrier": "gate"}, False), ({"barrier": "lift_gate"}, False),
    ({"barrier": "gate", "locked": "yes"}, True), ({"barrier": "kerb"}, False), ({"barrier": "gate", "access": "private"}, True),
    # What the barrier says of cars comes before its kind; what it says of cycles is none of their business.
    ({"barrier": "bollard", "access": "yes"}, False), ({"barrier": "bollard", "motor_vehicle": "permissive", "access": "no"}, False),
    ({"barrier": "bollard", "bicycle": "yes"}, True), ({"barrier": "lift_gate", "motorcar": "no"}, True),
    ({"barrier": "lift_gate", "motor_vehicle": "permit"}, False),
])
def test_what_a_barrier_says_of_cars_comes_before_its_kind(tags, stops) -> None:
    assert stops_cars(tags) is stops


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
@pytest.mark.parametrize("barrier,bus", [({"barrier": "bollard", "bicycle": "yes"}, False),
                                         ({"barrier": "bollard", "motorcar": "no", "bus": "yes"}, True)])
def test_cars_turn_back_at_a_bollard_and_cycles_pass(tmp_path: Path, barrier, bus) -> None:
    net, report = _build(tmp_path, {20: ([5, 7, 8, 6], STREET)}, {7: barrier})

    assert report["filter_stats"]["dead_ends"]["barriers"] == ["7"]
    roads = _for_cars(net)
    assert all(_reached(net, edge) >= roads for edge in roads)  # no end keeps a car
    pieces = [edge for edge in net.getEdges(withInternal=False) if edge.getID() not in roads]
    assert len(pieces) == 2 and all(15 < edge.getLength() < 21 and edge.allows("bicycle") and edge.allows("bus") is bus for edge in pieces)
    # A cycle goes straight on, a car on either side of the bollard has to drive round the block.
    west = next(edge.getID() for edge in net.getNode("7").getIncoming() if edge.getID() in roads)
    assert {edge.getID() for edge in pieces} & _reached(net, west, "bicycle")


def test_the_piece_behind_a_barrier_is_long_enough_for_a_place_of_its_own() -> None:
    ways = {str(way): (tags, [str(node) for node in nodes]) for way, (nodes, tags) in {**AROUND, 20: ([5, 7, 8, 6], STREET)}.items()}
    places = {str(node): _place(node) for node in METRES}
    bollard = {"7": {"barrier": "bollard"}}

    def closed(places) -> list[tuple[list[str], str | None]]:
        return [tuple(piece) for piece in dead_ends(ways, places, bollard).ways["20"]]

    new = str(PART + 7)
    # The next crossing is nearer on the left, and 20 m towards it are closed.
    assert closed({**places, "7": (_place(5)[0] + 180 / 75_400, _place(5)[1])}) == [(["5", new], None), ([new, "7"], "7"), (["7", "8", "6"], None)]
    # 8 m from the crossing: the piece reaches the crossing and goes on beyond the bollard, so that no join takes the crossing and the bollard for one place.
    near = {**places, "7": (_place(5)[0] + 8 / 75_400, _place(5)[1])}
    [(first, why), (_rest, rest_why)] = closed(near)
    assert (first, why, rest_why) == (["5", "7", new], "7", None)
    # 30 m from the crossing: nothing would be left of the street in between.
    assert closed({**places, "7": (_place(5)[0] + 30 / 75_400, _place(5)[1])}) == [(["5", "7"], "7"), (["7", "8", "6"], None)]


def test_two_barriers_in_a_row_and_one_on_a_loop_close_their_streets() -> None:
    places = {str(node): _place(node) for node in METRES} | {"71": (_place(5)[0] + 130 / 75_400, _place(5)[1]), "72": (_place(5)[0] + 140 / 75_400, _place(5)[1])}
    ways = {str(way): (tags, [str(node) for node in nodes]) for way, (nodes, tags) in AROUND.items()} | {"20": (STREET, ["5", "71", "72", "6"])}
    bollard = {"barrier": "bollard"}
    pieces = dead_ends(ways, places, {"71": bollard, "72": bollard}).ways["20"]
    assert [piece.nodes for piece in pieces if piece.why is None] == [["5", str(PART + 71)], ["72", "6"]]
    # A street that leaves a crossing and comes back to it, as long as two pieces.
    loop = {"1": (STREET, ["5", "8", "9", "5"]), "2": (STREET, ["5", "1"])}
    at = {"5": (8.5, 47.38), "8": (8.5002, 47.38), "9": (8.5002, 47.3801), "1": (8.49, 47.38)}
    assert any(piece.why == "8" for piece in dead_ends(loop, at, {"8": bollard}).ways["1"])


@pytest.mark.parametrize("barrier", [{"barrier": "gate"}, {"barrier": "bollard", "access": "yes"}])
def test_an_open_barrier_cuts_nothing(barrier) -> None:
    ways = {"20": (STREET, ["5", "7", "8", "6"])}
    assert dead_ends(ways, {str(node): _place(node) for node in METRES}, {"7": barrier}).ways == {}


def test_a_barrier_on_a_crossing_is_named_and_closes_nothing() -> None:
    ways = {str(way): (tags, [str(node) for node in nodes]) for way, (nodes, tags) in AROUND.items()}
    found = dead_ends(ways, {str(node): _place(node) for node in METRES}, {"5": {"barrier": "bollard"}})
    assert (found.ways, found.left_open) == ({}, {"5": "on_a_crossing"})


@pytest.mark.parametrize("barrier,stays", [({"barrier": "bollard", "bicycle": "yes"}, True), ({"barrier": "bollard", "motor_vehicle": "no"}, False)])
def test_in_a_one_way_street_only_a_barrier_that_bans_cars_by_a_tag_closes_it(barrier, stays) -> None:
    one_way = {**STREET, "oneway": "yes"}
    ways = {str(way): (tags, [str(node) for node in nodes]) for way, (nodes, tags) in {**AROUND, 20: ([5, 7, 8, 6], one_way)}.items()}
    found = dead_ends(ways, {str(node): _place(node) for node in METRES}, {"7": barrier})
    assert found.left_open == ({"7": "one_way_street_without_a_ban"} if stays else {})
    assert not any(piece.why is None for piece in found.ways["20"]) if not stays else found.ways == {}


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
@pytest.mark.parametrize("tags", [{"motorcar": "no"}, {"motor_vehicle": "private"}, {"access": "private"}, {"vehicle": "delivery"},
                                  {"access": "agricultural;forestry"}, {"motor_vehicle": "military"}])
def test_cars_come_out_of_the_street_in_front_of_a_closed_one(tmp_path: Path, tags) -> None:
    net, _report = _build(tmp_path, {20: ([5, 7], STREET), 21: ([7, 8], {**STREET, **tags}), 22: ([8, 6], STREET)})
    roads = _for_cars(net)
    assert roads >= {"20", "-20", "22", "-22"} and not roads & {"21", "-21"}
    assert all(_reached(net, edge) >= roads for edge in roads)


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
@pytest.mark.parametrize("word,classes", [("private", {"private"}), ("delivery", {"delivery"}), ("military", {"army"}), ("agricultural", set()), ("no", set())])
def test_a_word_lets_in_the_class_of_vehicles_that_it_names(tmp_path: Path, word, classes) -> None:
    net, report = _build(tmp_path, {20: ([5, 7], STREET), 21: ([7, 8], {**STREET, "motor_vehicle": word}), 22: ([8, 6], STREET)})
    motor = {"passenger", "private", "delivery", "army", "truck", "bus", "taxi", "motorcycle"}
    assert set(net.getEdge("21").getPermissions()) & motor == classes and net.getEdge("21").allows("bicycle")
    # They drive through: the links at both ends of the street are open to them as well.
    for vehicle in classes:
        ways_through = [link for edge in ("20", "21") for links in net.getEdge(edge).getOutgoing().values() for link in links
                        if link.getTo().getID() in {"21", "22"}]
        inside = [net.getLane(link.getViaLaneID()) for link in ways_through]
        assert len(inside) == 2 and all(lane.allows(vehicle) for lane in inside)


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
def test_cars_turn_back_at_the_end_of_a_street_beside_a_bus_lane(tmp_path: Path) -> None:
    street = {"highway": "primary", "lanes": "4", "bus:lanes:forward": "designated|", "vehicle:lanes:forward": "no|yes",
              "bus:lanes:backward": "designated|", "vehicle:lanes:backward": "no|yes"}
    net, _report = _build(tmp_path, {20: ([5, 7], street), 21: ([7, 8], {**STREET, "motor_vehicle": "no", "bus": "yes"}), 22: ([8, 6], STREET)})
    roads = _for_cars(net)
    assert {"20", "-20"} <= roads and all(_reached(net, edge) >= roads for edge in roads)


def test_no_way_back_is_given_to_a_road_that_goes_on_or_where_the_map_forbids_it(tmp_path: Path) -> None:
    def lane(edge: str, index: int, allow: str) -> str:
        return f'<lane id="{edge}_{index}" index="{index}" allow="{allow}" length="50" speed="10" shape="0,0 50,0"/>'

    net = tmp_path / "ends.net.xml"  # two lanes each way, the inner one for buses, which alone has the link back
    net.write_text('<net version="1.20">' + f'<edge id="20" from="5" to="7">{lane("20", 0, "passenger")}{lane("20", 1, "bus")}</edge>'
                   f'<edge id="-20" from="7" to="5">{lane("-20", 0, "passenger")}{lane("-20", 1, "bus")}</edge>'
                   '<connection from="20" to="-20" fromLane="1" toLane="1" dir="t" state="M"/>'
                   '<connection from="-20" to="20" fromLane="0" toLane="0" dir="t" state="M"/></net>')
    rule = ('<relation id="1"><member type="way" ref="20" role="from"/><member type="node" ref="7" role="via"/><member type="way" ref="20" role="to"/>'
            '<tag k="type" v="restriction"/><tag k="restriction" v="no_u_turn"/></relation>')
    free, ruled = (_osm(tmp_path / f"{name}.osm.xml", {20: ([5, 7], STREET)}, {}, text) for name, text in (("free", ""), ("ruled", rule)))
    assert ways_back_at_ends(net, free) == [("20", 0, "-20", 0)]
    assert ways_back_at_ends(net, free, [("20", 0, "21", 0)]) == [] == ways_back_at_ends(net, ruled)


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
def test_a_one_way_street_to_a_closed_street_only_is_closed_as_well(tmp_path: Path) -> None:
    one_way = {**STREET, "oneway": "yes"}
    net, report = _build(tmp_path, {20: ([5, 7], one_way), 21: ([7, 8], {**STREET, "motor_vehicle": "no"}), 22: ([8, 6], one_way)})
    roads = _for_cars(net)
    assert not roads & {"20", "21", "-21", "22"} and net.getEdge("20").allows("bicycle") and net.getEdge("22").allows("bus")
    assert all(_reached(net, edge) >= roads for edge in roads)
    assert report["filter_stats"]["dead_ends"]["metres_cut_off_by_closed_roads"] == pytest.approx(300, abs=3)


def test_a_one_way_road_out_of_the_extract_stays_open() -> None:
    # Way 30 leaves the map at node 9; only a closed street led back from there.
    ways = {**AROUND, 12: ([5, 9], {**STREET, "oneway": "yes"}), 30: ([9, 4], {**STREET, "oneway": "yes", "access": "private"})}
    given = {str(way): (tags, [str(node) for node in nodes]) for way, (nodes, tags) in ways.items()}
    places = {str(node): _place(node) for node in METRES}
    assert dead_ends(given, places, {}).ways == {"12": [(["5", "9"], "cut_off")]}
    del given["30"]
    assert dead_ends(given, places, {}).ways == {}


def _on_paper(ways: dict[int, tuple[list[int], dict[str, str]]]) -> dict[str, tuple[dict[str, str], list[str]]]:
    return {str(way): (tags, [str(node) for node in nodes]) for way, (nodes, tags) in {**AROUND, **ways}.items()}


def test_a_way_may_have_a_node_twice_in_a_row() -> None:
    """Then a bollard on it does not stand on a crossing, and the street behind it has a length."""
    places, bollards = {str(node): _place(node) for node in METRES}, {"7": {"barrier": "bollard"}, "8": {"barrier": "bollard"}}
    once, twice = (dead_ends(_on_paper({20: (nodes, STREET)}), places, bollards) for nodes in ([5, 7, 8, 6], [5, 7, 7, 8, 8, 6]))
    assert once.barriers == ["7", "8"] and any(piece.why == "cut_off" for piece in once.ways["20"])
    assert twice == once


def test_a_two_way_street_that_runs_out_of_the_extract_leads_on() -> None:
    """Nobody knows what lies beyond the edge. Behind the bollard at node 7 the street goes on to the east, out of the box."""
    places = {str(node): _place(node) for node in METRES}
    street = {20: ([5, 7, 8], STREET), 21: ([8, 14], STREET)}
    bollard = {"7": {"barrier": "bollard"}}
    west, south, _east, north = (*_place(1), *_place(3))
    box = (west - .01, south - .01, _place(6)[0] + 100 / 75_400, north + .01)

    def closed(ways, box=None) -> set[str]:
        return {way for way, pieces in dead_ends(_on_paper(ways), places, bollard, box).ways.items() if any(piece.why == "cut_off" for piece in pieces)}

    assert closed(street, box) == set()
    assert closed(street, (box[0], box[1], box[2] + .01, box[3])) == {"20", "21"}  # the whole street lies inside: it is a pocket
    # No box is known, and the file lacks the node that the street goes on to.
    assert closed({**street, 21: ([8, 14, 15], STREET)}) == set() and closed(street) == {"20", "21"}


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
@pytest.mark.parametrize("east,metres", [("8.508", 0), ("8.6", 580)])
def test_the_build_knows_its_own_edge(tmp_path: Path, east, metres) -> None:
    """The street behind the bollard, 580 m without the piece at the bollard, ends at node 14: out of the first box, inside the second."""
    _net, report = _build(tmp_path, {20: ([5, 7, 8], STREET), 21: ([8, 14], STREET)}, {7: {"barrier": "bollard"}}, bbox=f"8.4,47.3,{east},47.5")
    assert report["filter_stats"]["dead_ends"]["metres_cut_off_by_closed_roads"] == pytest.approx(metres, abs=25)


def test_a_pocket_with_a_main_road_stays_open_and_is_named() -> None:
    """A one-way road (30) from the crossing at 6 runs into a piece for buses only (31). A street (32) hangs on it. Another pocket lies elsewhere."""
    places = {str(node): _place(node) for node in METRES} | {
        str(node): (_place(6)[0] + x / 75_400, _place(6)[1] + y / 110_574) for node, x, y in ((16, 200, 0), (17, 200, 150), (18, 300, 0))}  # m from 6
    bus_only = {**STREET, "motor_vehicle": "no", "bus": "yes"}

    def found(highway: str):
        one_way = {"highway": highway, "oneway": "yes"}
        return dead_ends(_on_paper({30: ([6, 16], one_way), 31: ([16, 17], bus_only), 32: ([16, 18], STREET), 33: ([17, 3], STREET),
                                    20: ([5, 7], {**STREET, "oneway": "yes"}), 21: ([7, 8], bus_only), 22: ([8, 6], STREET)}), places, {})

    main = found("secondary")
    assert set(main.ways) == {"20"} and main.cut_off_m == pytest.approx(200, abs=2)  # decided for each pocket by itself
    assert main.pockets_left_open == [{"metres": 300, "main_roads": ["30"], "ways": ["30", "32"]}]
    small = found("residential")
    assert set(small.ways) == {"20", "30", "32"} and small.pockets_left_open == []


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
@pytest.mark.parametrize("tags,there,back", [
    ({"motor_vehicle": "yes"}, {"passenger", "truck", "bus"}, {"passenger", "truck", "bus"}),
    ({"vehicle": "destination"}, {"passenger", "truck", "bus", "bicycle"}, {"passenger", "truck", "bus", "bicycle"}),
    ({"motorcar": "permissive", "foot": "yes", "bus": "yes"}, {"passenger", "bus", "pedestrian"}, {"passenger", "bus", "pedestrian"}),
    ({"motor_vehicle:forward": "destination", "bicycle": "yes"}, {"passenger", "truck", "bus", "bicycle"}, {"bicycle"}),
    ({"motor_vehicle": "private"}, set(), set()),
])
def test_a_more_particular_tag_opens_a_road_with_access_no(tmp_path: Path, tags, there, back) -> None:
    """Reishauerstrasse, Zurich: ``access=no`` with ``vehicle=destination``. netconvert reads the first alone."""
    net, report = _build(tmp_path, {20: ([5, 7], STREET), 21: ([7, 8], {**STREET, "access": "no", **tags}), 22: ([8, 6], STREET)})

    def classes(edge: str) -> set[str]:
        return {kind for lane in net.getEdge(edge).getLanes() for kind in lane.getPermissions()} & {"passenger", "truck", "bus", "bicycle", "pedestrian"}

    roads = _for_cars(net)
    if there:
        assert (classes("21"), classes("-21")) == (there, back)
        assert report["filter_stats"]["dead_ends"]["ways_opened_to_cars_against_access_no"] == ["21"]
    assert roads >= {"20", "-20", "22", "-22"} and ("21" in roads) is bool(there)
    around = {edge for edge in roads if edge.lstrip("-").split("#")[0] in {"10", "11"}}
    assert all(_reached(net, edge) >= around for edge in roads)  # cars come out of every street


@pytest.mark.parametrize("tags,closed", [
    ({"access": "private"}, (True, True)), ({"motor_vehicle:forward": "delivery"}, (True, False)), ({"vehicle": "destination"}, (False, False)),
    ({"access": "customers"}, (False, False)), ({"motor_vehicle": "private;residents"}, (False, False)), ({"motor_vehicle": "permit"}, (False, False)),
    ({"access": "private", "motorcar": "yes"}, (False, False)), ({"access": "no"}, (True, True)), ({}, (False, False)),
    # The more particular tag holds beside access=no as well, but no word for other vehicles and no condition opens the road.
    ({"access": "no", "vehicle": "destination"}, (False, False)), ({"access": "no", "motor_vehicle": "yes", "motorcar": "no"}, (True, True)),
    ({"access": "no", "motor_vehicle:backward": "yes"}, (True, False)), ({"access": "no", "motor_vehicle": "psv"}, (True, True)),
    ({"access": "no", "motor_vehicle:conditional": "yes @ (Mo-Fr)"}, (True, True)), ({"access": "no", "vehicle": "unknown"}, (True, True)),
])
def test_words_that_close_a_road_to_the_cars_of_the_public(tags, closed) -> None:
    road = {**STREET, **tags}
    assert tuple(closed_to_cars(road, direction) for direction in ("forward", "backward")) == closed
    told = lane_closures(road)
    assert [f"vehicle:lanes:{direction}" in told for direction in ("forward", "backward")] == (
        [False, False] if tags.get("access") == "no" else list(closed))  # netconvert reads access=no itself


def test_the_way_through_a_junction_does_not_lead_over_a_road_closed_by_a_word() -> None:
    """The rules for cars read the tags themselves where no road of the network is left."""
    assert "passenger" in _open_by_tags({**STREET, "access": "destination"}, False)
    for word in ("private", "delivery", "agricultural", "forestry", "military", "no"):
        assert "passenger" not in _open_by_tags({**STREET, "motor_vehicle": word}, False)


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
def test_a_turn_restriction_stays_with_the_piece_of_the_way_at_its_junction(tmp_path: Path) -> None:
    rule = ('<relation id="1"><member type="way" ref="20" role="from"/><member type="node" ref="6" role="via"/><member type="way" ref="11" role="to"/>'
            '<tag k="type" v="restriction"/><tag k="restriction" v="no_left_turn"/></relation>')
    net, _report = _build(tmp_path, {20: ([5, 7, 8, 6], STREET)}, {7: {"barrier": "bollard"}}, rule)
    roads = _for_cars(net)
    [into] = [edge for edge in net.getNode("6").getIncoming() if edge.getID() in roads and int(edge.getID().lstrip("-").split("#")[0]) % PART == 20]
    assert {other.getID().split("#")[0] for other in into.getOutgoing() if other.getID() in roads} == {"-10"}
