"""Two roads on one level never lie on the same ground: small networks built by netconvert."""

from __future__ import annotations

from collections.abc import Iterable
import itertools
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import scipy.sparse
import shapely

from astra_sumo.core.car_network import surface
from astra_sumo.core.car_network.model import Net, Point, Roads, line_of, points_of, set_line
from astra_sumo.core.car_network.surface import keep_roads_apart, shared_ground
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

CENTRE, SPEED = 'spreadType="center"', 'speed="13.89"'


def _net(folder: Path, nodes: dict[str, tuple[float, float, str]], edges: dict[str, tuple[str, str, int, str]],
         tags: dict[str, dict[str, str]] | None = None, *options: str) -> Net:
    """``nodes``: x, y, type. ``edges``: from, to, lanes, further attributes."""
    texts = {
        "nod": "<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}" type="{kind}"/>' for n, (x, y, kind) in nodes.items()) + "</nodes>",
        "edg": "<edges>" + "".join(
            f'<edge id="{n}" from="{a}" to="{b}" numLanes="{count}" {more if "speed" in more else SPEED + " " + more} disallow="pedestrian">'
            + "".join(f'<param key="{key}" value="{value}"/>' for key, value in (tags or {}).get(n, {}).items()) + "</edge>"
            for n, (a, b, count, more) in edges.items()) + "</edges>"}
    for kind, text in texts.items():
        (folder / f"in.{kind}.xml").write_text(text)
    done = run_command(["netconvert", "-n", str(folder / "in.nod.xml"), "-e", str(folder / "in.edg.xml"), "--no-turnarounds", "true",
                        *options, "-o", str(folder / "in.net.xml")])
    assert done.returncode == 0, done.stderr
    return Net(folder / "in.net.xml", folder / "out.net.xml", 120.0)


def _ended(net: Net, lines: dict[str, list[Point]]) -> Net:
    """The network with roads that have ends of their own, as the steps before this one leave it."""
    net.keep_ends()
    roads = Roads(net.root)
    for name, line in lines.items():
        set_line(roads.edges[name], line)
    tree = net.convert()
    assert tree is not None
    net.take(tree)
    return net


def _apart(net: Net) -> tuple[dict, Roads, Roads]:
    before = Roads(net.copy().root)
    report = keep_roads_apart(net)
    assert report["pairs_before"], "the roads have to share ground before"
    after = Roads(net.root)
    assert after.links == before.links and after.lit == before.lit
    return report, before, after


def _shared_m2(roads: Roads) -> float:
    return sum(row.m2 for row in shared_ground(roads, beside_only=False))


def _lane(roads: Roads, name: str, lane: int = 0) -> list[Point]:
    return points_of(roads.edges[name].findall("lane")[lane].get("shape", ""))


def _as_before(before: Roads, after: Roads, name: str) -> bool:
    return [lane.get("shape") for lane in before.edges[name].findall("lane")] == [lane.get("shape") for lane in after.edges[name].findall("lane")]


def _two_directions(folder: Path, lanes: int = 2, apart_m: float = 5.0, *options: str, tags: dict[str, dict[str, str]] | None = None) -> Net:
    """Two roads in opposite directions, drawn ``apart_m`` from each other."""
    return _net(folder, {"a": (0, 0, "priority"), "b": (400, 0, "priority"), "c": (400, apart_m, "priority"), "d": (0, apart_m, "priority")},
                {"east": ("a", "b", lanes, CENTRE), "west": ("c", "d", lanes, CENTRE)}, tags, *options)


def _merge(folder: Path, main: int, ramp: int, on: int, rank: tuple[int, int] = (9, 5)) -> Net:
    """A motorway and a ramp that meet at 11 degrees and go on in one road, each drawn to the end of its line. ``rank``: of the two."""
    net = _net(folder, {"a": (0, 0, "priority"), "r": (0, -60, "priority"), "m": (300, 0, "priority"), "b": (600, 0, "priority")},
               {"main": ("a", "m", main, f'{CENTRE} priority="{rank[0]}"'), "ramp": ("r", "m", ramp, f'{CENTRE} priority="{rank[1]}"'),
                "on": ("m", "b", on, f'{CENTRE} priority="9"')})
    return _ended(net, {"main": [(0, 0), (297, 0)], "ramp": [(0, -60), (297, -0.6)], "on": [(303, 0), (600, 0)]})


def _lets_go_first(net: Net) -> set[tuple[str, str]]:
    """(road, other): at the end of the two the cars of the road let those of the other go first, by the states that SUMO reads."""
    states = {name: {link.get("state") for link in net.root.findall("connection") if link.get("from") == name} for name in Roads(net.root).edges}
    return {(name, other) for name, other in itertools.permutations(states, 2)
            if states[name] == {"m"} and states[other] == {"M"} and Roads(net.root).end(name) == Roads(net.root).end(other)}


def _at(degrees: float, metres: float) -> Point:
    """A place so many metres before the node at the origin, on a line that leads into it from the south-west."""
    angle = np.radians(degrees)
    return -metres * float(np.cos(angle)), -metres * float(np.sin(angle))


