"""Two ways that cross know each other, and two that do not meet are not drawn across each other.

netconvert reckons from the order of the roads round a junction which ways meet. In a wide junction that was joined from several nodes the
roads do not stand in a ring, and two ways can cross although that order says they never do. Then nobody yields, both have green at the
same time, and cars drive through each other without a word of SUMO. In the plain import of three cities (January 2027) this happens at
105 junctions, 4 of them with a light.

Here the ways are compared as they are drawn, with the last ``LANES_M`` of the lane before and the first of the lane behind: a curve may lead
round behind the stop line of another road, over the cars that wait there. Two meet when they cross, or lie on each other for longer than a
car is wide. Of two that meet and that the right-of-way table knows nothing of

- one or both get another curve, with less swing or more, or led round to one side, when they are then clear of each other: the order of the roads
  was right, and only a curve swung out;
- else they are told who yields (``prohibition`` in the net file; netconvert keeps it in every later run): at a light the one that turns
  left, then the one that turns right, then the road with the lower priority; without a light the way that has to yield to others
  already, then the road with the lower priority, then the one that turns; else the one that comes from the left. No three ways wait for
  each other in a ring: the order is turned round where it would close one.

**Ways that need not meet are drawn apart, also where one yields.** SUMO reckons with one place where two ways meet. Where they cross twice, or
lie on each other without crossing, as the two directions of a street round a double bend, the one that yields goes when the other is through
the first place, and their cars drive into each other at the second. Of the 172 pairs of turns of the three cities that had been told who
yields the cars of 53 did so, 627 times in 20 minutes with 300 cars an hour on each turn; now of 11, 33 times. All ways of a junction are
weighed together (``_cost``): the metres on which two cars would touch, more for ways that need not meet, and most where nobody yields.

**A slip road gives way at its end.** It passes beside a junction with a light and comes into the exit behind it. netconvert lets the road go
first that it ranks higher or that bends less, and at 9 of 37 such ends in Hamburg, Zurich and Ingolstadt (January 2027) that was the slip
road: the cars that leave the junction would stop for it, and stand back into the junction. Where the exit has a lane more for the slip road
nobody gives way.

**No ring of ways that wait for each other.** netconvert writes such rings itself where the main road bends at a junction without a light: from
the north to the east waits for from the south to the west, that one for from the east to the west, and that one for the first. Three cars then stand at
their stop lines for good, and everybody behind them; SUMO 1.27.1 does not solve it (Zurich 3 such junctions, Ingolstadt 20, January 2027: 12 of
them came to a stand in 20 minutes of traffic). The ways of a ring get one order, the one above. Where everybody yields to the right SUMO solves
rings by itself.
"""
from __future__ import annotations

import itertools
import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Any, NamedTuple

import numpy as np
import shapely
from shapely.ops import substring

from .drawing import _sharpest_corner, curve_between, write_ways
from .model import EXAMPLES, LANE_WIDTH_M, Link, Net, Point, Roads, direction_of, line_of, other_direction, points_of
from .street_map import CAR

LANES_M = 15.0  # of the lanes before and behind a junction: a curve may lead over those of another road, and a car that waits there
NEAR_M = 1.2  # two cars whose middles pass closer than this touch (1.8 m wide; a drawn line is not exact to the decimetre)
OVER_M = 2.5  # and do so over this length: at a right angle they are that near for twice NEAR_M anyway
SLIP_M = 150.0  # no slip road round a corner is longer
_TURNS = {"s": 0, "r": 1, "R": 1, "l": 2, "L": 2, "t": 3}
GRAZE_M = 1.6  # the same where one yields: without a crossing SUMO does not see that they meet
TOUCH_M = 2.0  # closer than this two cars that pass each other may touch: 1.8 m, and a little for the corners of a long body in a bend
# Curves as in drawing.curve_between: how far they go on straight, and how far their middle is led round to the side. netconvert comes near to 0.5.
_TRIES = tuple(itertools.product((0.5, 0.3, 0.1), (0.0, 0.8, -0.8, 1.6, -1.6, 2.5, -2.5, 3.6, -3.6)))
# In metres on which two cars would touch. Where one yields and the ways cross once SUMO keeps the cars apart by itself.
_UNSEEN_COST, _NEEDLESS_COST, _STANDS_COST, _BESIDE_COST, _KNOWN_COST, _NEVER_COST = 100.0, 20.0, 3.0, 5.0, 0.3, 1e6
_FIRST_M = 6.0  # before its stop line stands the first car
_TOGETHER_M = 4.0  # of the ways out of one lane, or into one
# netconvert 1.27.1 cuts a curve where it crosses the line across the lane at its beginning or its end: at 37 of 37 curves that did within 4.4 m of
# the lane, at none of 25 that did from 4.8 m on. The way then ends in the middle of the junction.
_ACROSS_M = 4.8
_ARM_COST, _ASIDE_COST, _CORNER_COST = 4.0, 0.6, 0.05
_CORNER_DEG = 35.0
_GAIN = 0.5
_SWEEPS = 5
_REDRAWN = 4
_ROUNDS = 8

