from __future__ import annotations

import itertools
import math
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import shapely
from shapely.ops import substring

from .map_lights import MapLights
from .model import (CAR_M, EXAMPLES, Link, Net, Point, Roads, centre_line, direction_of, heading_change, line_of, moved_right, points_of, set_line, tell_ends,
                    width_of)
from .pockets import has_lanes_of_its_own
from .roads import merge_roads
from .street_map import CAR, StreetMap, on_the_map
from .surface import SHARED_M2, ground_of, never_apart, on_one_level

# Two lights with less road than this between them stand at one junction. Held against the stop lines of Hamburg's real controllers
# (January 2027): of 23 such gaps the 13 whose two ends are known belong to one controller, and 3 have a stop line of their own.
GAP_M = 15.0
# Two lights with more road between them are one when the map has no stop line on that road: of the pairs under this distance all 11 that the
# city's table of Hamburg knows belong to one controller, and so do all 5 of Ingolstadt that photos settle (January 2027). With FAR_M of road
# and more the stop line is looked for as far beyond its end: junctions so far apart are large, and one may be drawn over the stop line
# (Zurich, Uraniastrasse: by 22 m).
SECOND_M, FAR_M = 45.0, 30.0
# A stop line of the map this far beyond the end of a road is still that of this road: a join may have drawn a junction over it.
_BEYOND_M = 6.0
# The roads of a fork leave in one direction: those of the three cities that end at a light each part by 11 to 84 degrees (January 2027). A
# street that a side street leads into leaves in two.
_FORK_DEG = 100.0
# The widest joined junction, as split_junctions.SPLIT_SPAN_M.
SPAN_M = 75.0
# A longer road between two nodes of one group is a road of its own (a loop, a service road): the two are not joined.
INNER_M = 25.0
# A road that parts less than a car before its light is one road up to there; the other branch to the same light may be drawn this long.
BRANCH_M = 35.0
# Two roads from one node that still lie on each other at the end of the shorter one are one surface if it is shorter than this.
ONE_SURFACE_M = 30.0
# SUMO does not load a junction with more links (split_junctions.JUNCTION_LINK_LIMIT).
LINK_LIMIT = 256
ROUNDS = 6
_PIECES_IN_A_ROW = 24  # inner pieces one after the other on a way through a junction; far more than a street of SPAN_M has
_BACK_DEG = 120.0  # a way that turns this far from the road a car came on leads back
_Turn = tuple[str, str]  # from road, to road


@dataclass
class _Doubtful:
    """The ways through joined junctions that pass a place twice, or turn back on a short piece. The pieces do not tell a sharp turn into
    another street from turning round, nor a way round a restriction from a lawful one: the map does. ``asked``: all of them. ``lawful``: ways
    of cars like any other. ``forbidden``: never given to these classes, not even on a lane that has no other way."""
    asked: set[_Turn] = field(default_factory=set)
    lawful: set[_Turn] = field(default_factory=set)
    forbidden: dict[_Turn, frozenset[str]] = field(default_factory=dict)

    def ask(self, osm_file: Path, root: ET.Element) -> bool:
        """Look them up in the network with the junctions joined. Returns whether the map says anything that the pieces did not."""
        roads = Roads(root)
        streets = StreetMap(osm_file, root, roads)
        for name, other in sorted(self.asked):
            if name not in roads.edges or other not in roads.edges:
                continue
            if barred := streets.barred(name, other)[0]:
                self.forbidden[name, other] = barred
            if CAR not in barred and CAR in streets.exits(name).get(other, ()) and not streets.turns_back(name, other):
                self.lawful.add((name, other))
        return bool(self.lawful or self.forbidden)


def _lit_places(roads: Roads, around: dict[str, set[str]], group: dict[str, set[str]], limit: dict[str, float], metres: dict[str, float]) -> set[str]:
    """Nodes with a light, and the junctions that have theirs just before or just behind them on the map:

    - a junction whose every entry passes a light, a stop line among them: the lights stand at the stop lines only;
    - a fork whose every branch ends at a light with no room for a car before it: a road with turning lanes that the map draws as several
      roads. With more room the place is moved back (``room``) and the stop lines stay.

    ``group``: what is already known to be one place; a light anywhere in it counts. ``limit``: how long a piece may be, ``metres``: how long
    each road is.
    """
    def in_one_direction(node: str) -> bool:
        ways = [direction_of(line_of(roads, name), False) for name in roads.outgoing.get(node, ()) if roads.end(name) not in group[node]]
        return all(abs((one - other + 180.0) % 360.0 - 180.0) <= _FORK_DEG for one, other in itertools.combinations(ways, 2))

    def ends_at_lights(node: str, names: list[str], other_end: Callable[[str], str], near_m: float) -> list[set[str]]:
        outside = [name for name in names if other_end(name) not in group[node]]
        ends = [group[other_end(name)] for name in outside]
        near = len(ends) > 1 and all(end & roads.lights for end in ends) and all(
            metres[name] < limit.get(name, near_m) for name in outside)
        return ends if near else []

    lit = set(roads.lights)
    for node in around:
        if node in lit or len(around[node]) < 3:
            continue
        before = ends_at_lights(node, roads.incoming.get(node, []), roads.start, GAP_M)
        stop_line = any(all(len(around[other]) == 2 for other in end & roads.lights) for end in before)
        if (stop_line and len({id(end) for end in before}) > 1) or (
                in_one_direction(node) and ends_at_lights(node, roads.outgoing.get(node, []), roads.end, CAR_M)):
            lit.add(node)
    return lit