def _two_into_one(folder: Path, lanes: int, one: tuple[float, float, int], two: tuple[float, float, int]) -> Net:
    """Two roads of so many lanes that go on in one with as many. ``one`` and ``two``: degrees, metres and rank of each."""
    net = _net(folder, {"a": (*_at(*one[:2]), "priority"), "r": (*_at(*two[:2]), "priority"), "m": (0, 0, "priority"), "b": (300, 0, "priority")},
               {"one": ("a", "m", lanes, f'{CENTRE} priority="{one[2]}"'), "two": ("r", "m", lanes, f'{CENTRE} priority="{two[2]}"'),
                "on": ("m", "b", lanes, f'{CENTRE} priority="9"')})
    return _ended(net, {"one": [_at(*one[:2]), _at(one[0], 3)], "two": [_at(*two[:2]), _at(two[0], 3)], "on": [(3, 0), (300, 0)]})


def test_two_carriageways_share_the_move(tmp_path: Path) -> None:
    report, before, after = _apart(_two_directions(tmp_path))
    assert report["status"] == "measured" and report["m2_before"] > 400 and report["m2_after"] == 0 == _shared_m2(after)
    assert -1.0 < line_of(after, "east")[1][1] < -0.5 and 5.5 < line_of(after, "west")[1][1] < 6.0
    assert all(after.length(name) == pytest.approx(before.length(name), abs=2.0) for name in ("east", "west"))


def test_a_second_time_there_is_nothing_to_do(tmp_path: Path) -> None:
    net = _two_directions(tmp_path)
    assert keep_roads_apart(net)["status"] == "measured"
    assert keep_roads_apart(net) == {"status": "no_effect", "pairs_before": 0, "m2_before": 0}


def test_a_later_netconvert_keeps_the_places(tmp_path: Path) -> None:
    net = _merge(tmp_path, 2, 2, 2)
    _report, _before, after = _apart(net)
    again = net.convert()
    assert again is not None
    assert all(_as_before(after, Roads(again.getroot()), name) for name in after.edges)


@pytest.mark.parametrize("left_hand", [False, True])
def test_two_directions_on_one_line_keep_to_the_side_of_the_traffic(tmp_path: Path, left_hand: bool) -> None:
    net = _two_directions(tmp_path, 1, 0.0, *(("--lefthand", "true") if left_hand else ()))
    report, _before, after = _apart(net)
    assert report["m2_after"] == 0
    east, west = line_of(after, "east")[1][1], line_of(after, "west")[1][1]
    assert (east > 1.5 and west < -1.5) if left_hand else (east < -1.5 and west > 1.5)


def test_a_bridge_over_a_road_is_no_shared_ground(tmp_path: Path) -> None:
    net = _two_directions(tmp_path, tags={"east": {"bridge": "yes", "layer": "1"}})
    assert keep_roads_apart(net) == {"status": "no_effect", "pairs_before": 0, "m2_before": 0}


@pytest.mark.parametrize(("levels", "pairs"), [("1/yes/no:0.5 0/no/no:1", 1), ("0/no/no:0.5 1/yes/no:1", 0)])
def test_a_road_that_is_one_with_its_bridge_has_every_level_where_it_lies(tmp_path: Path, levels: str, pairs: int) -> None:
    """A bridge of another street passes over the western half of the road, or lies beside the bridge that the road has there itself."""
    bridge = {"bridge": "yes", "layer": "1"}
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (400, 0, "priority"), "c": (150, 5, "priority"), "d": (0, 5, "priority")},
               {"east": ("a", "b", 2, CENTRE), "west": ("c", "d", 2, CENTRE)}, {"east": {**bridge, "levels": levels}, "west": bridge})
    assert keep_roads_apart(net)["pairs_before"] == pairs


def test_two_approaches_of_one_light_stay_side_by_side(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "f": (200, 0, "priority"), "l": (290, 0, "traffic_light"), "n": (290, 100, "priority"),
                          "s": (290, -100, "priority"), "b": (400, 0, "priority")},
               {"in": ("a", "f", 2, ""), "ahead": ("f", "l", 2, 'priority="5"'), "right": ("f", "l", 1, 'shape="200,0 215,-3 290,-3"'),
                "north": ("n", "l", 1, ""), "out": ("l", "b", 2, ""), "south": ("l", "s", 1, "")})
    report, before, after = _apart(net)
    assert report["m2_before"] > 100 and _shared_m2(after) == 0 and report["roads_ended_where_clear"] == []
    assert all(after.length(name) > before.length(name) - 5 for name in ("ahead", "right"))
    assert _lane(after, "right")[-1][1] < _lane(after, "ahead", 0)[-1][1] - 3.0


def test_a_ramp_without_a_lane_of_its_own_ends_where_it_is_clear(tmp_path: Path) -> None:
    report, before, after = _apart(_merge(tmp_path, 2, 2, 2))
    assert report["m2_before"] > 50 and _shared_m2(after) == 0 and report["roads_ended_where_clear"] == ["ramp"]
    assert before.length("ramp") - 50 < after.length("ramp") < before.length("ramp") - 10
    assert all(abs(y) < 0.2 for _x, y in line_of(after, "main"))


