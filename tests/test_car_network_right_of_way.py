"""Two ways that cross know each other, and who waits inside a junction stands in nobody's way, on small networks built by netconvert."""

from __future__ import annotations

from collections import defaultdict
import itertools
import math
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import shapely

from astra_sumo.core.car_network import right_of_way
from astra_sumo.core.car_network.drawing import _parts_inside, write_ways
from astra_sumo.core.car_network.model import Net, Roads, attributes_of_links
from astra_sumo.core.car_network.right_of_way import _rings, _unseen, _waits_for, _ways, _yields_to, let_crossing_ways_yield
from astra_sumo.core.car_network.waiting import CAR_WIDTH_M, CLEAR_M, _cars_on, _driven_over, _with_its_lanes, clear_the_waiting_places
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")


def _wide_junction(tmp_path: Path, *, light: bool = False, apart_m: float = 9.0, links: str = "", lanes: dict[str, int] | None = None) -> Net:
    """Two nodes on a slant, ``apart_m`` to the east and to the south of each other, joined to one junction. The roads to the west and to the
    north-east end at one, those to the east and to the south at the other: they do not stand in a ring round the middle."""
    def far(x: float, y: float, degrees: float) -> tuple[float, float]:
        return x + 200 * math.cos(math.radians(degrees)), y + 200 * math.sin(math.radians(degrees))

    kind = "traffic_light" if light else "priority"
    nodes = {"p": (0.0, 0.0), "q": (apart_m, -apart_m)}
    nodes |= {"w": far(*nodes["p"], 180), "n": far(*nodes["p"], 38), "e": far(*nodes["q"], -8), "s": far(*nodes["q"], -98)}
    roads = {"west": ("w", "p"), "mid": ("p", "q"), "east": ("q", "e"), "north": ("n", "p"), "south": ("s", "q")}
    (tmp_path / "in.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{x:.2f}" y="{y:.2f}" type="{kind if name in "pq" else "priority"}"/>' for name, (x, y) in nodes.items())
        + '<join nodes="p q"/></nodes>')
    (tmp_path / "in.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{sign}{name}" from="{start}" to="{end}" numLanes="{(lanes or {}).get(sign + name, 1)}" speed="13.89" disallow="pedestrian"/>'
        for name, row in roads.items() for sign, (start, end) in (("", row), ("-", row[::-1]))) + "</edges>")
    (tmp_path / "in.con.xml").write_text(f"<connections>{links}</connections>")
    net = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "-x", str(tmp_path / "in.con.xml"),
                        "--no-turnarounds", "true", "-o", str(net)])
    assert done.returncode == 0, done.stderr
    return Net(net, tmp_path / "work.net.xml", 60.0)


def _pairs(net: Net) -> set[frozenset[tuple[str, str]]]:
    return {frozenset((one.roads, other.roads)) for one, other in _unseen(_ways(net.root), _yields_to(net.root))}


@pytest.mark.parametrize("light", [False, True])
@pytest.mark.parametrize("apart_m", [4.5, 7.0, 9.0])
def test_no_two_ways_cross_without_a_word(tmp_path: Path, light: bool, apart_m: float) -> None:
    net = _wide_junction(tmp_path, light=light, apart_m=apart_m)
    before = Roads(net.root)
    assert _pairs(net)
    report = let_crossing_ways_yield(net)
    after = Roads(net.root)
    assert report["status"] == "measured" and report["pairs_left"] == 0 and not _pairs(net)
    assert after.links == before.links and after.lit == before.lit
    net.take(net.convert())  # and netconvert keeps it
    assert not _pairs(net)


def test_ways_that_do_not_meet_are_drawn_apart_and_yield_no_more_than_before(tmp_path: Path) -> None:
    """The two directions of one street round a bend: only their curves cross."""
    net = _wide_junction(tmp_path, apart_m=4.5)
    assert _pairs(net) == {frozenset((("-east", "-north"), ("north", "east")))}
    report = let_crossing_ways_yield(net)
    assert report["ways_drawn_apart"] >= 1 and report["told_who_yields"] == 0 and net.root.find("prohibition") is None


def test_where_no_curve_helps_one_of_the_two_yields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(right_of_way, "_drawn_apart", lambda *_: {})
    net = _wide_junction(tmp_path, light=True)
    pairs = _pairs(net)
    report = let_crossing_ways_yield(net)
    told = {frozenset(tuple(row.get(side).split("->")) for side in ("prohibitor", "prohibited")) for row in net.root.findall("prohibition")}
    assert report["ways_drawn_apart"] == 0 and told == pairs and not _pairs(net)
    turns = {way.roads: way.turn for way in _ways(net.root)}
    for row in net.root.findall("prohibition"):  # who turns left at a light lets the others go
        first, second = (turns[tuple(row.get(side).split("->"))] for side in ("prohibitor", "prohibited"))
        assert not (first in "lL" and second in "srR")