def _runs_on(roads: Roads, name: str, other: str) -> bool:
    return heading_change(line_of(roads, name), line_of(roads, other)) < 45.0


def _light_behind(roads: Roads, name: str, lights: set[str]) -> bool:
    """Whether a road goes straight on to a light, and nowhere else: it has this light already, only further on. A side street
    that turns into the road in front of a light has none."""
    onward = list(roads.ways.get(name, {}))
    return bool(onward) and all(roads.end(other) in lights for other in onward) and any(_runs_on(roads, name, other) for other in onward)


def _has_light(roads: Roads, path: list[str], stop_lines: dict[str, float]) -> bool:
    """Whether a way through a place has a light on the map: at the end of its road, or further on when the road runs straight on, when nobody
    else drives there, or when the map has the stop line on the piece that it comes on to (``stop_lines``), behind the mouth: who turns into
    the road there stops with it. A light just before the place counts, too. A side street that turns into the road in front of a light has
    none otherwise."""
    if roads.start(path[0]) in roads.lights and roads.length(path[0]) < GAP_M:
        return True
    alone = True
    for name, other in zip(path, path[1:]):
        if any((name, a, other, b) in roads.lit for a, b in roads.ways.get(name, {}).get(other, ())):
            return alone or _runs_on(roads, path[0], path[1]) or name in stop_lines
        alone = alone and roads.feeders.get(other) == {name}
    return False


def _road_ends(roads: Roads, around: dict[str, set[str]], node: str) -> bool:
    """Whether nothing comes in, nothing goes out, or cars only turn around there. A node with one neighbour that cars pass without
    turning around is a piece of that neighbour."""
    return not roads.incoming.get(node) or not roads.outgoing.get(node) or (
        len(around[node]) < 2 and not any(roads.ways.get(name) for name in roads.incoming[node]))


def _inside(roads: Roads, around: dict[str, set[str]], node: str) -> set[str]:
    """The pieces at a node that hangs on one junction only, when cars run on through it: they lie inside that junction. On a road that
    makes a loop cars come back."""
    if len(around[node]) != 1:
        return set()
    ways = [(name, other) for name in roads.incoming.get(node, ()) for other in roads.ways.get(name, ())]
    return {name for way in ways if abs(_turned(line_of(roads, way[0]), line_of(roads, way[1])) + _turned(
        line_of(roads, way[0])[:2], line_of(roads, way[0]))) < _BACK_DEG for name in way}


def only_parts(roads: Roads, node: str) -> bool:
    """Whether a road parts at a node without a light and nothing else happens there: the other direction of the road may come past."""
    return node not in roads.lights | roads.tracks and any(len(roads.ways.get(name, {})) > 1 and all(
        roads.end(onward) == roads.start(name) for other in roads.incoming[node] if other != name for onward in roads.ways.get(other, {}))
        for name in roads.incoming.get(node, ()))


def _up_to_its_stop_line(roads: Roads, map_lights: MapLights | None, lines: dict[str, list[Point]]) -> dict[str, float]:
    """Roads with a light and a stop line of their own on the map: metres to it from where the road begins as it is drawn. ``lines``: of the
    roads from node to node. netconvert may have ended such a road far before its stop line, where the ground of the next junction begins. It
    can be drawn on up to there (``stop_lines``), unless another road lies there: then the metres are those that are drawn.

    Where a road only parts, the metres count from the node: netconvert draws the branches to begin where they no longer lie on each other, up
    to 15 m behind it, and the place is moved back by as much (``room``)."""
    found: dict[str, float] = {}
    ahead: dict[str, Any] = {}
    for name in sorted({link[0] for link in roads.lit}) if map_lights else ():
        edge, line = roads.edges[name], lines.get(name) or line_of(roads, name)
        own = map_lights.own_stop_line(roads, name, _BEYOND_M, line=line)
        if own is None:
            continue
        way, lane = shapely.LineString(line), points_of(edge.findall("lane")[0].get("shape", ""))
        begin, end = (way.project(shapely.Point(point)) for point in (lane[0], lane[-1]))
        found[name] = way.length + own - (0.0 if only_parts(roads, roads.start(name)) else begin)
        if (stop := way.length + min(own, 0.0)) > end + 1.0:
            half = width_of(edge) / 2
            aside = 0.0 if edge.get("spreadType", "right") == "center" else -half if roads.left_hand else half
            ahead[name] = shapely.LineString(moved_right(list(substring(way, end, stop).coords), aside)).buffer(half - 0.1, cap_style="flat")
    for name, strip in ahead.items():
        beside = {other for node in (roads.start(name), roads.end(name)) for other in (*roads.incoming.get(node, ()), *roads.outgoing.get(node, ()))}
        for other in beside - {name}:
            both = strip.intersection(shapely.union_all([ground_of(roads.edges[other]), *([ahead[other]] if other in ahead else [])]))
            if both.area > SHARED_M2 and on_one_level(roads, name, other, both):
                found[name] = roads.length(name)
    return found