def test_the_road_that_lets_the_other_go_first_ends_also_when_it_goes_straight_on(tmp_path: Path) -> None:
    """The cars of the ramp have the right of way here. Ended where it is clear they would drive over the last metres of the other road, where its
    cars wait for them."""
    net = _merge(tmp_path, 2, 2, 2, (5, 9))
    assert _lets_go_first(net) == {("main", "ramp")}
    report, before, after = _apart(net)
    assert report["m2_before"] > 50 and _shared_m2(after) == 0 and report["roads_ended_where_clear"] == ["main"]
    assert before.length("main") - 50 < after.length("main") < before.length("main") - 10 and _lets_go_first(net) == {("main", "ramp")}
    assert after.length("ramp") == pytest.approx(before.length("ramp"), abs=1)


@pytest.mark.parametrize(("rank", "waiting"), [((9, 5), False), ((5, 9), True)])
def test_what_cars_drive_over_inside_a_junction_is_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rank: tuple[int, int], waiting: bool) -> None:
    """The ramp ends where it is clear; its cars go on over the last metres of the other road, which is no shared ground of two roads."""
    monkeypatch.setattr(surface._Plan, "who_ends", lambda _plan, _first, _second, _which: ("ramp", "main", True))
    report, _before, _after = _apart(_merge(tmp_path, 2, 2, 2, rank))
    assert report["m2_after"] == 0 and report["m2_driven_over_before"] < 5 < 20 < report["m2_driven_over_after"]
    assert (report["m2_driven_over_where_cars_wait_after"] > 20) == waiting == bool(report["driven_over_where_cars_wait"])


def test_both_roads_end_beside_each_other_where_the_one_that_waits_is_too_short(tmp_path: Path) -> None:
    net = _two_into_one(tmp_path, 5, (0, 60, 12), (-25, 24, 11))  # 24 m of road, and the two are not clear of each other on any of them
    report, before, after = _apart(net)
    assert report["m2_before"] > 150 and _shared_m2(after) == 0 and report["roads_ended_where_clear"] == ["one", "two"]
    assert 10 < after.length("two") < 12 and before.length("one") - after.length("one") == pytest.approx(before.length("two") - after.length("two"), abs=1)
    assert report["m2_driven_over_where_cars_wait_after"] == 0


@pytest.mark.parametrize(("degrees", "ended"), [((4, 8), ["two"]), ((5, 6), [])])
def test_the_right_of_way_does_not_turn_round(tmp_path: Path, degrees: tuple[float, float], ended: list[str]) -> None:
    """Of two roads of one rank netconvert lets the straighter one go first, and the end of a road that is drawn anew points elsewhere."""
    net = _two_into_one(tmp_path, 2, (degrees[0], 200, 9), (degrees[1], 200, 9))
    assert _lets_go_first(net) == {("two", "one")}
    report, _before, after = _apart(net)
    assert report["roads_ended_where_clear"] == ended and _shared_m2(after) == 0 and _lets_go_first(net) == {("two", "one")}
    assert report["m2_driven_over_where_cars_wait_after"] == 0


def test_a_road_that_ends_keeps_10_m_and_room_for_two_cars_before_a_light(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "f": (100, 0, "priority"), "b": (300, 0, "priority"), "m": (122, -4, "priority"), "l": (142, -4, "traffic_light"),
                          "c": (300, -40, "priority"), "s": (142, -90, "priority")},
               {"in": ("a", "f", 2, CENTRE), "main": ("f", "b", 2, CENTRE), "off": ("f", "m", 2, CENTRE), "last": ("m", "l", 2, f'{CENTRE} speed="8.33"'),
                "on": ("l", "c", 2, CENTRE), "side": ("s", "l", 1, CENTRE)})
    plan = surface._Plan(_ended(net, {"off": [(103, -0.5), (121, -4)], "last": [(123, -4), (136, -4)]}).root)
    metres = {name: plan.roads.length(name) for name in plan.roads.edges}
    assert plan.room("main") == np.inf and plan.room("off") == pytest.approx(metres["off"] + metres["last"]) and plan.room("last") == metres["last"]
    assert plan.spare("main") == pytest.approx(metres["main"] - 10.5, abs=0.5) and plan.spare("off") == pytest.approx(metres["off"] - 10.5, abs=0.5)
    assert plan.spare("last") < 0  # 13 m to the light, if a road parted from it there


def _fork(folder: Path, main: int, off: int) -> Net:
    """A road of three lanes that runs straight on, and lanes that leave it to a light 54 m behind."""
    net = _net(folder, {"a": (-200, 0, "priority"), "f": (0, 0, "priority"), "b": (300, 0, "priority"), "l": (54, -6, "traffic_light"), "x": (150, -40, "priority"),
                        "y": (54, -90, "priority")},
               {"in": ("a", "f", 3, f'{CENTRE} priority="9"'), "main": ("f", "b", main, f'{CENTRE} priority="9"'),
                "off": ("f", "l", off, f'{CENTRE} priority="5"'), "on": ("l", "x", 2, CENTRE), "side": ("y", "l", 1, CENTRE)})
    return _ended(net, {"in": [(-200, 0), (-2, 0)], "main": [(2, 0), (300, 0)], "off": [(2, -0.2), (50, -6)], "on": [(60, -6), (150, -40)],
                        "side": [(54, -90), (54, -12)]})