def test_no_ways_wait_for_each_other_in_a_ring() -> None:
    a, b, c = (("a", "x"), ("b", "y"), ("c", "z"))
    waits = defaultdict(set, {b: {a}, c: {b}})
    assert _waits_for(waits, c, a) and not _waits_for(waits, a, c)
    ways = {name: right_of_way._Way((name, 0, name.upper(), 0), "j", number, "s", "M", []) for number, name in enumerate("abc")}
    roads = type("", (), {"lights": set(), "left_hand": False, "edges": {name: ET.Element("edge", priority="1", shape=shape) for name, shape in (
        ("a", "0,9 0,0"), ("b", "-8,-5 0,0"), ("c", "8,-5 0,0"))}})()
    told = right_of_way._who_yields(roads, list(ways.values()), {"j": {}}, list(itertools.combinations(ways.values(), 2)))
    first_of = defaultdict(set)
    for first, second in told:
        first_of[second[0]].add(first[0])
    assert len(told) == 3 and sorted(len(first_of[name]) for name in "abc") == [0, 1, 2]  # from the right each: b before a, c before b, a before c


@pytest.mark.parametrize("left_hand", [False, True])
def test_where_the_main_road_bends_no_cars_wait_for_each_other_in_a_ring(tmp_path: Path, left_hand: bool) -> None:
    """A plain crossing of four streets, and the main road comes from the north and leaves to the east. By netconvert's table the left turns from the
    north and the cars that go straight on from the south and from the east wait for one another: nobody drives any more."""
    for kind, text in {
            "nod": "<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}" type="priority"/>' for n, x, y in (
                ("c", 0, 0), ("n", 0, 200), ("e", 200, 0), ("s", 0, -200), ("w", -200, 0))) + "</nodes>",
            "edg": "<edges>" + "".join(f'<edge id="{sign}{n}" from="{a}" to="{b}" numLanes="1" speed="13.89" priority="{10 if n in "ne" else 3}"/>'
                                       for n in "nesw" for sign, a, b in (("in", n, "c"), ("out", "c", n))) + "</edges>"}.items():
        (tmp_path / f"in.{kind}.xml").write_text(text)
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "--no-turnarounds", "true",
                        *(["--lefthand", "true"] if left_hand else []), "-o", str(tmp_path / "in.net.xml")])
    assert done.returncode == 0, done.stderr
    net = Net(tmp_path / "in.net.xml", tmp_path / "work.net.xml", 60.0)
    links, was = Roads(net.root).links, _yields_to(net.root)["c"]
    assert _rings(was)
    report = let_crossing_ways_yield(net)
    assert (report["status"], report["junctions_with_a_ring"], report["rings_left"]) == ("measured", 1, 0) and Roads(net.root).links == links
    for _later in range(2):  # and netconvert keeps it
        now = _yields_to(net.root)["c"]
        assert not _rings(now)
        # Who knew of each other does so still: one of the two yields.
        assert all(other in now[way] or way in now[other] for way, others in was.items() for other in others)
        net.take(net.convert())


def test_rings_are_groups_in_which_each_waits_for_every_other() -> None:
    assert _rings({1: {2}, 2: {3}, 3: {1, 4}, 4: {5}, 5: set(), 6: {7}, 7: {6}, 8: {1}}) == [{1, 2, 3}, {6, 7}]
    assert _rings({1: {2, 3}, 2: {3}, 3: set()}) == []


def _room_beside_waiting_cars(net: Net, column: str = "response") -> float:
    """Metres between a car that waits inside a junction and the cars that it lets go first, or all that it meets (``foes``); the least of all."""
    parts, yields, ways, roads = _parts_inside(net.root), _yields_to(net.root, column), _ways(net.root), Roads(net.root)
    least = math.inf
    for way in (way for way in ways if len(parts[way.link]) > 1):
        place = shapely.LineString(parts[way.link][0]).length
        (car,) = _cars_on(way.line, np.array([place]))
        for other in ways:
            if other.node == way.node and other.index in yields[way.node][way.index] and other.link[0] != way.link[0]:
                least = min(least, car.distance(_driven_over(_with_its_lanes(roads, other))))
    return least