Turn = tuple[str, str]  # from one road into another


class _Way(NamedTuple):
    link: Link
    node: str
    index: int  # in the right-of-way table of its junction
    turn: str
    state: str  # of the link: M has priority
    line: list[Point]
    ahead: list[Point] = []  # the last metres of the lane that leads to it, up to the stop line
    behind: list[Point] = []  # the first metres of the lane that it leads to

    @property
    def roads(self) -> Turn:
        return self.link[0], self.link[2]

    @property
    def whole(self) -> list[Point]:
        """The way from lane to lane."""
        return _joined(self.ahead, self.line, self.behind)


def _joined(*parts: list[Point]) -> list[Point]:
    points = list(itertools.chain.from_iterable(parts))
    return [point for number, point in enumerate(points) if not number or math.dist(point, points[number - 1]) > 0.01]


def _ways(root: ET.Element) -> list[_Way]:
    """The links between two roads that are drawn inside a junction."""
    inside = {lane.get("id", ""): points_of(lane.get("shape", "")) for edge in root.findall("edge") for lane in edge.findall("lane")}
    links = root.findall("connection")
    onward = {f"{link.get('from')}_{link.get('fromLane')}": link.get("via") for link in links if link.get("from", "").startswith(":")}
    ways = []
    for link in links:
        via = link.get("via")
        if not via or link.get("from", "").startswith(":"):
            continue
        node, first, lane = via[1:].rsplit("_", 2)
        line: list[Point] = []
        while via:
            line += [point for point in inside.get(via, ()) if not line or point != line[-1]]
            via = onward.get(via)
        if len(line) > 1:
            start, a, end, b = link.get("from", ""), int(link.get("fromLane", "0")), link.get("to", ""), int(link.get("toLane", "0"))
            before, behind = (shapely.LineString(inside[lane_id]) for lane_id in (f"{start}_{a}", f"{end}_{b}"))
            ways.append(_Way((start, a, end, b), node, int(first) + int(lane), link.get("dir", "s"), link.get("state", "M"), line, [
                (x, y) for x, y in substring(before, max(before.length - LANES_M, 0.0), before.length).coords], [
                (x, y) for x, y in substring(behind, 0.0, LANES_M).coords]))
    return ways


def _yields_to(root: ET.Element, column: str = "response") -> dict[str, dict[int, set[int]]]:
    """Of every junction: way to the ways it yields to, or to all that it meets (``foes``), by their number in the table."""
    return {junction.get("id", ""): {int(row.get("index", "0")): {number for number, bit in enumerate(reversed(row.get(column, ""))) if bit == "1"}
                                     for row in junction.findall("request")} for junction in root.findall("junction") if junction.get("type") != "internal"}


def _meet(one: Any, other: Any) -> Any:
    """Whether two lines cross or lie on each other, for each pair of two arrays."""
    return shapely.crosses(one, other) | (shapely.length(shapely.intersection(one, shapely.buffer(other, NEAR_M))) >= OVER_M)


