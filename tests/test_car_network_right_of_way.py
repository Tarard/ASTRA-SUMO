"""Two ways that cross know each other, on small networks built by netconvert."""

from __future__ import annotations

from collections import defaultdict
import itertools
import math
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.car_network import right_of_way
from astra_sumo.core.car_network.model import Net, Roads
from astra_sumo.core.car_network.right_of_way import _unseen, _waits_for, _ways, _yields_to, let_crossing_ways_yield
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")


def _wide_junction(tmp_path: Path, *, light: bool = False, apart_m: float = 9.0) -> Net:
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
        f'<edge id="{sign}{name}" from="{start}" to="{end}" numLanes="1" speed="13.89" disallow="pedestrian"/>'
        for name, row in roads.items() for sign, (start, end) in (("", row), ("-", row[::-1]))) + "</edges>")
    net = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "--no-turnarounds", "true", "-o", str(net)])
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
