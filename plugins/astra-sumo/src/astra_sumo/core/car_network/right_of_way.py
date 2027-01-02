"""Two ways that cross know each other, and two that do not meet are not drawn across each other.

netconvert reckons from the order of the roads round a junction which ways meet. In a wide junction that was joined from several nodes the
roads do not stand in a ring, and two ways can cross although that order says they never do. Then nobody yields, both have green at the
same time, and cars drive through each other without a word of SUMO. In the plain import of three cities (January 2027) this happens at
105 junctions, 4 of them with a light.

Here the ways are compared as they are drawn: two meet when they cross, or lie on each other for longer than a car is wide. Of two that
meet and that the right-of-way table knows nothing of

- one or both are drawn with less swing, or more, when they are then clear of each other: the order of the roads was right, and only a
  curve swung out;
- else they are told who yields (``prohibition`` in the net file; netconvert keeps it in every later run): at a light the one that turns
  left, then the one that turns right, then the road with the lower priority; without a light the way that has to yield to others
  already, then the road with the lower priority, then the one that turns; else the one that comes from the left. No three ways wait for
  each other in a ring: the order is turned round where it would close one.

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
import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Any, NamedTuple

import numpy as np
import shapely

from .drawing import curve_between, write_ways
from .model import EXAMPLES, Link, Net, Point, Roads, direction_of, line_of, other_direction, points_of
from .street_map import CAR

NEAR_M = 1.2  # two cars whose middles pass closer than this touch (1.8 m wide; a drawn line is not exact to the decimetre)
OVER_M = 2.5  # and do so over this length: at a right angle they are that near for twice NEAR_M anyway
SLIP_M = 150.0  # no slip road round a corner is longer
_TURNS = {"s": 0, "r": 1, "R": 1, "l": 2, "L": 2, "t": 3}
_ARMS = (0.5, 0.4, 0.3, 0.6, 0.7, 0.2, 0.1, 0.0)  # of a curve, as drawing.curve_between; the first is what netconvert comes near to

_ROUNDS = 8

Turn = tuple[str, str]  # from one road into another


class _Way(NamedTuple):
    link: Link
    node: str
    index: int  # in the right-of-way table of its junction
    turn: str
    state: str  # of the link: M has priority
    line: list[Point]

    @property
    def roads(self) -> Turn:
        return self.link[0], self.link[2]


def _ways(root: ET.Element) -> list[_Way]:
    """The links between two roads that are drawn inside a junction."""
    inside = {lane.get("id", ""): points_of(lane.get("shape", "")) for edge in root.findall("edge") if edge.get("function") == "internal"
              for lane in edge.findall("lane")}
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
            ways.append(_Way((link.get("from", ""), int(link.get("fromLane", "0")), link.get("to", ""), int(link.get("toLane", "0"))), node,
                             int(first) + int(lane), link.get("dir", "s"), link.get("state", "M"), line))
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
    lines = np.array([shapely.LineString(way.line) for way in ways])
    first, second = shapely.STRtree(lines).query(lines, predicate="dwithin", distance=NEAR_M)
    pairs = np.array([(a, b) for a, b in zip(first.tolist(), second.tolist()) if a < b and ways[a].node == ways[b].node
                      and ways[a].link[0] != ways[b].link[0] and not _known(yields, ways[a], ways[b])], dtype=int).reshape(-1, 2)
    return [(ways[a], ways[b]) for a, b in pairs[_meet(lines[pairs[:, 0]], lines[pairs[:, 1]])].tolist()]


def _known(yields: dict[str, dict[int, set[int]]], one: _Way, other: _Way) -> bool:
    table = yields.get(one.node, {})
    return other.index in table.get(one.index, ()) or one.index in table.get(other.index, ())


def _drawn_apart(roads: Roads, ways: list[_Way], yields: dict[str, dict[int, set[int]]], unseen: list[tuple[_Way, _Way]]) -> dict[Link, list[Point]]:
    """Other curves for ways that meet and do not know of it, where that leaves fewer such ways at their junction."""
    at: dict[str, list[_Way]] = defaultdict(list)
    for way in ways:
        at[way.node].append(way)
    pairs: dict[str, set[tuple[Turn, Turn]]] = defaultdict(set)
    for one, other in unseen:
        pairs[one.node].add((min(one.roads, other.roads), max(one.roads, other.roads)))
    tries = sorted(itertools.product((None, *_ARMS), repeat=2), key=lambda arms: sum(0.15 + abs(arm - 0.5) for arm in arms if arm is not None))[1:]
    found: dict[Link, list[Point]] = {}
    for node, turns in sorted(pairs.items()):
        here = at[node]
        lines = np.array([shapely.LineString(way.line) for way in here])
        # ways of one road may not cross either, unless they part or meet in one lane
        unknown = np.array([[one is not other and not _known(yields, one, other) and one.link[:2] != other.link[:2] and one.link[2:] != other.link[2:]
                             for other in here] for one in here])

        def meetings(now: Any, numbers: list[int]) -> int:
            """How many of these ways meet another of the junction that they know nothing of."""
            rows, others = np.nonzero(unknown[numbers])
            rows = np.array(numbers)[rows]
            once = ~np.isin(others, numbers) | (rows < others)
            return int(np.count_nonzero(_meet(now[rows[once]], now[others[once]])))

        for turn_pair in sorted(turns):
            mine = [[number for number, way in enumerate(here) if way.roads == turn] for turn in turn_pair]
            both = mine[0] + mine[1]
            one, other = (np.array(numbers) for numbers in zip(*itertools.product(*mine)))
            before = meetings(lines, both) if _meet(lines[one], lines[other]).any() else 0
            for arms in tries if before else ():
                now = lines.copy()
                for numbers, arm in zip(mine, arms):
                    for number in numbers if arm is not None else ():
                        now[number] = shapely.LineString(curve_between(roads, here[number].link, arm))
                if not _meet(now[one], now[other]).any() and meetings(now, both) < before:
                    found |= {here[number].link: list(now[number].coords) for number in both if now[number] is not lines[number]}
                    lines = now
                    break
    return found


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
    report: dict[str, Any] = {"junctions": len({one.node for one, _other in unseen}),
                              "junctions_with_a_light": len({one.node for one, _other in unseen} & roads.lights), "pairs_of_ways": len(unseen),
                              "junctions_with_a_ring": len({roads.end(first[0]) for first, _second in in_a_ring}),
                              "slip_roads_that_give_way": [second[0] for _first, second in slips]}
    if not unseen and not in_a_ring:
        return {"status": "measured" if slips else "no_effect", **report}
    told: list[tuple[Turn, Turn]] = []
    if unseen:
        curves, not_drawn, reason = write_ways(net, _drawn_apart(roads, ways, yields, unseen))
        report |= {"ways_drawn_apart": len(curves), "not_drawn": not_drawn[:EXAMPLES], **({"drawing_failed": reason} if reason else {})}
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
            "rings_left": len({roads.end(first[0]) for first, _second in _in_one_order(roads, ways, yields)})}