def _unseen(ways: list[_Way], yields: dict[str, dict[int, set[int]]]) -> list[tuple[_Way, _Way]]:
    """Two ways of two roads that meet, and neither yields."""
    if not ways:
        return []
    lines = np.array([shapely.LineString(way.whole) for way in ways])
    first, second = shapely.STRtree(lines).query(lines, predicate="dwithin", distance=NEAR_M)
    pairs = np.array([(a, b) for a, b in zip(first.tolist(), second.tolist()) if a < b and ways[a].node == ways[b].node
                      and ways[a].link[0] != ways[b].link[0] and not _known(yields, ways[a], ways[b])], dtype=int).reshape(-1, 2)
    return [(ways[a], ways[b]) for a, b in pairs[_meet(lines[pairs[:, 0]], lines[pairs[:, 1]])].tolist()]


def _needless(ways: list[_Way], yields: dict[str, dict[int, set[int]]]) -> list[tuple[_Way, _Way]]:
    """Two ways of two roads that know of each other but need not meet: they cross twice, or lie on each other without crossing. SUMO reckons with one place
    where two ways meet, and their cars drive into each other at the other one."""
    if not ways:
        return []
    lines = np.array([shapely.LineString(way.whole) for way in ways])
    first, second = shapely.STRtree(lines).query(lines, predicate="dwithin", distance=GRAZE_M)
    pairs = [(a, b) for a, b in zip(first.tolist(), second.tolist()) if a < b and ways[a].node == ways[b].node and ways[a].link[0] != ways[b].link[0]
             and ways[a].link[2:] != ways[b].link[2:] and _known(yields, ways[a], ways[b])]
    found = []
    for a, b in pairs:
        both = lines[a].intersection(lines[b])
        crossed = 0 if both.is_empty else shapely.get_num_geometries(both)
        if crossed > 1 or (not crossed and lines[a].intersection(lines[b].buffer(GRAZE_M)).length >= OVER_M):
            found.append((ways[a], ways[b]))
    return found


def _known(yields: dict[str, dict[int, set[int]]], one: _Way, other: _Way) -> bool:
    table = yields.get(one.node, {})
    return other.index in table.get(one.index, ()) or one.index in table.get(other.index, ())


class _Lines(NamedTuple):
    """Lines that a way has or could have; where another car would touch one on them, or drive into it; where the first car stands before the line; and
    the lines without the metres that a way has in common with others out of its lane, or into the lane behind."""

    lines: Any
    touch: Any
    near: Any
    first: Any
    parted: Any
    alone: Any


def _lines(rows: list[list[Point]], ahead: list[Point], behind: list[Point]) -> _Lines:
    lines = np.array([shapely.LineString(row) for row in rows])
    before, after = (shapely.LineString(lane_part).length + _TOGETHER_M for lane_part in (ahead, behind))
    metres = np.maximum(shapely.length(lines), before + after + 1.0)
    parted = np.array([substring(line, before, line.length) for line in lines])
    alone = np.array([substring(line, 0.0, max(length - after, 0.5)) for line, length in zip(lines, metres)])
    lane = shapely.LineString(ahead)
    first = substring(lane, max(lane.length - _FIRST_M, 0.0), lane.length).buffer(TOUCH_M, cap_style="flat")
    return _Lines(lines, *(shapely.buffer(lines, metres, quad_segs=2) for metres in (TOUCH_M, NEAR_M)), first, parted, alone)


def _across(lane: list[Point], left: int, right: int) -> Any:
    """The line across a road at the first point of a lane, with so many lanes to the left and to the right of it as it is looked along from there."""
    at, towards = lane[0], lane[-1] if len(lane) < 2 else lane[1]
    metres = math.dist(at, towards) or 1.0
    x, y = ((b - a) / metres for a, b in zip(at, towards))
    far, near = (_ACROSS_M + LANE_WIDTH_M * lanes for lanes in (left, right))
    return shapely.LineString([(at[0] - far * y, at[1] + far * x), (at[0] + near * y, at[1] - near * x)])