@pytest.mark.parametrize("apart_m", [3.0, 7.0, 12.0])
def test_who_waits_inside_a_junction_stands_in_nobodys_way(tmp_path: Path, apart_m: float) -> None:
    net = _wide_junction(tmp_path, light=True, apart_m=apart_m)
    let_crossing_ways_yield(net)
    before = Roads(net.root)
    assert _room_beside_waiting_cars(net) == 0.0
    report = clear_the_waiting_places(net)
    after = Roads(net.root)
    assert report["status"] == "measured" and _room_beside_waiting_cars(net) >= CLEAR_M - 0.05
    assert after.links == before.links and after.lit == before.lit and not _pairs(net)
    net.take(net.convert())  # and netconvert keeps it
    assert _room_beside_waiting_cars(net) >= CLEAR_M - 0.05


def test_who_waits_inside_stands_clear_of_those_too_that_have_to_let_it_go(tmp_path: Path) -> None:
    """While it stands they drive on."""
    net = _wide_junction(tmp_path, apart_m=4.5)
    assert _room_beside_waiting_cars(net) > CLEAR_M > 0.0 == _room_beside_waiting_cars(net, "foes")
    clear_the_waiting_places(net)
    assert _room_beside_waiting_cars(net, "foes") >= CLEAR_M - 0.05


def test_who_waits_inside_stands_on_no_lane_that_others_leave_by(tmp_path: Path) -> None:
    """The road to the west begins in the middle of the junction, beside the place where the cars from the south wait to turn into it."""
    net = _wide_junction(tmp_path, light=True, apart_m=12.0)
    let_crossing_ways_yield(net)
    (lane,) = next(edge for edge in net.root.iter("edge") if edge.get("id") == "-west").findall("lane")
    (way,) = (way for way in _ways(net.root) if way.roads == ("-east", "-west"))
    line = _with_its_lanes(Roads(net.root), way)
    behind = shapely.LineString([tuple(map(float, point.split(","))) for point in lane.get("shape", "").split()]).interpolate(9.0)
    assert shapely.LineString(line).distance(behind) < 0.01 and _driven_over(line).contains(behind) and not _driven_over(way.line).contains(behind)
    assert shapely.LineString(line).length == pytest.approx(shapely.LineString(way.line).length + 20, abs=0.5)


def test_a_car_is_straight_and_cuts_the_corner() -> None:
    """Round a quarter of a circle of 8 m: the middle of a car of 5 m runs 0.4 m inside the way of its ends."""
    bend = [(8 * math.sin(math.radians(a)), 8 - 8 * math.cos(math.radians(a))) for a in range(0, 91, 3)]
    ground = _driven_over(bend)
    inner = [8 - math.dist((0, 8), (x, y)) for x, y in shapely.get_coordinates(ground) if 2 < x < 7 and y < 6]
    assert max(inner) == pytest.approx(CAR_WIDTH_M / 2 + 0.4, abs=0.1)


def test_of_two_lanes_that_lead_into_one_only_one_waits_inside_the_junction(tmp_path: Path) -> None:
    links = [("north", 0, "east", 0), ("north", 1, "east", 0)]
    net = _wide_junction(tmp_path, light=True, apart_m=12.0, lanes={"north": 2}, links="".join(
        f'<connection from="{start}" to="{end}" fromLane="{a}" toLane="{b}"/>' for start, a, end, b in links))
    let_crossing_ways_yield(net)
    assert [len(_parts_inside(net.root)[link]) for link in links] == [2, 2]
    clear_the_waiting_places(net)
    assert sorted(len(_parts_inside(net.root)[link]) for link in links) == [1, 2]


def test_a_waiting_place_that_is_clear_stays(tmp_path: Path) -> None:
    net = _wide_junction(tmp_path, apart_m=4.5)
    assert clear_the_waiting_places(net)["status"] == "measured"
    was = ET.tostring(net.root)
    assert any(len(parts) > 1 for parts in _parts_inside(net.root).values())
    assert clear_the_waiting_places(net)["status"] == "no_effect" and ET.tostring(net.root) == was


def test_a_link_that_is_written_anew_keeps_what_it_has_of_its_own(tmp_path: Path) -> None:
    link = ("north", 0, "east", 0)
    net = _wide_junction(tmp_path, light=True, links='<connection from="north" to="east" fromLane="0" toLane="0" speed="4.17" allow="bus passenger"/>')
    line = next(way.line for way in _ways(net.root) if way.link == link)
    drawn, left, reason = write_ways(net, {link: [line[0], *line[2:-2], line[-1]]})
    assert (len(drawn) + len(left), reason) == (1, "")
    let_crossing_ways_yield(net)
    clear_the_waiting_places(net)
    own = attributes_of_links(net.root)[link]
    assert own["speed"] == "4.17" and Roads(net.root).links[link] == {"bus", "passenger"}