def _reason_to_stay_apart(roads: Roads, around: dict[str, set[str]], lights: set[str], limit: dict[str, float],
                          spread: dict[str, list[Point]], behind: dict[str, float], first: str, second: str, together: set[str]) -> str:
    points = [point for node in together for point in spread.get(node, [roads.place[node]])]
    if _road_ends(roads, around, first) or _road_ends(roads, around, second):
        return "the network or the road ends there"
    if together & roads.tracks:
        return "a railway crossing"
    if any(len(ring & together) > 1 for ring in roads.rings):
        return "a roundabout"
    if together & lights:
        for name in (name for node in together - lights - behind.keys() if len(around[node]) > 2 for name in roads.incoming[node]):
            start = roads.start(name)
            light_before = start in lights and roads.length(name) < limit.get(name, GAP_M)
            if start not in together and not light_before and not _light_behind(roads, name, together & lights):
                return "a road without a light would get one"
    if max((math.dist(a, b) for a in points for b in points), default=0.0) > SPAN_M:
        return "too wide"
    if any(roads.length(name) >= limit.get(name, INNER_M) for node in together for name in roads.outgoing[node]
           if roads.end(name) in together):
        return "a longer road joins the same two places"
    return ""


def _second_lights(roads: Roads, between: dict[frozenset[str], list[str]], map_lights: MapLights | None) -> set[str]:
    """Short roads between two lights on which the map shows no stop line: the second light is the same light. At FAR_M and more a crossing with
    a light has a stop line of its own, whether the map shows it or not."""
    def stop_line(name: str) -> float | None:
        if roads.length(name) < FAR_M:
            return map_lights.own_stop_line(roads, name)
        line = map_lights.own_stop_line(roads, name, FAR_M)
        return map_lights.own_stop_line(roads, name, _BEYOND_M, crossings=True) if line is None else line

    return {name for pair, names in between.items() if map_lights and len(pair) == 2 and pair <= roads.lights
            and max(roads.length(name) for name in names) < SECOND_M and all(stop_line(name) is None for name in names) for name in names}


def _places_that_are_one(roads: Roads, spread: dict[str, list[Point]], map_lights: MapLights | None, made_of: dict[str, set[str]],
                         two_lights: list[tuple[set[str], set[str]]], lines: dict[str, list[Point]]) -> tuple[list[set[str]], Counter[str]]:
    """Groups of nodes that only pieces shorter than a car, or too short to queue on, keep apart, and why others stay.

    ``spread``: where the nodes were that a junction of this network was joined from. ``made_of``: what these were called. ``two_lights``:
    lights that an earlier round found too far from each other, because a place lies between them that now belongs to one; this round
    adds its own. ``lines``: of the roads from node to node on the map.
    """
    stays: Counter[str] = Counter()
    nodes = set(roads.incoming) | set(roads.outgoing)
    around = {node: roads.neighbours(node) for node in nodes}
    # Of a piece that belongs to a junction; else CAR_M or GAP_M. Turning lanes before a light are room to queue, whatever they lie on.
    limit = {name: ONE_SURFACE_M for name in never_apart(roads, ONE_SURFACE_M) if roads.end(name) not in roads.lights}
    limit |= dict.fromkeys(set().union(*(_inside(roads, around, node) for node in nodes)), SPAN_M)
    between: dict[frozenset[str], list[str]] = defaultdict(list)
    for name in roads.edges:
        between[frozenset((roads.start(name), roads.end(name)))].append(name)
    limit |= dict.fromkeys(_second_lights(roads, between, map_lights) - limit.keys(), SECOND_M)
    group = {node: {node} for node in nodes}
    stop_lines = _up_to_its_stop_line(roads, map_lights, lines)
    metres = {name: max(roads.length(name), stop_lines.get(name, 0.0)) for name in roads.edges}
    short = sorted((min(metres[name] for name in names), sorted(pair), any(name in limit for name in names))
                   for pair, names in between.items() if len(pair) == 2)
    short = [row for row in short if row[0] < GAP_M or row[2]]
    at_a_light = {link[0] for link in roads.lit}
    behind: dict[str, float] = {}  # a place without a light just before a stop line, and the metres between the two
    grown = True
    while grown:  # a side street may turn out to be part of the place once its stop line is
        grown = False
        stays.clear()
        lights = _lit_places(roads, around, group, limit, metres)
        for length, (first, second), one_surface in short:
            if group[first] is group[second]:
                continue
            together = group[first] | group[second]
            lit = [node for node in (first, second) if group[node] & lights]
            # no room for a car between a stop line and the place before it: the two are one, and its roads stay without a light
            queue = [name for name in between[frozenset((first, second))] if name in at_a_light and metres[name] < CAR_M]
            no_room = {roads.start(name): metres[name] for name in queue if not group[roads.start(name)] & lights}
            old = made_of.get(first, {first}), made_of.get(second, {second})
            apart = any((a <= old[0] and b <= old[1]) or (a <= old[1] and b <= old[0]) for a, b in two_lights)
            if len(lit) == 2 and not one_surface and (apart or length + behind.get(first, 0.0) + behind.get(second, 0.0) >= GAP_M):
                if length < GAP_M and not apart:
                    two_lights.append(old)
                if queue:
                    stays["two lights with a place between them"] += 1
                continue
            if not (length < CAR_M or one_surface or len(lit) == 2):
                continue
            waiting = [name for name in at_a_light if {id(group[roads.start(name)]), id(group[roads.end(name)])} == {id(group[first]), id(group[second])}]
            if waiting and all(stop_lines.get(name, 0.0) >= GAP_M for name in waiting):
                stays["cars have room to wait at a stop line between them"] += 1
                continue
            if any(roads.start(name) not in roads.lights and has_lanes_of_its_own(roads, name) for name in between[frozenset((first, second))]):
                stays["a stop line would lose a lane"] += 1
                continue
            before = {node: room for start, room in no_room.items() for node in group[start]}
            branches = {name: BRANCH_M for start in no_room for name in roads.outgoing[start] if name in at_a_light and roads.end(name) in together}
            reason = _reason_to_stay_apart(roads, around, lights, branches | limit, spread, behind | before, first, second, together)
            if reason:
                stays[reason] += 1
                continue
            grown = True
            behind |= before
            for node in together:
                group[node] = together
    groups = {id(members): members for members in group.values() if len(members) > 1}
    return sorted(groups.values(), key=sorted), stays