class _Curves:
    """The ways of one turn, and the other curves that they could have."""

    def __init__(self, roads: Roads, ways: list[_Way], never: set[int]) -> None:
        self.ways, wholes = ways, []
        self.curves: list[list[list[Point]]] = [[way.line for way in ways], *([curve_between(roads, way.link, arm, aside) for way in ways]
                                                                               for arm, aside in _TRIES)]
        refused = np.zeros(len(self.curves), dtype=bool)
        for number, way in enumerate(ways):
            wholes.append([_joined(way.ahead, row[number], way.behind) for row in self.curves])
            before, after = (len(roads.lanes[way.link[at]]) - 1 for at in (0, 2))
            sides = (way.link[1], before - way.link[1]), (after - way.link[3], way.link[3])  # counted from the kerb; the first is looked along backwards
            stop, begin = (_across(lane, *(side[::-1] if roads.left_hand else side)) for lane, side in zip((way.ahead[::-1], way.behind), sides))
            refused[1:] |= [shapely.LineString(row[number][1:]).intersects(stop) or shapely.LineString(row[number][:-1]).intersects(begin)
                            for row in self.curves[1:]]
        refused[list(never)] = True
        self.lines = [_lines(rows, way.ahead, way.behind) for way, rows in zip(ways, wholes)]
        corners = np.array([max(_sharpest_corner(rows[at]) for rows in wholes) for at in range(len(self.curves))])
        self.cost = np.array([0.0, *(_ARM_COST * abs(arm - 0.5) + _ASIDE_COST * abs(aside) for arm, aside in _TRIES)])  # nothing as it is drawn
        self.cost += _CORNER_COST * np.maximum(corners - max(corners[0], _CORNER_DEG), 0.0) + np.where(refused, _NEVER_COST, 0.0)


def _cost(one: _Lines, other: _Lines, known: bool, one_road: bool) -> Any:
    """How bad it is, for every line of one way with every line of another, that the two lie as they do: metres on which two cars would touch; more where
    they cross twice, or lie on each other without crossing, for then they need not meet at all, and much more where nobody yields."""
    rows, others = np.nonzero(shapely.dwithin(one.lines[:, None], other.lines[None, :], TOUCH_M))
    cost = np.zeros((len(one.lines), len(other.lines)))
    if not len(rows):
        return cost
    if not one_road:  # over the car that stands at the stop line of the other
        over, under = (shapely.length(shapely.intersection(lines, first)) for lines, first in ((one.lines, other.first), (other.lines, one.first)))
        cost += _STANDS_COST * (over[:, None] + under[None, :])
    mine = one.lines[rows]
    both = shapely.intersection(mine, other.lines[others])
    crossed = np.where(shapely.is_empty(both), 0, shapely.get_num_geometries(both))
    if one_road:
        cost[rows, others] = np.where(crossed > 0, _UNSEEN_COST, 0.0)
        return cost
    touch = shapely.length(shapely.intersection(mine, other.touch[others]))
    close = np.zeros(len(rows), dtype=bool)
    beside = np.nonzero((crossed == 0) & (touch >= OVER_M))[0]
    close[beside] = shapely.length(shapely.intersection(mine[beside], other.near[others[beside]])) >= OVER_M
    cost[rows, others] += touch * np.where(crossed == 1, _KNOWN_COST if known else 1.0, _BESIDE_COST) + _NEEDLESS_COST * ((crossed > 1) | close)
    if not known:
        cost[rows, others] += _UNSEEN_COST * ((crossed > 0) | close)
    return cost