@pytest.mark.parametrize("main", [3, 4])
def test_the_road_that_goes_straight_on_stays_where_two_lanes_are_too_many(tmp_path: Path, main: int) -> None:
    """The lanes that leave it are on its ground all the way to their light. They move and begin later, but give up no more than it needs."""
    report, before, after = _apart(_fork(tmp_path, main, 2))
    assert report["m2_before"] > 150 and _shared_m2(after) == 0 and report["roads_ended_where_clear"] == ["off"]
    aside = np.mean([_lane(after, "main", lane)[0][1] - _lane(after, "in", lane)[-1][1] for lane in range(3)])
    assert abs(aside) < 1.7  # half a lane beside the lanes in front of it; 3.6 and 4.0 m if both made room alike
    assert 1 < before.length("off") - after.length("off") < before.length("off") / 4 + 1 and report["metres_given_up"]["off"][0] < 13


def test_a_ramp_with_a_lane_of_its_own_is_drawn_in_front_of_it(tmp_path: Path) -> None:
    report, before, after = _apart(_merge(tmp_path, 3, 1, 4))
    assert report["m2_before"] > 30 and _shared_m2(after) == 0 and report["roads_ended_where_clear"] == []
    assert after.length("ramp") == pytest.approx(before.length("ramp"), abs=5)
    assert _lane(after, "ramp")[-1][1] == pytest.approx(_lane(after, "on", 0)[0][1], abs=1.0)
    assert _lane(after, "main", 2)[-1][1] == pytest.approx(_lane(after, "on", 3)[0][1], abs=1.0)


def test_two_roads_in_a_row_are_taken_back(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "m": (100, 0, "priority"), "b": (200, 0, "priority"), "c": (200, -80, "priority")},
               {"first": ("a", "m", 2, CENTRE), "second": ("m", "b", 2, CENTRE), "off": ("m", "c", 1, CENTRE)})
    report, before, after = _apart(_ended(net, {"first": [(0, 0), (102, 0)], "second": [(99, 0), (200, 0)], "off": [(108, -7), (200, -80)]}))
    assert report["m2_before"] > 10 and _shared_m2(after) == 0
    assert _lane(after, "second")[0][0] - _lane(after, "first")[-1][0] >= 1.9
    assert all(before.length(name) - after.length(name) < 9 for name in ("first", "second"))


def _side_street(folder: Path, length_m: float, x: float = 100.0) -> Net:
    """A side street that is drawn on over the road it leads into."""
    net = _net(folder, {"a": (0, 0, "priority"), "s": (x, length_m, "priority"), "m": (100, 0, "priority"), "b": (200, 0, "priority")},
               {"main": ("a", "m", 2, f'{CENTRE} priority="9"'), "side": ("s", "m", 1, f'{CENTRE} priority="3"'),
                "on": ("m", "b", 2, f'{CENTRE} priority="9"')})
    return _ended(net, {"main": [(0, 0), (103, 0)], "side": [(x, length_m), (x, -1)], "on": [(106, 0), (200, 0)]})


def test_a_side_street_ends_before_the_road_it_leads_into(tmp_path: Path) -> None:
    report, before, after = _apart(_side_street(tmp_path, 100))
    assert report["m2_before"] > 10 and report["m2_after"] == 0 and report["roads_ended_where_clear"] == ["side"]
    assert _as_before(before, after, "main") and 3.2 < _lane(after, "side")[-1][1] < 5.0


def test_a_side_street_too_short_to_end_earlier_stays(tmp_path: Path) -> None:
    report, before, after = _apart(_side_street(tmp_path, 9, 94))
    assert report["status"] == "no_effect" and report["refused"][0][3] == "they cross, and neither can end before the other"
    assert all(_as_before(before, after, name) for name in before.edges)


def test_two_directions_round_a_corner_part_on_both_sides_of_it(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (100, -60, "priority"), "c": (100, -58, "priority"), "d": (0, 2, "priority")},
               {"out": ("a", "b", 1, f'{CENTRE} shape="0,0 50,0 50,-60 100,-60"'),
                "back": ("c", "d", 1, f'{CENTRE} shape="100,-58 52,-58 52,2 0,2"')})
    report, before, after = _apart(net)
    assert report["m2_before"] > 100 and report["m2_after"] == 0 and report["refused"] == []
    assert all(after.length(name) == pytest.approx(before.length(name), abs=3) for name in ("out", "back"))


def test_a_junction_gets_an_outline_where_netconvert_covers_the_roads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = itertools.cycle([99.0, 1.0])  # first for the junction as netconvert drew it, then for the outline
    monkeypatch.setattr(surface, "_covered_m2", lambda _outline, _roads: next(answers))
    report, _before, after = _apart(_merge(tmp_path, 3, 1, 4))
    assert report["junctions_with_an_outline"] == ["m"] and report["m2_after"] == 0 == _shared_m2(after)
    assert _lane(after, "main")[-1][0] == pytest.approx(297, abs=0.5) and _lane(after, "on")[0][0] == pytest.approx(303, abs=0.5)