def _ways_through(roads: Roads, members: set[str], stop_lines: dict[str, float],
                  doubtful: _Doubtful) -> tuple[dict[Link, frozenset[str]], set[str], set[Link]]:
    """The links a joined junction needs: from every lane that enters to every lane it reaches through the inner pieces. Then the inner
    pieces, and those of the links whose way has a light on the map (``stop_lines``: ``_up_to_its_stop_line``).

    - A lane reaches what the links between the pieces give it. A way never passes a place twice by driving back: a turn that is
      forbidden at one node is not made legal by driving on to the next node and back.
    - On an inner piece a car could also change lanes. Lanes side by side count together here, and lanes that a class cannot change
      between (a bus lane lies between them) each for themselves: whatever such a group of lanes could reach, and whatever group of
      lanes of a road that leaves, it reaches after the join too, by the links with the fewest lane changes. A lane that led on only
      by a lane change does so still.
    - Nothing is cut off. A lane, and a group of lanes of a road that leaves, that had a way only past a place that is passed twice
      (a place can be an older join) keeps it, unless the map forbids it. One that the map has as a turn into another street is a way like
      any other (``doubtful``).
    """
    inner = {name for node in members for name in roads.outgoing.get(node, ()) if roads.end(name) in members}
    entries = sorted({name for node in members for name in roads.incoming.get(node, ())} - inner)
    links: dict[Link, set[str]] = defaultdict(set)
    lit: set[Link] = set()
    last_resort: list[tuple[tuple[int, int], Link, str, bool]] = []
    for entry in entries:
        ways = list(_paths(roads, entry, inner))
        round_about = _paths_round_about(roads, entry, inner)
        doubtful.asked |= {(entry, path[-1]) for path in round_about} - {(entry, path[-1]) for path in ways}
        ways += [path for path in round_about if (entry, path[-1]) in doubtful.lawful]
        paths = [(path, _has_light(roads, path, stop_lines)) for path in ways]
        for path, light in paths:
            for _changes, lane, to, name in _lanes_along(roads, path, change=False):
                links[entry, lane, path[-1], to].add(name)
                if light:
                    lit.add((entry, lane, path[-1], to))
        reached = {_groups_of_lanes(roads, entry, lane, road, to, name) for (start, lane, road, to), classes in links.items()
                   if start == entry for name in classes}
        led_on = {(lane, name) for (start, lane, _road, _to), classes in links.items() if start == entry for name in classes}
        others: dict[tuple, list[tuple[int, int, str, int, str, bool]]] = defaultdict(list)
        for path, light in paths:
            for changes, lane, to, name in _lanes_along(roads, path, change=True):
                groups = _groups_of_lanes(roads, entry, lane, path[-1], to, name)
                if groups not in reached:
                    others[groups].append((changes, lane, path[-1], to, name, light))
                if (lane, name) not in led_on:
                    others[lane, name].append((changes, lane, path[-1], to, name, light))
        for rows in others.values():
            for changes, lane, road, to, name, light in rows:
                if changes == min(rows)[0]:
                    links[entry, lane, road, to].add(name)
                    if light:
                        lit.add((entry, lane, road, to))
        for path in (path for path in round_about if (entry, path[-1]) not in doubtful.lawful):
            last_resort += [((changes, len(path)), (entry, lane, path[-1], to), name, _has_light(roads, path, stop_lines))
                            for changes, lane, to, name in _lanes_along(roads, path, change=True)
                            if name not in doubtful.forbidden.get((entry, path[-1]), ())]
    left = {(start, lane, name) for (start, lane, _road, _to), classes in links.items() for name in classes}
    entered = {(road, to, name) for (_start, _lane, road, to), classes in links.items() for name in classes}
    for cost, link, name, light in sorted(last_resort):
        entry, lane, road, to = link
        alive = (entry, lane, name) in left if cost[0] == 0 else any(
            (entry, beside, name) in left for beside in _lanes_side_by_side(roads, entry, lane, name))
        if not alive or not any((road, beside, name) in entered for beside in _lanes_side_by_side(roads, road, to, name)):
            links[link].add(name)
            left.add((entry, lane, name))
            entered.add((road, to, name))
            if light:
                lit.add(link)
    _side_by_side_through(roads, links, lit)
    return {link: frozenset(classes) for link, classes in links.items()}, inner, lit