def _drawn_apart(roads: Roads, ways: list[_Way], yields: dict[str, dict[int, set[int]]], unseen: list[tuple[_Way, _Way]],
                 never: dict[Turn, set[int]] | None = None) -> tuple[dict[Link, list[Point]], dict[Turn, int]]:
    """Other curves for the ways of two turns that meet and do not know of it, so that they are clear of each other; and where they have to cross, once
    and on as few metres as can be, for SUMO reckons with one place where two ways meet. The other ways of the junction count as well. ``never``:
    curves that a turn may not get. Returns the curves, and the number of the one that each turn got."""
    at: dict[str, dict[Turn, list[_Way]]] = defaultdict(lambda: defaultdict(list))
    for way in ways:
        at[way.node][way.roads].append(way)
    pairs: dict[str, set[tuple[Turn, Turn]]] = defaultdict(set)
    for one, other in unseen:
        pairs[one.node].add((min(one.roads, other.roads), max(one.roads, other.roads)))
    found: dict[Link, list[Point]] = {}
    taken: dict[Turn, int] = {}
    for node, turns in sorted(pairs.items()):
        free = {turn: _Curves(roads, at[node][turn], (never or {}).get(turn, set())) for turn in sorted(set(itertools.chain.from_iterable(turns)))}
        fixed = [way for turn, row in at[node].items() if turn not in free for way in row]
        alone = {turn: curves.cost.copy() for turn, curves in free.items()}

        def between(curves: _Curves, others: list[tuple[_Way, _Lines]]) -> Any:
            """The cost of every curve of one turn against every line of others."""
            total = np.zeros((len(curves.cost), 1))
            for (way, mine), (other, those) in itertools.product(zip(curves.ways, curves.lines), others):
                if way.link[:2] == other.link[:2]:  # they part, and do not meet again
                    total = total + _NEEDLESS_COST * shapely.intersects(mine.parted[:, None], those.parted[None, :])
                elif way.link[2:] == other.link[2:]:  # they meet, and not before
                    total = total + _NEEDLESS_COST * shapely.intersects(mine.alone[:, None], those.alone[None, :])
                else:
                    total = total + _cost(mine, those, _known(yields, way, other), way.link[0] == other.link[0])
            return total

        standing = [(way, _lines([way.whole], way.ahead, way.behind)) for way in fixed]
        for turn, curves in free.items():
            alone[turn] += between(curves, standing)[:, 0]
        together = {(one, other): between(free[one], list(zip(free[other].ways, free[other].lines))) + np.zeros((1, len(free[other].cost)))
                    for one, other in itertools.combinations(sorted(free), 2)}
        together |= {(other, one): cost.T for (one, other), cost in together.items()}
        now = dict.fromkeys(free, 0)
        for _sweep in range(_SWEEPS):
            was = dict(now)
            for one, other in sorted(turns):
                rest = {turn: alone[turn] + sum(together[turn, third][:, now[third]] for third in free if third not in (one, other))
                        for turn in (one, other)}
                cost = rest[one][:, None] + rest[other][None, :] + together[one, other]
                best = np.unravel_index(int(np.argmin(cost)), cost.shape)
                if cost[best] < cost[now[one], now[other]] - _GAIN:
                    now[one], now[other] = int(best[0]), int(best[1])
            if now == was:
                break
        taken |= {turn: number for turn, number in now.items() if number}
        found |= {way.link: curve for turn, number in now.items() if number for way, curve in zip(free[turn].ways, free[turn].curves[number])}
    return found, taken


def _rank(roads: Roads, way: _Way) -> tuple[int, ...]:
    """Who goes first: the lower."""
    turn = _TURNS.get(way.turn, 0)
    turn = {1: 2, 2: 1}.get(turn, turn) if roads.left_hand else turn
    priority = -int(roads.edges[way.link[0]].get("priority", "-1"))
    return (turn, priority) if way.node in roads.lights else (way.state != "M", priority, turn)


def _from_the_right(roads: Roads, way: _Way, other: _Way) -> bool:
    """Whether a road comes from the right of the other, as its driver sees it."""
    mine, his = (direction_of(line_of(roads, name), True) for name in (way.link[0], other.link[0]))
    return ((mine - his) % 360.0 < 180.0) != roads.left_hand


def _waits_for(waits: dict[Turn, set[Turn]], way: Turn, other: Turn) -> bool:
    """Whether ``way`` waits for ``other``, or for one that does."""
    seen, stack = {way}, [way]
    while stack:
        for following in waits.get(stack.pop(), ()):
            if following == other:
                return True
            if following not in seen:
                seen.add(following)
                stack.append(following)
    return False