@pytest.mark.parametrize("at_a_light", [True, False])
def test_a_road_in_front_of_a_light_keeps_its_length(at_a_light: bool) -> None:
    """A bend that is moved to its inner side gets shorter; where cars queue the road begins earlier instead."""
    road = surface._Road(np.array([[0.0, 0.0], [30.0, 0.0], [30.0, -30.0]]), [(0.0, 3.2)], at_a_light)
    road.aside[:] = 0.8  # to the right, as the road bends
    assert shapely.LineString(road.drawn()).length == pytest.approx(60.0 if at_a_light else 58.4, abs=0.1)
    assert road.drawn()[-1] == pytest.approx([29.2, -30.0], abs=0.02)  # the stop line stays where it is


def test_two_roads_that_end_at_one_long_junction_can_still_run_beside_each_other(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "m": (100, 0, "priority"), "b": (200, 1, "priority"), "c": (100, 80, "priority")},
               {"east": ("a", "m", 1, CENTRE), "west": ("b", "m", 1, CENTRE), "on": ("m", "c", 1, CENTRE)})
    report, _before, after = _apart(_ended(net, {"east": [(0, 0), (99, 0)], "west": [(200, 1), (85, 1), (60, 20)], "on": [(104, 6), (100, 80)]}))
    assert report["m2_before"] > 20 and report["m2_after"] == 0 and report["refused"] == []
    assert after.length("east") > 95 and after.length("west") > 140