def _side_by_side_through(roads: Roads, links: dict[Link, set[str]], lit: set[Link]) -> None:
    """Two lanes of one road that lead into one road never change sides inside the junction, where nobody yields to the lane beside.

    Over the pieces they could: one lane went left round an island and the other right. The targets are exchanged when a car can
    change between the two lanes before and between the two after; a bus lane that crosses a car lane stays as the map has it.
    """
    def may_change(name: str, lanes: tuple[int, int], kinds: set[str]) -> bool:
        return all(kind in roads.lanes[name][lanes[0]] and lanes[1] in _lanes_side_by_side(roads, name, lanes[0], kind) for kind in kinds)

    def crossing(rows: list[Link]) -> tuple[Link, Link] | None:
        return next(((a, b) for a, b in itertools.combinations(sorted(rows), 2)
                     if a[1] < b[1] and a[3] > b[3] and may_change(a[0], (a[1], b[1]), links[a] | links[b])
                     and may_change(a[2], (a[3], b[3]), links[a] | links[b])), None)

    ways: dict[tuple[str, str], list[Link]] = defaultdict(list)
    for link in links:
        ways[link[0], link[2]].append(link)
    for (entry, road), rows in ways.items():
        while pair := crossing(rows):
            (a, b), classes, light = pair, links[pair[0]] | links[pair[1]], bool(lit & set(pair))
            for link in pair:
                rows.remove(link)
                lit.discard(link)
                del links[link]
            for link in ((entry, a[1], road, b[3]), (entry, b[1], road, a[3])):
                links[link] |= classes
                if light:
                    lit.add(link)
                if link not in rows:
                    rows.append(link)


def _groups_of_lanes(roads: Roads, entry: str, lane: int, road: str, to: int, kind: str) -> tuple[int, str, int, str]:
    """A way by what matters to a car of this class: the lanes it can change between before it, and after it."""
    return _lanes_side_by_side(roads, entry, lane, kind)[0], road, _lanes_side_by_side(roads, road, to, kind)[0], kind


def _lanes_side_by_side(roads: Roads, name: str, lane: int, kind: str) -> range:
    """The lanes around ``lane`` that a vehicle of this class can change between."""
    low = high = lane
    while low > 0 and kind in roads.lanes[name][low - 1]:
        low -= 1
    while high + 1 < len(roads.lanes[name]) and kind in roads.lanes[name][high + 1]:
        high += 1
    return range(low, high + 1)


def _turned(before: list[Point], after: list[Point]) -> float:
    """Degrees to the left from the end of one line to the start of the next, and along the next."""
    steps = [*zip(before[-2:], before[-1:]), *zip(after, after[1:])]
    ways = [math.atan2(y - b, x - a) for (a, b), (x, y) in steps if (a, b) != (x, y)]
    return sum((math.degrees(way - last) + 180.0) % 360.0 - 180.0 for last, way in zip(ways, ways[1:]))


def _paths(roads: Roads, entry: str, inner: set[str]) -> Iterator[list[str]]:
    """Every way from ``entry`` over inner pieces to a road that leaves.

    A way passes a place twice only when it goes on there: two older joins can lie in each other, and a road then leads from the first
    to the second and through the first again. One that goes round and comes back would make a turn legal that is forbidden at the place.
    """
    stack = [([entry], frozenset((roads.end(entry),)), 0.0, 0.0, False)]
    while stack:
        path, passed, turned, most, twice = stack.pop()
        for following in sorted(roads.ways.get(path[-1], {})):
            leaves = following not in inner
            turn = turned + _turned(line_of(roads, path[-1]), line_of(roads, following)[:2] if leaves else line_of(roads, following))
            widest, again = max(most, abs(turn)), twice or (not leaves and roads.end(following) in passed)
            if (again and widest > _BACK_DEG) or following in path:
                continue
            if leaves:
                yield [*path, following]
            elif len(path) <= _PIECES_IN_A_ROW:
                stack.append(([*path, following], passed | {roads.end(following)}, turn, widest, again))