def _who_yields(roads: Roads, ways: list[_Way], yields: dict[str, dict[int, set[int]]], unseen: list[tuple[_Way, _Way]]) -> list[tuple[Turn, Turn]]:
    """For every two ways that meet unseen: the one that goes first, and the one that yields."""
    turns = {(way.node, way.index): way.roads for way in ways}
    waits: dict[str, dict[Turn, set[Turn]]] = defaultdict(lambda: defaultdict(set))
    for node in {one.node for one, _other in unseen}:
        for index, others in yields[node].items():
            if (node, index) in turns:
                waits[node][turns[node, index]] |= {turns[node, number] for number in others if (node, number) in turns}
    told: dict[tuple[Turn, Turn], None] = {}
    for one, other in sorted(unseen):
        ranks = _rank(roads, one), _rank(roads, other)
        one_first = ranks[0] < ranks[1] or (ranks[0] == ranks[1] and _from_the_right(roads, one, other))
        first, second = (one.roads, other.roads) if one_first else (other.roads, one.roads)
        if (first, second) in told or (second, first) in told:
            continue
        if _waits_for(waits[one.node], first, second) and not _waits_for(waits[one.node], second, first):
            first, second = second, first
        told[first, second] = None
        waits[one.node][second].add(first)
    return list(told)


def _rings(waits: dict[int, set[int]]) -> list[set[int]]:
    """Groups of ways in which each waits for every other one, directly or over others."""
    reach: dict[int, set[int]] = {}
    for way in waits:
        seen, stack = set(), [way]
        while stack:
            new = waits.get(stack.pop(), set()) - seen
            seen |= new
            stack += new
        reach[way] = seen
    return [set(ring) for ring in dict.fromkeys(frozenset(other for other in reach[way] if way in reach.get(other, ())) for way in waits if way in reach[way])]


def _in_one_order(roads: Roads, ways: list[_Way], yields: dict[str, dict[int, set[int]]]) -> list[tuple[Turn, Turn]]:
    """For every two ways of a ring that stand against the order of ``_rank``: the one that goes first now, and the one that yields."""
    lights = roads.lights | {junction.get("id", "") for junction in roads.junctions if junction.get("type") != "priority"}
    at: dict[str, dict[int, _Way]] = defaultdict(dict)
    for way in ways:
        if CAR in roads.links[way.link] and way.node not in lights:
            at[way.node][way.index] = way
    told: dict[tuple[Turn, Turn], None] = {}
    for node, here in sorted(at.items()):
        for ring in _rings({index: yields[node].get(index, set()) & here.keys() for index in here}):
            first: dict[Turn, tuple[int, ...]] = {}
            for index in sorted(ring):
                way = here[index]
                first[way.roads] = min(first.get(way.roads, (9,)), (*_rank(roads, way), index))
            told |= dict.fromkeys((here[index].roads, here[other].roads) for index in sorted(ring) for other in sorted(yields[node][index] & ring)
                                  if here[index].roads != here[other].roads and first[here[index].roads] < first[here[other].roads])
    return list(told)


def _slip_roads(roads: Roads, ways: list[_Way], yields: dict[str, dict[int, set[int]]], foes: dict[str, dict[int, set[int]]]) -> list[tuple[Turn, Turn]]:
    """Where a slip road comes into the exit of a junction with a light and goes first: the way of the exit, and its own.

    A slip road is one-way. It runs free from a place to the exit, and from the same place another road leads to the light: three roads round
    one corner."""
    def round_a_corner(name: str, out: str) -> bool:
        place, junction = roads.start(name), roads.start(out)
        return (junction in roads.lights and place not in roads.lights and max(roads.length(name), roads.length(out)) < SLIP_M
                and other_direction(roads, name) is None
                and any(roads.end(other) == junction for before in roads.feeders.get(name, ()) for other in roads.ways.get(before, ())))

    told: dict[tuple[Turn, Turn], None] = {}
    at: dict[str, list[_Way]] = defaultdict(list)
    for way in ways:
        if CAR in roads.links[way.link] and way.node not in roads.lights:
            at[way.node].append(way)
    for node, here in sorted(at.items()):
        for slip, out in itertools.permutations(here, 2):
            if (slip.link[2] == out.link[2] and out.index in foes[node].get(slip.index, ()) and out.index not in yields[node].get(slip.index, ())
                    and round_a_corner(slip.link[0], out.link[0])):
                told[out.roads, slip.roads] = None
    return list(told)