def _street_of_crossings(folder: Path, count: int) -> Net:
    """A street with a side street every 60 m, and one road beside it that lies on the middle one of its pieces."""
    nodes = {f"n{i}": (60.0 * i, 0.0, "priority") for i in range(count + 1)} | {f"s{i}": (60.0 * i, -60.0, "priority") for i in range(1, count)}
    half = 60.0 * (count // 2)
    nodes |= {"p": (half + 5, 5.0, "priority"), "q": (half + 55, 5.0, "priority")}
    return _net(folder, nodes, {f"r{i}": (f"n{i}", f"n{i + 1}", 2, CENTRE) for i in range(count)}
                | {f"side{i}": (f"n{i}", f"s{i}", 1, CENTRE) for i in range(1, count)} | {"beside": ("q", "p", 2, CENTRE)})


def test_one_place_does_not_lead_to_the_next_through_the_city(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _street_of_crossings(tmp_path, 14)
    report, before, after = _apart(net)
    assert report["m2_before"] > 50 and report["m2_after"] == 0 and report["refused"] == []
    far = {"r0", "r1", "r2", "r11", "r12", "r13", "side1", "side2", "side12", "side13"}
    assert far < before.edges.keys() and all(_as_before(before, after, name) for name in far)
    assert 2 <= report["largest_group"]["roads"] < 8

    # An end that is told is cut square and can touch a neighbour with a corner. Here every one does: it runs on into the next piece.
    told = surface.tell_ends

    def touching(roads: Roads, nodes: Iterable[str], cuts: dict[tuple[str, bool], float] | None = None) -> None:
        for node in nodes:
            gap = {end.road: end.cut_m for end in surface.ends_at(roads, node)}
            onward = [name for name in roads.outgoing[node] if name.startswith("r")]
            told(roads, [node], {(name, True): -gap[onward[0]] - 0.1 for name in roads.incoming[node]} if onward else cuts)

    monkeypatch.setattr(surface, "tell_ends", touching)
    plan = surface._Plan(_street_of_crossings(tmp_path, 14).root)
    plan.run()
    assert "r7" in plan.road and len(plan.road) < 8 and not far & plan.road.keys()  # of 28 roads


def _side_by_side(folder: Path, places: list[float]) -> Net:
    """Roads of one lane beside each other, 200 m long, at these distances from the first one."""
    nodes = {f"{end}{i}": (x, y, "priority") for i, y in enumerate(places) for end, x in (("a", 0.0), ("b", 200.0))}
    return _net(folder, nodes, {f"road{i}": (f"a{i}", f"b{i}", 1, CENTRE) for i in range(len(places))})


def test_a_push_is_passed_on_where_there_is_room_behind(tmp_path: Path) -> None:
    report, before, after = _apart(_side_by_side(tmp_path, [0.0, 1.7, 5.0, 12.0]))  # the third road lies free, 0.1 m beside the second
    assert report["m2_before"] > 200 and report["m2_after"] == 0 and report["refused"] == []
    assert line_of(after, "road2")[1][1] > 5.3 and _as_before(before, after, "road3")


def test_a_push_that_would_go_on_and_on_is_the_wrong_answer(tmp_path: Path) -> None:
    """Two roads on one ground between ten that lie close: to part them all would have to move."""
    places = [3.3 * i for i in range(6)] + [3.3 * i + 1.7 for i in range(5, 11)]
    report, before, after = _apart(_side_by_side(tmp_path, places))
    assert report["status"] == "no_effect" and [row[3] for row in report["refused"]] == ["road5: it would push one road after the other aside"]
    assert all(_as_before(before, after, name) for name in before.edges) and report["largest_group"]["roads"] <= 6


def test_too_many_roads_are_not_settled_together(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(surface, "_MOST_TOGETHER", 300)  # the two roads have 400 points
    report, before, after = _apart(_two_directions(tmp_path))
    assert report["status"] == "no_effect" and report["refused"][0][3] == "too many roads hang together"
    assert all(_as_before(before, after, name) for name in before.edges)


def test_a_road_that_goes_on_stays_when_too_many_would_hang_together(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def net(folder: Path) -> Net:
        folder.mkdir()
        return _net(folder, {"a": (0, 0, "priority"), "b": (200, 0, "priority"), "c": (200, 5, "priority"), "d": (0, 5, "priority"),
                             "z": (400, 0, "priority")},
                    {"east": ("a", "b", 2, CENTRE), "west": ("c", "d", 2, CENTRE), "on": ("b", "z", 2, f'{CENTRE} speed="8.33"')})

    report, before, after = _apart(net(tmp_path / "together"))
    assert report["m2_after"] == 0 and report["largest_group"]["roads"] == 3 and line_of(after, "on")[0][1] < -0.3
    monkeypatch.setattr(surface, "_MOST_TOGETHER", 250)  # room for two of the three roads
    report, before, after = _apart(net(tmp_path / "apart"))
    assert report["m2_before"] > 200 and report["m2_after"] < 2 and report["largest_group"]["roads"] == 2
    assert _lane(after, "on")[0] == pytest.approx(_lane(before, "on")[0], abs=0.5)  # ends less than a metre apart meet in the middle


def test_roads_in_a_row_are_told_by_where_they_are_planned(tmp_path: Path) -> None:
    """A ramp that was moved 8 m runs into the road behind the junction: the two lie in a row, though neither end is where it was drawn."""
    roads = Roads(_net(tmp_path, {"a": (0, 0, "priority"), "m": (100, 0, "priority"), "b": (200, 0, "priority")},
                       {"first": ("a", "m", 1, CENTRE), "second": ("m", "b", 1, CENTRE)}).root)
    lines = {"first": np.array([[0.0, -8.0], [101.0, -8.0]]), "second": np.array([[99.0, -8.0], [200.0, -8.0]])}
    lies = {name: shapely.LineString(line).buffer(1.6, cap_style="flat") for name, line in lines.items()}
    assert [row.kind for row in surface._shared(roads, lies, 0.3, None, lines)] == ["in a row"]
    assert [row.kind for row in surface._shared(roads, lies, 0.3)] == ["beside"]


def _a_place_without_room_and_another(folder: Path) -> Net:
    return _net(folder, {"a": (0, 0, "priority"), "b": (400, 0, "priority"), "c": (400, 1, "priority"), "d": (0, 1, "priority"),
                         "e": (0, 500, "priority"), "f": (400, 500, "priority"), "g": (400, 505, "priority"), "h": (0, 505, "priority")},
                {"wide1": ("a", "b", 5, CENTRE), "wide2": ("c", "d", 5, CENTRE), "east": ("e", "f", 2, CENTRE), "west": ("g", "h", 2, CENTRE)})


def test_a_place_that_finds_no_end_does_not_stop_the_others(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """There is always one way more to try here. Every group of roads has tries of its own."""
    asked = []
    monkeypatch.setattr(surface._Plan, "other_way", lambda _plan, names, _spoilt: asked.append(set(names)) or True)
    report, before, after = _apart(_a_place_without_room_and_another(tmp_path))
    assert report["status"] == "measured" and [row[1:3] for row in report["refused"]] == [["wide1", "wide2"]]
    assert report["pairs_after"] == 1 and [row[1:] for row in report["settled"]] == [["east", "west"]]
    assert asked == [{"wide1", "wide2"}] * surface._TRIES and _as_before(before, after, "wide1")


def test_all_lanes_of_a_toll_plaza_are_settled_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Eight ways of one lane fan out from a road with three and run together again: every one begins and ends where it is clear of the next."""
    places = [3.3 * (number - 3.5) for number in range(8)]
    net = _net(tmp_path, {"a": (-200, 0, "priority"), "f": (0, 0, "priority"), "j": (90, 0, "priority"), "b": (290, 0, "priority")},
               {"in": ("a", "f", 3, CENTRE), "out": ("j", "b", 3, CENTRE)}
               | {f"booth{number}": ("f", "j", 1, f'{CENTRE} shape="0,0 30,{y:.2f} 60,{y:.2f} 90,0"') for number, y in enumerate(places)})
    runs, run = [], surface._Plan.run
    monkeypatch.setattr(surface._Plan, "run", lambda plan: runs.append(run(plan)) or runs[-1])
    report, _before, after = _apart(_ended(net, {"in": [(-200, 0), (-3, 0)], "out": [(93, 0), (290, 0)]}))
    assert report["m2_before"] > 400 and report["m2_after"] == 0 and report["refused"] == []
    assert sum(map(bool, runs)) == 1  # once some roads would have been spoilt; then all of them ended where they are clear
    assert all(after.length(name) > 20 for name in after.edges)


def test_a_road_that_is_spoilt_where_it_is_clear_ends_further_on(tmp_path: Path) -> None:
    plan = surface._Plan(_merge(tmp_path, 3, 1, 4).root)
    assert plan.run() == {} and not plan.ended
    given_up = []
    for _try in range(3):
        assert plan.other_way({"main", "ramp"}, {"ramp"})
        given_up.append(plan.of("ramp").cut[-1])
    assert plan.ended == {"ramp"} and given_up[0] > 10 and np.diff(given_up) == pytest.approx([5.0, 5.0], abs=0.1)
    assert plan.other_way({"main", "ramp"}, {"main"}) is False  # the two are clear of each other, and the ramp is not what is spoilt


def test_roads_without_room_stay_and_another_place_is_settled(tmp_path: Path) -> None:
    """Two times five lanes on one line would have to move 8 m each. Every place is settled or refused by itself."""
    report, before, after = _apart(_a_place_without_room_and_another(tmp_path))
    ((_m2, first, second, reason),) = report["refused"]
    assert (first, second) == ("wide1", "wide2") and ("no room" in reason or "would move" in reason)
    assert _as_before(before, after, "wide1") and _as_before(before, after, "wide2")
    assert report["pairs_after"] == 1 and [row[1:] for row in report["settled"]] == [["east", "west"]]


def test_a_piece_shorter_than_a_car_stays(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "m": (100, 0, "priority"), "n": (108, -2, "priority"), "b": (200, 0, "priority"),
                          "c": (200, -60, "priority")},
               {"in": ("a", "m", 2, CENTRE), "on": ("m", "b", 2, CENTRE), "piece": ("m", "n", 1, CENTRE), "off": ("n", "c", 1, CENTRE)})
    report, before, after = _apart(_ended(net, {"in": [(0, 0), (99, 0)], "on": [(100.5, 0), (200, 0)], "piece": [(100.5, -2), (106.5, -2)],
                                                "off": [(112, -6), (200, -60)]}))
    assert report["status"] == "no_effect" and [row[3] for row in report["refused"]] == ["a piece shorter than a car"]
    assert all(_as_before(before, after, name) for name in before.edges)


def test_a_piece_beside_a_place_may_be_drawn_elsewhere(tmp_path: Path) -> None:
    """A light, 1.5 m behind it a fork, and a side street that comes in there: netconvert draws the 0.2 m between them 2 m from their place."""
    net = _net(tmp_path, {"a": (0, 0, "priority"), "m": (200, 0, "traffic_light"), "n": (201.5, 0, "priority"), "b": (500, 0, "priority"),
                          "c": (500, -45, "priority"), "s": (200, 120, "priority"), "t": (202, -120, "priority")},
               {"in": ("a", "m", 2, CENTRE), "piece": ("m", "n", 2, CENTRE), "on": ("n", "b", 2, CENTRE), "side": ("s", "m", 1, CENTRE),
                "off": ("n", "c", 2, f'{CENTRE} shape="201.5,0 215,-3.5 400,-3.5 500,-45"'), "late": ("t", "n", 1, CENTRE)})
    report, before, after = _apart(net)
    assert before.length("piece") < 1 and report["m2_before"] > 400 and report["m2_after"] == 0 and report["refused"] == []


def test_the_ends_of_a_long_road_move_no_further_than_the_rest(tmp_path: Path) -> None:
    """Two roads of five lanes lie on each other on the last 25 m of 600: they would have to move 8 m each there."""
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (600, 0, "priority"), "c": (600, 1, "priority"), "d": (0, 150, "priority")},
               {"east": ("a", "b", 5, CENTRE), "west": ("c", "d", 5, f'{CENTRE} shape="600,1 578,1 500,60 0,150"')})
    report, before, after = _apart(net)
    assert report["status"] == "no_effect" and "would move" in report["refused"][0][3]
    assert all(_as_before(before, after, name) for name in before.edges)


def test_a_ramp_moves_as_far_as_it_takes_to_lie_beside_a_wide_road(tmp_path: Path) -> None:
    """The map draws it from the middle of the road that it leaves: five lanes and its own, 9.6 m from middle to middle."""
    net = _net(tmp_path, {"a": (-300, 0, "priority"), "f": (0, 0, "priority"), "b": (400, 0, "priority"), "r": (300, -40, "priority")},
               {"in": ("a", "f", 6, f'{CENTRE} priority="12"'), "main": ("f", "b", 5, f'{CENTRE} priority="12"'),
                "ramp": ("f", "r", 1, f'{CENTRE} priority="5"')})
    report, before, after = _apart(_ended(net, {"in": [(-300, 0), (-3, 0)], "main": [(3, 0), (400, 0)], "ramp": [(3, -0.4), (300, -40)]}))
    assert report["m2_before"] > 100 and report["m2_after"] == 0 and report["refused"] == [] == report["roads_ended_where_clear"]
    assert 6.5 < _lane(before, "ramp")[0][1] - _lane(after, "ramp")[0][1] < 9


@pytest.mark.parametrize(("gap", "along"), [(8, True), (22, False)])
def test_a_road_is_not_taken_along_over_a_long_junction(tmp_path: Path, gap: int, along: bool) -> None:
    """Where a car has room to go over inside the junction, the road before it and its stop line stay."""
    net = _net(tmp_path, {"a": (0, 0, "priority"), "l": (100, 0, "traffic_light"), "b": (300, 0, "priority"), "c": (300, 1.5, "priority"), "d": (112, 1.5, "priority")},
               {"before": ("a", "l", 2, CENTRE), "behind": ("l", "b", 2, CENTRE), "west": ("c", "d", 2, CENTRE)})
    report, before, after = _apart(_ended(net, {"before": [(0, 0), (112 - gap, 0)], "behind": [(112, 0), (300, 0)], "west": [(300, 1.5), (112, 1.5)]}))
    moved = [_lane(before, name)[end][1] - _lane(after, name)[end][1] for name, end in (("before", -1), ("behind", 0))]
    assert report["m2_after"] == 0 and moved[1] > 1 and moved[0] == pytest.approx(moved[1] if along else 0.0, abs=0.1)


@pytest.mark.parametrize(("limit", "value", "reason"), [
    ("_BEND_DEG", -1.0, "would bend"), ("_MOST_M", 0.4, "would move"), ("_LOST_SHARE", -1.0, "would lose")])
def test_a_road_that_would_be_spoilt_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, value: float, reason: str) -> None:
    if limit == "_LOST_SHARE":
        monkeypatch.setattr(surface, "_LOST_M", -1.0)
    monkeypatch.setattr(surface, limit, value)
    report, before, after = _apart(_two_directions(tmp_path))
    assert report["status"] == "no_effect" and reason in report["refused"][0][3]
    assert all(_as_before(before, after, name) for name in before.edges)


@pytest.mark.parametrize("points", [60, 400])  # a full matrix, and one of its few entries
def test_the_places_are_the_cheapest_ones(points: int) -> None:
    """At the lowest cost nothing pulls at any point any more: the price of its place and its bending and the gaps that push are in balance."""
    chance = np.random.default_rng(3)
    for _case in range(5):
        bends = scipy.sparse.diags([1.0, -2.0, 1.0], [0, 1, 2], shape=(points - 2, points))
        near = chance.integers(0, points - 6, size=3 * points)
        gaps = scipy.sparse.csr_matrix((np.tile([1.0, -0.6, -0.4], len(near)), (np.repeat(np.arange(len(near)), 3), np.column_stack([near, near + 4, near + 5]).ravel())),
                                       shape=(len(near), points))
        rows = scipy.sparse.vstack([scipy.sparse.identity(points), bends, gaps]).tocsr()
        firm, goal = 2 * points - 2, np.concatenate([np.zeros(2 * points - 2), chance.normal(-1.0, 1.0, len(near))])
        price = np.concatenate([np.ones(points), np.full(points - 2, 1000.0), np.full(len(near), surface._STIFF)])
        places = surface._cheapest(rows, price, goal, firm, np.zeros(points))
        misses = goal - rows @ places
        misses[firm:] = np.maximum(misses[firm:], 0.0)  # a gap that is wide enough does not pull
        assert np.abs(rows.T @ (price * misses)).max() < 0.01 * np.abs(price * misses).max() and np.abs(places).max() > 0.5


def test_gaps_that_stay_too_narrow_count_as_no_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(surface, "_STIFF", 1.0)  # too weak to push a road aside
    report, before, after = _apart(_two_directions(tmp_path))
    assert report["status"] == "no_effect" and "no room beside" in report["refused"][0][3]
    assert all(_as_before(before, after, name) for name in before.edges)


def test_a_road_that_netconvert_draws_elsewhere_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(surface, "_misdrawn", lambda plan, name, _after: {plan.nodes(name)[0]: "netconvert ends it 9 m from its place"})
    report, before, after = _apart(_two_directions(tmp_path))
    assert report["status"] == "no_effect" and "netconvert ends it" in report["refused"][0][3]
    assert all(_as_before(before, after, name) for name in before.edges)


def test_without_a_drawing_the_network_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _two_directions(tmp_path)
    monkeypatch.setattr(Net, "convert", lambda _self: None)
    report, before, after = _apart(net)
    assert report["status"] == "blocked" and report["reason"] == "netconvert_could_not_draw_the_roads"
    assert all(_as_before(before, after, name) for name in before.edges)


def test_a_drawing_that_changes_a_link_is_not_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net, drawn = _merge(tmp_path, 2, 2, 2), Net.convert

    def without_a_link(self: Net) -> ET.ElementTree | None:
        tree = drawn(self)
        assert tree is not None
        tree.getroot().remove(next(link for link in tree.getroot().findall("connection") if link.get("from") == "ramp"))
        return tree

    monkeypatch.setattr(Net, "convert", without_a_link)
    report, _before, _after = _apart(net)
    assert report["status"] == "blocked" and report["reason"] == "a_link_between_two_roads_changed"
