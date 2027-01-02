"""Who waits stands in nobody's way.

A car that turns left drives on behind its stop line and waits there for the cars that it has to let go first. netconvert puts that place
just before the middle of its way meets the edge of theirs. Where the two ways meet at a sharp angle, as often in a junction that was
joined from several nodes, the side of the waiting car is on their way long before, and they drive into it: they take it for a car that
waits outside their way. In Hamburg, Zurich and Ingolstadt (January 2027) this was so at 4 of the 6 collisions that were left.

Here the car is laid on its way at that place, 5 m long and as wide as a car, and the place is moved back until the car is clear of the
ground that the cars cover which it lets go first, on the lanes before and behind the junction as well. So it is, where that can be, of
those that have to let it go: while it stands they drive on. And it does not get to its place over the lane that leads those who go first to
their stop line, for it drives there without looking at anybody. Where no place behind the stop line will do, it waits at the stop line
(``contPos`` of the link in the net file; netconvert keeps it in every later run). So does one of two lanes of a road that lead into the same
lane: side by side inside the junction both would start at the same moment, and there nobody gives way any more.

**At the stop line, too** (``clear_the_stop_lines``). A road that is moved aside, or whose cars are told to yield, can end on the way of cars
that go first: they drive through those that wait at its line, and SUMO says nothing, for it does not compare ways inside a junction with the
lanes before it. At 39 of 43 such lanes of the three cities, driven for half an hour each, there was no word of 2,787 pairs of cars. The stop
line moves back until the first two cars of every lane are clear. At a light all others go first, for there cars stand at red. A stop line
that is in nobody's way stays where it is, where the map has it.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Any

import numpy as np
import shapely
from shapely.ops import substring

from .drawing import _parts_inside
from .model import EXAMPLES, Link, Net, Point, Roads, attributes_of_links, ends_at, points_of, tell_ends
from .right_of_way import _ways, _yields_to
from .room import ROOM_M, room_behind
from .street_map import CAR

CAR_LENGTH_M, CAR_WIDTH_M = 5.0, 1.8
CLEAR_M = 0.3  # between the waiting car and a car that passes
_STEP_M, _ROUNDING_M = 0.5, 0.05
OVER_M2 = 0.5  # of the ground of two cars: less is a mirror, or the rounding of a way
_QUEUE_M = 12.5  # two cars
_LEAST_M = 10.0  # of a road that stays when its stop line moves back; at a light two cars (``room``)
_BACK_M = 30.0  # no stop line moves further
_MOVED_M = 1.0
_TRIES = 10


def _cars_on(line: list[Point], fronts: np.ndarray) -> Any:
    """The ground under a car on a way, for each place of its front in metres from the begin of the way. A car is straight: in a bend its
    middle lies inside the way. Before the way and behind it the car stands on a lane, straight on."""
    def beyond(at: Point, before: Point) -> Point:
        part = CAR_LENGTH_M / (math.dist(at, before) or 1.0)
        return at[0] + part * (at[0] - before[0]), at[1] + part * (at[1] - before[1])

    whole = shapely.LineString([beyond(line[0], line[1]), *line, beyond(line[-1], line[-2])])
    front, back = (shapely.get_coordinates(shapely.line_interpolate_point(whole, fronts + more)) for more in (CAR_LENGTH_M, 0.0))
    return shapely.buffer(shapely.linestrings(np.stack([back, front], axis=1)), CAR_WIDTH_M / 2, cap_style="flat")


def _driven_over(line: list[Point]) -> Any:
    """The ground that a car covers on a way from lane to lane."""
    return shapely.union_all(_cars_on(line, np.arange(0.0, shapely.LineString(line).length + CAR_LENGTH_M, _STEP_M)))


def _clear_place(way: list[Point], place: float, passing: list[Any], ahead: list[Any]) -> float:
    """The last place on a way, not beyond ``place``, where a waiting car is clear of the ground of the cars that pass; 0.0: none. And it does not get
    there over the lanes that lead them to their stop line (``ahead``): it drives to its place without looking at anybody."""
    places = np.arange(place, _STEP_M, -_STEP_M)
    if not passing or not len(places):
        return place
    cars = _cars_on(way, places)
    clear = (shapely.distance(cars[:, None], np.array(passing)[None, :]) >= CLEAR_M - _ROUNDING_M).all(axis=1)
    over = shapely.intersects(cars[:, None], np.array(ahead)[None, :]).any(axis=1)
    clear &= ~np.logical_or.accumulate(over[::-1])[::-1]
    return float(places[np.argmax(clear)]) if clear.any() else 0.0


def clear_the_waiting_places(net: Net) -> dict[str, Any]:
    """Move the places inside junctions where cars wait out of the way of those that they let go first. Links and lights stay as they are."""
    roads = Roads(net.root)
    parts, yields, meets = _parts_inside(net.root), _yields_to(net.root), _yields_to(net.root, "foes")
    at: dict[str, dict[int, Any]] = defaultdict(dict)
    for way in _ways(net.root):
        at[way.node][way.index] = way
    places: dict[Link, tuple[float, float]] = {}
    for node, ways in at.items():
        ground: dict[int, Any] = {}
        for index, way in ways.items():
            first = yields.get(node, {}).get(index, set()) & ways.keys()
            if len(parts.get(way.link, ())) < 2 or len(parts[way.link][0]) < 2 or not first:
                continue
            place = shapely.LineString(parts[way.link][0]).length
            if any(ways[other].link[0] == way.link[0] and ways[other].link[2:] == way.link[2:] for other in first):
                places[way.link] = place, 0.0  # beside a car of its own road that goes into the same lane
                continue
            others = [other for other in meets[node][index] & ways.keys() if ways[other].link[0] != way.link[0]]
            ground |= {other: _driven_over(ways[other].whole) for other in others if other not in ground}
            ahead = [shapely.LineString(ways[other].ahead).buffer(CAR_WIDTH_M / 2, cap_style="flat") for other in others if other in first]
            # the lanes that the other cars of its own road leave by: one may begin right behind the stop line, and they come from behind
            behind = [shapely.LineString(other.behind).buffer(CAR_WIDTH_M / 2, cap_style="flat") for other in ways.values()
                      if other.link[0] == way.link[0] and other.link[2:] != way.link[2:]]
            clear = _clear_place(way.line, place, [*behind, *(ground[other] for other in others)], ahead) or _clear_place(
                way.line, place, [*behind, *(ground[other] for other in others if other in first)], ahead)
            if clear < place:
                places[way.link] = place, clear
    report: dict[str, Any] = {"places_moved_back": sum(now > 0.0 for _was, now in places.values()),
                              "wait_at_the_stop_line": sum(now == 0.0 for _was, now in places.values())}
    if not places:
        return {"status": "no_effect", **report}
    own = attributes_of_links(net.root)
    patch = ET.Element("connections")
    for link, (_was, now) in sorted(places.items()):
        ET.SubElement(patch, "connection", {**own[link], "contPos": f"{now:.2f}"})
    tree = net.convert(patch=patch, patch_option="--connection-files")
    if tree is None:
        return {"status": "blocked", "reason": "netconvert_could_not_move_the_waiting_places", "error": net.error, **report}
    after = Roads(tree.getroot())
    if after.links != roads.links or after.lit != roads.lit:
        return {"status": "blocked", "reason": "a_link_between_two_roads_changed", **report,
                "examples": sorted(after.links.keys() ^ roads.links.keys())[:EXAMPLES]}
    net.take(tree)
    return {"status": "measured", **report, "examples": [[*link, round(was, 1), round(now, 1)] for link, (was, now) in sorted(places.items())][:EXAMPLES]}


def _stop_lines_in_the_way(net: Net) -> dict[str, tuple[float, str, float]]:
    """Roads whose first two cars stand at the stop line on the way of cars that go first: by how many metres it would have to move back for them to be
    clear (``inf``: nowhere), a road whose cars go first there, and how much of their ground is on that way in square metres."""
    roads, parts, yields = Roads(net.root), _parts_inside(net.root), _yields_to(net.root)
    at: dict[str, dict[int, Any]] = defaultdict(dict)
    lanes: dict[tuple[str, int], list[Any]] = defaultdict(list)
    for way in _ways(net.root):
        if CAR in roads.links[way.link]:
            at[way.node][way.index] = way
            lanes[way.link[:2]].append(way)
    lit = {link[:2] for link in roads.lit}
    driven: dict[Link, Any] = {}
    found: dict[str, tuple[float, str, float]] = {}
    for (road, number), mine in sorted(lanes.items()):
        here = at[mine[0].node]
        waits = [way for way in mine if (road, number) in lit or len(parts.get(way.link, ())) < 2]
        first = {index for way in waits for index in (here if (road, number) in lit else yields[way.node].get(way.index, set()) & here.keys())}
        lane = shapely.LineString(points_of(roads.edges[road].findall("lane")[number].get("shape", "")))
        end = substring(lane, max(lane.length - _QUEUE_M - _BACK_M, 0.0), lane.length)
        passing = []
        for way in (here[index] for index in sorted(first) if here[index].link[0] != road):
            if shapely.LineString(way.whole).dwithin(end, CAR_WIDTH_M):
                if way.link not in driven:
                    driven[way.link] = _driven_over(way.whole)
                passing.append((way.link[0], driven[way.link]))
        if not passing:
            continue
        backs = np.arange(0.0, max(min(lane.length - CAR_LENGTH_M, _BACK_M), 0.0) + 0.1, _STEP_M)
        queue = np.array([substring(lane, max(lane.length - back - _QUEUE_M, 0.0), lane.length - back).buffer(CAR_WIDTH_M / 2, cap_style="flat")
                          for back in backs])
        grounds = np.array([ground for _road, ground in passing])
        over = shapely.area(shapely.intersection(queue[0], grounds))
        if over.max() <= OVER_M2:
            continue
        clear = (shapely.distance(queue[:, None], grounds[None, :]) >= CLEAR_M - _ROUNDING_M).all(axis=1)
        nearly = shapely.area(shapely.intersection(queue[:, None], grounds[None, :])).sum(axis=1) <= OVER_M2 / 2
        room = _room_to_move_back(roads, road, (road, number) in lit)
        far = float(backs[clear][0]) if clear.any() else math.inf
        place = next((float(back) for good in (clear, nearly) for back in backs[good] if back <= room), far)
        found[road] = max(found.get(road, (0.0, "", 0.0)), (place, passing[int(over.argmax())][0], round(float(over.max()), 1)))
    return found


def _room_to_move_back(roads: Roads, road: str, lit: bool) -> float:
    """How far the stop line of a road can move back: two cars have room before a light (``room``), and no road becomes very short."""
    return min(room_behind(roads, road)[0] - ROOM_M if lit else math.inf, roads.length(road) - _LEAST_M)


def _end_of(roads: Roads, name: str, last: bool, back: float = 0.0) -> Point:
    """The middle of the lanes at one end of a road, or so many metres before its stop line."""
    lanes = [shapely.LineString(points_of(lane.get("shape", ""))) for lane in roads.edges[name].findall("lane")]
    ends = [lane.interpolate(lane.length - back if last else 0.0) for lane in lanes]
    return sum(end.x for end in ends) / len(ends), sum(end.y for end in ends) / len(ends)


def clear_the_stop_lines(net: Net) -> dict[str, Any]:
    """Move stop lines back from the way of cars that go first. To be called when no road moves any more, and again when ``let_crossing_ways_yield``
    has told others to yield. Ways that were drawn from a stop line that moves are netconvert's again. Lanes, links and lights stay as they are.

    ``examples``: a road, by how many metres its stop line moved back, and for whom. ``left``: the same with the reason why it stayed."""
    roads, found = Roads(net.root), _stop_lines_in_the_way(net)
    left: list[list[Any]] = []
    cuts: dict[str, float] = {}
    for road, (back, first, _over) in sorted(found.items()):
        if back > _room_to_move_back(roads, road, any(link[0] == road for link in roads.lit)):
            left.append([road, back if back < math.inf else None, first, "the road is too short" if back < math.inf else "nowhere clear"])
        else:
            cuts[road] = back
    report: dict[str, Any] = {"in_the_way": len(found)}
    for _try in range(_TRIES):
        if not cuts:
            return {"status": "no_effect", **report, "left": left[:EXAMPLES]}
        trial = net.copy()
        told = Roads(trial.root)
        nodes = sorted({told.end(road) for road in cuts})
        ends = {(end.road, end.last): end.cut_m for node in nodes for end in ends_at(told, node)}
        tell_ends(told, nodes, {(road, True): ends[road, True] + back for road, back in cuts.items()})
        for link in trial.root.findall("connection"):
            if link.get("from") in cuts:
                link.attrib.pop("shape", None)
        for junction in told.junctions:
            if junction.get("id") in nodes and junction.attrib.pop("customShape", None):
                junction.attrib.pop("shape", None)  # drawn for other ends
        trial.keep_ends()
        tree = trial.convert()
        if tree is None:
            return {"status": "blocked", "reason": "netconvert_could_not_move_the_stop_lines", "error": trial.error, **report}
        trial.take(tree)
        now = Roads(trial.root)
        if now.links != roads.links or now.lit != roads.lit:
            return {"status": "blocked", "reason": "a_link_between_two_roads_changed", **report}
        still = _stop_lines_in_the_way(trial)
        wrong = {road: "it would stand in the way all the same" for road in cuts.keys() & still.keys() if still[road][2] >= found[road][2] - OVER_M2}
        for road in cuts.keys() - wrong.keys():
            node = roads.end(road)
            for other, last in [*((name, True) for name in roads.incoming[node]), *((name, False) for name in roads.outgoing.get(node, ()))]:
                if math.dist(_end_of(roads, other, last, cuts.get(other, 0.0) if last else 0.0), _end_of(now, other, last)) > _MOVED_M:
                    wrong[road] = f"netconvert ends {other} elsewhere"
                elif other not in cuts and now.length(other) < _LEAST_M <= roads.length(other):
                    wrong[road] = f"{other} would be too short"
        if not wrong:
            break
        left += [[road, cuts.pop(road), found[road][1], reason] for road, reason in sorted(wrong.items())]
    else:
        return {"status": "blocked", "reason": "no_drawing_without_faults", **report, "left": left[:EXAMPLES]}
    net.take(trial.tree)
    return {"status": "measured", **report, "stop_lines_moved_back": len(cuts),
            "examples": [[road, back, found[road][1]] for road, back in sorted(cuts.items())][:EXAMPLES], "left": left[:EXAMPLES]}