def _tell(net: Net, told: list[tuple[Turn, Turn]]) -> str:
    """Write who goes first and who yields. Returns why it was not done, or ""."""
    roads, patch = Roads(net.root), ET.Element("connections")
    for first, second in told:
        ET.SubElement(patch, "prohibition", prohibitor="->".join(first), prohibited="->".join(second))
    tree = net.convert(patch=patch, patch_option="--connection-files")
    if tree is None:
        return "netconvert_could_not_write_who_yields"
    after = Roads(tree.getroot())
    if after.links != roads.links or after.lit != roads.lit:
        return "a_link_between_two_roads_changed"
    net.take(tree)
    return ""


def let_crossing_ways_yield(net: Net) -> dict[str, Any]:
    """Draw ways apart that do not meet, and write who yields where two meet, where ways wait for each other in a ring, and at the end of a slip
    road. To be called last. Lanes, links and lights stay as they are."""
    roads = Roads(net.root)
    ways, yields = _ways(net.root), _yields_to(net.root)
    slips = _slip_roads(roads, ways, yields, _yields_to(net.root, "foes"))
    if slips and (reason := _tell(net, slips)):
        return {"status": "blocked", "reason": reason, "error": net.error, "slip_roads": len(slips)}
    if slips:
        roads, ways, yields = Roads(net.root), _ways(net.root), _yields_to(net.root)
    unseen, in_a_ring = _unseen(ways, yields), _in_one_order(roads, ways, yields)
    needless = _needless([way for way in ways if CAR in roads.links[way.link]], yields)
    report: dict[str, Any] = {"junctions": len({one.node for one, _other in unseen}),
                              "junctions_with_a_light": len({one.node for one, _other in unseen} & roads.lights), "pairs_of_ways": len(unseen),
                              "pairs_that_need_not_meet": len(needless),
                              "junctions_with_a_ring": len({roads.end(first[0]) for first, _second in in_a_ring}),
                              "slip_roads_that_give_way": [second[0] for _first, second in slips]}
    if not unseen and not needless and not in_a_ring:
        return {"status": "measured" if slips else "no_effect", **report}
    told: list[tuple[Turn, Turn]] = []
    drawn: set[Link] = set()
    never: dict[Turn, set[int]] = defaultdict(set)
    for _round in range(_REDRAWN if unseen or needless else 0):
        found, taken = _drawn_apart(roads, ways, yields, unseen + needless, never)
        curves, not_drawn, reason = write_ways(net, found)
        drawn |= curves.keys()
        report |= {"ways_drawn_apart": len(drawn), "not_drawn": not_drawn[:EXAMPLES], **({"drawing_failed": reason} if reason else {})}
        if not not_drawn:
            break
        for start, _a, end, b, why in not_drawn:  # netconvert draws it otherwise than asked: another curve
            if f"lane {b} of {end} " in why:
                never[start, end].add(taken[start, end])
        ways, yields = _ways(net.root), _yields_to(net.root)
        unseen, needless = _unseen(ways, yields), _needless([way for way in ways if CAR in roads.links[way.link]], yields)
    ordered: list[tuple[Turn, Turn]] = []
    for _round in range(_ROUNDS):  # a row holds for all lanes of two roads: it may close a ring, or take away what two other ways knew of each other
        ways, yields = _ways(net.root), _yields_to(net.root)
        rows = [row for row in _who_yields(roads, ways, yields, _unseen(ways, yields)) if row not in told]
        told += rows
        if not rows:
            rows = _in_one_order(roads, ways, yields)
            ordered += rows
        if not rows:
            break
        if reason := _tell(net, rows):
            return {"status": "blocked", "reason": reason, "error": net.error, **report}
    ways, yields = _ways(net.root), _yields_to(net.root)
    return {"status": "measured", **report, "told_who_yields": len(told), "examples": [[*first, *second] for first, second in told[:EXAMPLES]],
            "told_in_a_ring": [[*first, *second] for first, second in ordered[:EXAMPLES]], "pairs_left": len(_unseen(ways, yields)),
            "need_not_meet_left": [[*one.roads, *other.roads] for one, other in _needless(
                [way for way in ways if CAR in roads.links[way.link]], yields)][:EXAMPLES],
            "rings_left": len({roads.end(first[0]) for first, _second in _in_one_order(roads, ways, yields)})}