def _paths_round_about(roads: Roads, entry: str, inner: set[str]) -> list[list[str]]:
    """The shortest way to every road that leaves when a place may be passed again, but no piece of road, or a car turns back.

    Two older joins can lie in each other, and a road then goes from the first to the second and back: that is no turning round.
    """
    found: dict[str, list[str]] = {}
    seen, queue = {entry}, [[entry]]
    while queue:
        path = queue.pop(0)
        for following in sorted({**roads.ways.get(path[-1], {}), **roads.turn_arounds.get(path[-1], {})}):
            if following not in inner:
                found.setdefault(following, [*path, following])
            elif following not in seen:
                seen.add(following)
                queue.append([*path, following])
    return [path for path in found.values() if len({roads.end(name) for name in path[:-1]}) < len(path) - 1
            or path[-1] in roads.turn_arounds.get(path[-2], {})]


def _lanes_along(roads: Roads, path: list[str], *, change: bool) -> Iterator[tuple[int, int, int, str]]:
    """How the lanes of the first road of ``path`` come to lanes of its last: lane changes, first lane, last lane, class.

    Without ``change`` a class only follows the links; with it, it may change lanes on the pieces in between.
    """
    for lane, allowed in enumerate(roads.lanes[path[0]]):
        here = {(lane, name): 0 for name in allowed}
        for start, end in zip(path, path[1:]):
            there: dict[tuple[int, str], int] = {}
            for a, b in roads.ways.get(start, {}).get(end) or roads.turn_arounds[start][end]:
                for name in roads.links[start, a, end, b]:
                    if (a, name) in here:
                        there[b, name] = min(here[a, name], there.get((b, name), here[a, name]))
            if change and end != path[-1]:
                for (at, name), changes in list(there.items()):
                    for other, classes in enumerate(roads.lanes[end]):
                        if name in classes:
                            there[other, name] = min(changes + abs(other - at), there.get((other, name), 1 << 20))
            here = there
        for (to, name), changes in here.items():
            yield changes, lane, to, name


def _fork_lights(roads: Roads, members: set[str]) -> Point | None:
    """Where the road parts when a group is a fork and the lights of its branches: at the lights, not at the fork of the map. Not when the
    road would have to bend for it."""
    lit = members & roads.lights
    forks = members - lit
    if len(forks) != 1 or len(lit) < 2 or {roads.end(name) for name in roads.outgoing[next(iter(forks))]} != lit:
        return None
    where = sum(roads.place[node][0] for node in lit) / len(lit), sum(roads.place[node][1] for node in lit) / len(lit)
    lines = [line_of(roads, name) for name in roads.incoming[next(iter(forks))]]
    return where if all(heading_change(line, [line[-1], where]) < 30.0 for line in lines) else None


def _only_way(roads: Roads, name: str, other: str) -> bool:
    """Whether every car of one road goes on into the other, and no car comes into it from elsewhere."""
    return set(roads.ways.get(name, ())) == {other} and roads.feeders.get(other, set()) == {name}


def _crossed(roads: Roads, name: str, other: str) -> bool:
    """Whether others cross the way from one road into the next: they come from one side of it and leave on the other. The other direction
    of the same street only runs beside it."""
    node, begin = roads.end(name), direction_of(line_of(roads, name), True)
    ahead = (direction_of(line_of(roads, other), False) - begin) % 360.0

    def on_the_right(road: str, last: bool) -> bool:
        if roads.start(road) == roads.end(other) if last else roads.end(road) == roads.start(name):
            return roads.left_hand
        return 0.0 < (direction_of(line_of(roads, road), last) - begin) % 360.0 < ahead

    return any(on_the_right(start, True) != on_the_right(end, False) for start in roads.incoming.get(node, ()) if start != name
               for end in roads.ways.get(start, ()) if end != other)


def _take_over(roads: Roads, inner: set[str], entries: set[str], taken: set[str]) -> dict[str, tuple[str, float] | None]:
    """Draw a road on over the inner pieces that are only its own: up to its light in front of a junction, and back to the junction behind
    it. Such a piece is road (a lane begins there, or a crossing for others was there); a junction is only where roads meet.

    Not through a place where others cross the road: netconvert knows no conflict between two ways that meet outside their junction.
    And both directions of a street take a piece from the same side, or they would lie on each other: first come the roads that have
    their light there.

    ``taken``: pieces another road already lies on, as the branches of a fork whose road goes on to the lights. Returns where the pieces
    lie now, for ``Net.moved``.
    """
    at_a_light = {link[0] for link in roads.lit}
    now: dict[str, tuple[str, float] | None] = {}
    from_node: dict[str, str] = {}  # a piece that became road: the node where that road ended before
    exits = {other for name in inner | entries for other in roads.ways.get(name, ())} - inner

    def own_pieces(name: str, last: bool) -> list[str]:
        pieces = [name]
        while not (last and pieces[-1] in at_a_light):  # not beyond the first light
            onward = set(roads.ways.get(pieces[-1], ()) if last else roads.feeders.get(pieces[-1], ()))
            piece = next(iter(onward)) if len(onward) == 1 else ""
            way = (pieces[-1], piece) if last else (piece, pieces[-1])
            if piece not in inner or piece in pieces or not _only_way(roads, *way) or _crossed(roads, *way):
                break
            pieces.append(piece)
        return pieces[1:]

    rows = [(name, True, own_pieces(name, True)) for name in sorted(entries)] + [(name, False, own_pieces(name, False)) for name in sorted(exits)]
    for name, last, own in sorted(rows, key=lambda row: not (row[1] and row[2] and row[2][-1] in at_a_light)):
        pieces = [name]
        for piece in own:
            node = roads.start(piece) if last else roads.end(piece)
            back = [other for other in roads.outgoing.get(roads.end(piece), ()) if roads.end(other) == roads.start(piece)]
            if piece in taken or any(from_node.get(other, node) != node for other in back):
                break
            pieces.append(piece)
            taken.add(piece)
            from_node[piece] = node
        if len(pieces) < 2:
            continue
        even = len({roads.edges[piece].get("spreadType", "right") for piece in pieces}) == 1
        line: list[Point] = []
        for piece in pieces if last else pieces[::-1]:
            for point in line_of(roads, piece) if even else centre_line(roads, piece):
                if not line or math.dist(line[-1], point) > 0.05:
                    line.append(point)
        set_line(roads.edges[name], line)
        if not even:
            roads.edges[name].set("spreadType", "center")
        at = 0.0
        for piece in pieces if last else pieces[::-1]:
            now[piece] = name, at
            at += roads.length(piece)
    return now


def _link_element(kind: str, link: Link, **more: str) -> ET.Element:
    a, i, b, j = link
    return ET.Element(kind, {"from": a, "to": b, "fromLane": str(i), "toLane": str(j), **more})


def _join_places(net: Net, groups: list[set[str]], map_lights: MapLights | None, doubtful: _Doubtful) -> dict[str, Any]:
    roads = Roads(net.root)
    stop_lines = _up_to_its_stop_line(roads, map_lights, net.map_lines)
    report: dict[str, Any] = {"junctions_joined": len(groups), "nodes_joined": sum(map(len, groups))}
    wanted: dict[Link, frozenset[str]] = {}
    lit: set[Link] = set()
    gone: set[str] = set()
    entries: set[str] = set()
    for members in groups:
        links, inner, with_light = _ways_through(roads, members, stop_lines, doubtful)
        wanted.update(links)
        lit |= with_light if members & roads.lights else set()
        gone |= inner
        entries |= {name for node in members for name in roads.incoming.get(node, ())} - inner
    others = {link: classes for link, classes in roads.links.items() if link[0] not in entries and link[0] not in gone}
    wanted.update(others)
    lit |= roads.lit & others.keys()
    tell_ends(roads, sorted(set().union(*groups)))  # a join moves no stop line
    forks = [members for members in groups if _fork_lights(roads, members)]
    on_a_road = _take_over(roads, gone, entries, {name for members in forks for node in members for name in roads.outgoing[node]
                                                  if roads.end(name) in members})
    net.keep_ends()
    joins = ET.Element("nodes")
    for members in groups:
        row = ET.SubElement(joins, "join", nodes=" ".join(sorted(members)))
        where = _fork_lights(roads, members)
        if roads.left_hand and not where:  # netconvert 1.27.1 puts the junction 10^9 m away when it is not told where (osm_network)
            middle = [sum(values) / len(members) for values in zip(*(roads.place[node] for node in members))]
            row.set("x", f"{middle[0]:.2f}")
            row.set("y", f"{middle[1]:.2f}")
        if where:
            row.set("x", f"{where[0]:.2f}")
            row.set("y", f"{where[1]:.2f}")
            for name in roads.incoming[next(iter(members - roads.lights))]:  # the road in front of the fork goes on to the lights
                line = line_of(roads, name)
                set_line(roads.edges[name], [*line, (line[-1][0] + 0.99 * (where[0] - line[-1][0]), line[-1][1] + 0.99 * (where[1] - line[-1][1]))])
    tree = net.convert(patch=joins, patch_option="--node-files")
    if tree is None:
        return {"status": "blocked", "reason": "netconvert_could_not_join_the_junctions", "error": net.error, **report}

    def compare(roads_now: Roads) -> tuple[set[Link], set[Link], set[Link]]:
        have = roads_now.links
        return wanted.keys() - have.keys(), have.keys() - wanted.keys(), {
            link for link in wanted.keys() & have.keys() if wanted[link] != have[link] or (link in lit) != (link in roads_now.lit)}

    after = Roads(tree.getroot())
    lost, new, other = compare(after)
    report["links_set_by_hand"] = len(lost | new | other)
    if lost or new or other:
        patch = ET.Element("connections")
        for link in sorted(new | other):
            patch.append(_link_element("delete", link))
        for link in sorted(lost | other):
            whole = after.lanes[link[0]][link[1]] & after.lanes[link[2]][link[3]] if link[0] in after.edges and link[2] in after.edges \
                else wanted[link]
            patch.append(_link_element("connection", link, uncontrolled=str(link not in lit).lower(),
                                       **({} if whole == wanted[link] else {"allow": " ".join(sorted(wanted[link]))})))
        before, net.tree = net.tree, tree
        mended = net.convert(patch=patch, patch_option="--connection-files")
        net.tree = before
        if mended is None:
            return {"status": "blocked", "reason": "netconvert_could_not_set_the_links", "error": net.error, **report}
        tree = mended
        after = Roads(tree.getroot())
        lost, new, other = compare(after)
    sizes = {junction.get("id"): len(junction.findall("request")) for junction in tree.getroot().findall("junction")}
    report.update(links_lost=len(lost), links_new=len(new), links_with_other_classes=len(other),
                  largest_junction_links=max(sizes.values(), default=0))
    at = {name: number for number, members in enumerate(groups) for node in members
          for name in (*roads.incoming.get(node, ()), *roads.outgoing.get(node, ()))}
    large = {name for name, size in sizes.items() if size > LINK_LIMIT}
    wrong = {at[name] for link in lost | new | other for name in (link[0], link[2]) if name in at} | {
        at[name] for name in after.edges if name in at and {after.end(name), after.start(name)} & large}
    if lost or new or other or large:
        return {"status": "blocked", "reason": "junction_too_large" if large else "a_link_between_two_roads_changed", **report,
                "wrong_groups": [sorted(groups[number]) for number in sorted(wrong)],
                "examples": {"lost": sorted(lost)[:EXAMPLES], "new": sorted(new)[:EXAMPLES], "other": sorted(other)[:EXAMPLES]}}
    for members in groups:
        joined = [after.end(name) for node in sorted(members) for name in roads.incoming.get(node, ()) if name not in gone] + [
            after.start(name) for node in sorted(members) for name in roads.outgoing.get(node, ()) if name not in gone]
        net.made_of |= {node: set(members) for node in joined[:1]}
    net.moved(dict.fromkeys(gone) | on_a_road)
    net.take(tree)
    return {"status": "measured", **report}


def _united(groups: list[set[str]], found: Iterable[set[str]]) -> list[set[str]]:
    """The groups of both lists; those that share a node are one."""
    united: list[set[str]] = []
    for members in (*groups, *found):
        touching = [other for other in united if other & members]
        united = [other for other in united if other not in touching] + [set().union(members, *touching)]
    return sorted(united, key=sorted)


def join_all_places(net: Net, osm_file: Path | None = None) -> tuple[Net, dict[str, Any]]:
    """Join what is one place, look again, and start over with the larger groups until nothing is left to join.

    Every round starts from the network as it was before any join. A junction that was joined in an earlier round would count as
    one point, and a way straight across it could no longer be told from a way that turns back.
    """
    map_lights = MapLights(osm_file, net.root) if osm_file else None
    base = Roads(net.root)
    # A stop line or a crossing on the way to a junction does not make it wider.
    spread = {node: [point] if len(base.neighbours(node)) > 2 else [] for node, point in base.place.items()}
    groups: list[set[str]] = []
    left: list[list[str]] = []
    rounds: list[dict[str, Any]] = []
    two_lights: list[tuple[set[str], set[str]]] = []
    now, last, joined, doubtful = net, {"status": "no_effect"}, net.root, _Doubtful()
    for _number in range(ROUNDS):
        trial, doubtful = net.copy(), _Doubtful()
        if groups:
            last = _join_places(trial, groups, map_lights, doubtful)
            if last["status"] == "blocked" and last.get("wrong_groups"):
                left += last["wrong_groups"]
                groups = [members for members in groups if sorted(members) not in last["wrong_groups"]]
                rounds.append({"junctions_joined": last["junctions_joined"], "left_apart": last["wrong_groups"]})
                continue
            if last["status"] == "blocked":
                return net, last
            joined, merged = trial.root, merge_roads(trial)
            if merged["status"] == "blocked":
                return net, merged
        now = trial
        where = {node: [point for old in members for point in spread[old]] for node, members in (
            {node: {node} for node in base.place} | trial.made_of).items()}
        found, stays = _places_that_are_one(Roads(trial.root), where, map_lights, trial.made_of, two_lights, net.map_lines)
        rounds.append({"junctions_joined": len(groups), "nodes_joined": sum(map(len, groups)), "pieces_kept": dict(stays)})
        larger = _united(groups, ({old for node in members for old in trial.made_of.get(node, {node})} for members in found))
        larger = [members for members in larger if not any(members & set(other) for other in left)]
        if larger == groups:
            break
        groups = larger
    if osm_file and on_the_map(net.root) and last["status"] == "measured" and doubtful.ask(Path(osm_file), joined):
        trial = net.copy()
        by_the_map = _join_places(trial, groups, map_lights, doubtful)
        if by_the_map["status"] == "measured" and merge_roads(trial)["status"] != "blocked":
            now, last = trial, {**by_the_map, "ways_by_the_map": sorted(doubtful.lawful), "ways_the_map_forbids": sorted(doubtful.forbidden)}
    return now, {**last, "rounds": rounds, "junctions_left_apart": left,
                 "widest_m": round(max((max(math.dist(base.place[a], base.place[b]) for a in members for b in members)
                                        for members in groups), default=0.0), 1)}
