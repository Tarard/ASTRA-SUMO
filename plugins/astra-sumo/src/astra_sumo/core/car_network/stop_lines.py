"""The stop line stands where the map has it, and a junction holds no more road than its paths need.

A junction that was joined from several nodes is drawn round all of them, and the last metres of its roads are drawn into it. Cars then
wait far away from the place where they wait in reality, queue on less road than there is, and need four to seven seconds to leave a
junction that is ten metres wide. Here every road at a junction with a light gets the end it has on the street:

- **The map has a signal node for this direction on the road.** The stop line stands there. Of the 773 lanes of Hamburg with such a
  node (January 2027) the city's own stop line lies within 3 m of it at 90 %, within 8 m at 97 %. Where the node is a crossing, or the
  map has only a crossing with a light, the cars wait ``CROSSING_M`` before it. A road that runs over its stop line ends earlier, one
  that ends too early runs on along the map.
- **The map has neither.** The road runs on until one car length before the first path that another stream crosses or joins, never
  farther. Nobody can wait there in the way of others, and the city's own stop lines leave at least as much at 85 of 100 lanes.
- **A road that leaves** begins one car length behind the last path that crosses its way.

No road is made shorter but by a signal node of the map. A node is not the stop line of a road when another road enters before it (it
belongs to the junction behind), or when a road that the cars may take begins before it.

Every junction is accepted by itself: same links, no road shorter than asked, no corner in a lane, a shape that is one polygon, no
paths of one road that cross and no new waiting place on the path of others. One that fails keeps its old drawing and is named.
"""
from __future__ import annotations

import gzip
import itertools
import math
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import shapely
from pyproj import Transformer
from shapely.ops import substring

from ..osm_lanes import is_one_way, is_reversed
from ..split_junctions import _elements
from .model import CAR_M, EXAMPLES, LANE_WIDTH_M, Link, Net, Point, Roads, ends_at, moved_right, points_of, set_line, tell_ends, width_of
from .room import ROOM_M, room_behind

# The first path of another stream lies this far behind the city's own stop line, or farther, at 85 of 100 lanes of Hamburg's lights,
# and the last one this far before the place where the city lets a road begin at 95 of 100.
CLEAR_M = CAR_M
# Before a crossing with a light the cars wait. The stop-line nodes of Hamburg and Zurich stand 5.5 and 5.1 m before the next such crossing
# (median of 441 and 318), the city's own stop lines 5.9 m, and 4.9 m before a signal node that is the crossing itself. In the network that
# was made by hand for Ingolstadt lanes end 4.2 m earlier at such a node than at one that is only a signal.
CROSSING_M = 5.0
LOOK_M = 45.0  # a signal node farther from the end of a road belongs to another place
MOVE_M = 1.0  # less is the thickness of a stop line
ROUNDS = 8
_TRIES = 5
_ROADS = frozenset({"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street", "road"})
_RADIUS_M = {True: 6.0, False: 10.0}  # of a turn: a car can drive the first; a road that begins behind it may leave room for the second
_SLOPE = 8.0  # metres of road for one metre aside, as surface.SLOPE
_PATH_M = 2.4  # ground a car needs on a link, as in ends
_NEAR_M = 1.2  # two paths closer than this meet
_ROUGHLY_M = 10.0  # a stop-line node this much farther away is still the better one
_BESIDE_M = 10.0  # from the end of a road to its line on the map
_ALONG_DEG = 60.0
_BACK_DEG = 135.0
_ROUND_DEG = 150.0  # a car that turns round needs no room ahead
_BEND_DEG = 30.0  # the sharpest corner of a road that runs on
_SHARED_M2 = 1.0
_WAITING_M, _CAR_WIDTH_M = 5.0, 1.8  # of a car that waits inside a junction


class _Step(NamedTuple):
    """A node of the map on the way a road goes on."""

    node: str
    at: Point
    both_ways: bool  # the piece that leads here is a two-way road: its lanes lie beside its line


class _Signal(NamedTuple):
    """A light on a road: a stop line, or a crossing before which the cars wait."""

    heading: float  # of the traffic it is for
    told: bool  # the map says for which direction
    crossing: bool


def _heading(a: Point, b: Point) -> float:
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def _between(first: float, second: float) -> float:
    """Degrees between two directions, 0 to 180."""
    return abs((first - second + 180.0) % 360.0 - 180.0)


class _Map:
    """The car roads of an OSM file in the metres of a network, and the signal nodes that stand on them."""

    def __init__(self, osm_file: Path, root: ET.Element, in_use: set[str]) -> None:
        names, lon, lat, signals = [], [], [], {}
        self.ways: dict[str, list[str]] = {}
        self.both_ways: set[str] = set()
        self.onward: dict[bool, dict[str, dict[str, str]]] = {True: defaultdict(dict), False: defaultdict(dict)}  # with the traffic, against it
        self.signals: dict[str, list[_Signal]] = defaultdict(list)
        with (gzip.open(osm_file) if Path(osm_file).suffix == ".gz" else Path(osm_file).open("rb")) as stream:
            tags_of = {}
            for element in _elements(stream):
                tags = {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag")}
                name = element.get("id", "")
                if element.tag == "node":
                    names.append(name)
                    lon.append(float(element.get("lon", "0")))
                    lat.append(float(element.get("lat", "0")))
                    crossing = "traffic_signals" in {tags.get("crossing"), tags.get("traffic_signals")} or tags.get("crossing:signals") == "yes"
                    if tags.get("highway") == "traffic_signals" or (tags.get("highway") == "crossing" and crossing):
                        signals[name] = tags.get("traffic_signals:direction") or tags.get("direction") or "", crossing or tags.get("crossing", "no") != "no"
                elif element.tag == "way" and (name in in_use or tags.get("highway", "").removesuffix("_link") in _ROADS):
                    tags_of[name], self.ways[name] = tags, [node.get("ref", "") for node in element.findall("nd")]
        location = root.find("location")
        east, north = map(float, location.get("netOffset", "0,0").split(","))  # type: ignore[union-attr]
        x, y = Transformer.from_crs("EPSG:4326", location.get("projParameter"), always_xy=True).transform(lon, lat)  # type: ignore[union-attr]
        beside: dict[str, set[str]] = defaultdict(set)
        self.at: dict[str, Point] = {name: (a + east, b + north) for name, a, b in zip(names, x, y)}
        for way, nodes in self.ways.items():
            self.ways[way] = nodes = [node for node in nodes if node in self.at]
            for a, b in zip(nodes, nodes[1:]):
                beside[a].add(b)
                beside[b].add(a)
        for way, nodes in self.ways.items():
            one, back = is_one_way(tags_of[way]), is_reversed(tags_of[way])
            if not one and not back:
                self.both_ways.add(way)
            for a, b in zip(nodes, nodes[1:]):
                if not back:
                    self.onward[True][a][b] = self.onward[False][b][a] = way
                if not one:
                    self.onward[True][b][a] = self.onward[False][a][b] = way
            for number, node in enumerate(nodes):
                if node not in signals or len(nodes) < 2 or len(beside[node]) > 2:
                    continue  # at a junction itself a signal says that there is one, not where the cars wait
                direction, crossing = signals[node]
                before, after = self.at[nodes[max(number - 1, 0)]], self.at[nodes[min(number + 1, len(nodes) - 1)]]
                if not back and direction != "backward":
                    self.signals[node].append(_Signal(_heading(before, after), direction in ("forward", "both"), crossing))
                if not one and direction != "forward":
                    self.signals[node].append(_Signal(_heading(after, before), direction in ("backward", "both"), crossing))

    def way_on(self, ways: list[str], point: Point, heading: float, with_traffic: bool) -> list[_Step]:
        """The nodes of the map from the place beside ``point`` on in the direction ``heading``, straight on at every junction."""
        best: tuple[float, list[str], int, str] | None = None
        for way in ways:
            nodes = self.ways.get(way, [])
            for row in (nodes, nodes[::-1]):
                for number, (a, b) in enumerate(zip(row, row[1:])):
                    if b not in self.onward[with_traffic][a] or _between(_heading(self.at[a], self.at[b]), heading) > _ALONG_DEG:
                        continue
                    away = shapely.LineString([self.at[a], self.at[b]]).distance(shapely.Point(point))
                    if away < _BESIDE_M and (best is None or away < best[0] - 0.01):
                        best = away, row, number, way
            if best:
                break
        if best is None:
            return []
        _away, row, number, way = best
        steps = [_Step(row[number], self.at[row[number]], way in self.both_ways)]
        metres = -shapely.LineString([self.at[row[number]], self.at[row[number + 1]]]).project(shapely.Point(point))
        following: str | None = row[number + 1]
        while following is not None and metres < LOOK_M + 15.0:
            before = steps[-1]
            way = self.onward[with_traffic][before.node][following]
            metres += math.dist(before.at, self.at[following])
            steps.append(_Step(following, self.at[following], way in self.both_ways))
            here = _heading(before.at, steps[-1].at)
            turns = {node: _between(_heading(steps[-1].at, self.at[node]), here) for node in self.onward[with_traffic][following]
                     if node not in {step.node for step in steps}}
            following = min(turns, key=lambda node: (turns[node], node), default=None)
            if following is not None and turns[following] > _ALONG_DEG:
                following = None
        return steps

    def signal(self, step: _Step, heading: float) -> _Signal | None:
        """The signal at a node for traffic in this direction."""
        return max((signal for signal in self.signals.get(step.node, ()) if _between(signal.heading, heading) < _ALONG_DEG),
                   key=lambda signal: signal.told, default=None)

    def other_roads(self, before: _Step, step: _Step, after: _Step | None, into: bool) -> bool:
        """Whether another road comes into the way at a node, or leaves it. A road from the opposite direction does neither."""
        here = _heading(before.at, step.at)
        for node in self.onward[not into][step.node]:
            if node == before.node or (after is not None and node == after.node):
                continue
            way = _heading(self.at[node], step.at) if into else _heading(step.at, self.at[node])
            if _between(way, here) < _BACK_DEG:
                return True
        return False


def _middle(edge: ET.Element) -> list[Point]:
    """The middle of the lanes of a road, as they are drawn."""
    lanes = edge.findall("lane")
    right, left = points_of(lanes[0].get("shape", "")), points_of(lanes[-1].get("shape", ""))
    if len(right) == len(left):
        aside = (float(lanes[0].get("width") or LANE_WIDTH_M) - float(lanes[-1].get("width") or LANE_WIDTH_M)) / 4
        middle = [((x + u) / 2, (y + v) / 2) for (x, y), (u, v) in zip(right, left)]
        return moved_right(middle, aside) if len(lanes) > 1 and abs(aside) > 0.01 else middle
    return moved_right(right, (float(lanes[0].get("width") or LANE_WIDTH_M) - width_of(edge)) / 2)


class _Arm:
    """One road at a junction. Its line runs towards the junction and on into it; ``to`` is where the road is to end on it."""

    def __init__(self, roads: Roads, name: str, last: bool) -> None:
        self.name, self.last, self.width = name, last, width_of(roads.edges[name])
        self.middle = _middle(roads.edges[name]) if last else _middle(roads.edges[name])[::-1]
        self.line = shapely.LineString(self.middle)
        self.now = self.to = self.line.length
        (x, y), (u, v) = self.middle[-2:]
        metres = math.dist((x, y), (u, v)) or 1.0
        self.heading = _heading((x, y), (u, v))
        ends = [points_of(lane.get("shape", ""))[-1 if last else 0] for lane in roads.edges[name].findall("lane")]
        self.lanes = [((a - u) * (v - y) - (b - v) * (u - x)) / metres for a, b in ends]  # how far right of the line each lane lies
        self.stop = False

    def go_on(self, points: list[Point]) -> None:
        self.line = shapely.LineString([*self.middle, *points])

    def place(self, aside: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
        """A point where the road is to end, ``aside`` to the right, and the direction of the line there."""
        a, b = self.line.interpolate(max(self.to - 0.5, 0.0)), self.line.interpolate(max(self.to, 0.5))
        way = np.array([b.x - a.x, b.y - a.y]) / (a.distance(b) or 1.0)
        return np.array([b.x + aside * way[1], b.y - aside * way[0]]), way

    def ground(self, start: float, end: float) -> Any:
        return substring(self.line, start, end).buffer(self.width / 2 - 0.2, cap_style="flat") if end > start else shapely.Polygon()


def _curve(begin: np.ndarray, out: np.ndarray, lanes: int, end: np.ndarray, into: np.ndarray, lanes_after: int) -> shapely.LineString:
    """The path of a link from one lane end to the next, as netconvert draws it (NBNode::bezierControlPoints of SUMO 1.27)."""
    way = end - begin
    metres = float(np.hypot(*way))
    turn = math.degrees(math.atan2(out[0] * into[1] - out[1] * into[0], float(out @ into)))  # to the left: positive
    aside = math.degrees(math.atan2(out[0] * way[1] - out[1] * way[0], float(out @ way)))
    middle: list[np.ndarray] = []
    if metres < 0.1:
        pass
    elif abs(turn) < 45.0:
        bend = abs(aside - turn) / 45.0
        if max(abs(aside), abs(turn)) > 5.0 and not (bend > 0.5 and bend ** 2 / metres > 0.13):
            middle = [begin + out * min(5.0 * lanes, metres / 2), end - into * min(5.0 * lanes_after, metres / 2)]
    else:
        first, second = _to_the_corner(begin, out, end, into)
        least = min(1.0, metres / 2)
        if min(first, second) > -0.5 and max(first, second) > least:
            if min(first, second) <= least:
                middle = [begin + out * least, end - into * least]
            elif turn > 95.0 and max(first, second) > 20.0:
                middle = [begin + out * min(first / 1.2, metres / 1.8), end - into * min(second / 1.2, metres / 1.8)]
            else:
                middle = [begin + out * first]
    points = np.array([begin, *middle, end])
    share = np.linspace(0.0, 1.0, 25 if middle else 2)[:, None]
    order = len(points) - 1
    return shapely.LineString(sum(math.comb(order, number) * share ** number * (1 - share) ** (order - number) * point for number, point in enumerate(points)))


def _to_the_corner(begin: np.ndarray, out: np.ndarray, end: np.ndarray, into: np.ndarray) -> tuple[float, float]:
    """Metres from the end of a road to the corner where its direction meets that of the next road, and from there to where that begins."""
    cross = out[0] * into[1] - out[1] * into[0]
    if abs(cross) < 1e-6:
        return -math.inf, -math.inf
    way = end - begin
    return float(way[0] * into[1] - way[1] * into[0]) / cross, float(out[0] * way[1] - out[1] * way[0]) / cross


def _first_contact(path: shapely.LineString, others: Any) -> float:
    """Metres along a path until it meets the ground of others; infinite when it does not."""
    both = path.intersection(others)
    return math.inf if both.is_empty else min(path.project(shapely.Point(point)) for point in shapely.get_coordinates(both))


class _Junction:
    """The roads at one junction with their links, and how far each may run on."""

    def __init__(self, roads: Roads, node: str) -> None:
        self.roads, self.node = roads, node
        self.arms = {(name, last): _Arm(roads, name, last) for last, names in ((True, roads.incoming[node]), (False, roads.outgoing[node])) for name in names}
        self.links: list[Link] = [link for link, classes in roads.links.items() if classes and (link[0], True) in self.arms and not roads.turns_back(link[0], link[2])]
        self.refused: list[list[Any]] = []

    def paths(self) -> dict[Link, shapely.LineString]:
        found = {}
        for link in self.links:
            a, b = self.arms[link[0], True], self.arms[link[2], False]
            (begin, out), (end, back) = a.place(a.lanes[link[1]]), b.place(b.lanes[link[3]])
            found[link] = _curve(begin, out, len(a.lanes), end, -back, len(b.lanes))
        return found

    def corner_room(self, arm: _Arm) -> float:
        """How far a road may run on before one of its turns would be sharper than a car can drive."""
        room = math.inf
        for link in self.links:
            if arm.name != link[0 if arm.last else 2]:
                continue
            a, b = self.arms[link[0], True], self.arms[link[2], False]
            (begin, out), (end, back) = a.place(a.lanes[link[1]]), b.place(b.lanes[link[3]])
            turn = _between(_heading((0.0, 0.0), tuple(out)), _heading(tuple(back), (0.0, 0.0)))
            if turn < 45.0:
                way, along = end - begin, out if arm.last else -back
                room = min(room, float(way @ along) - max(CLEAR_M, 3.0 * abs(float(way[0] * along[1] - way[1] * along[0]))))
            elif turn < 170.0:
                room = min(room, _to_the_corner(begin, out, end, -back)[0 if arm.last else 1] - _RADIUS_M[arm.last] * math.tan(math.radians(turn / 2)))
        return room

    def road_room(self, arm: _Arm, paths: dict[Link, shapely.LineString]) -> float:
        """How far a road may run on before it meets the ground of another road or of cars that drive there."""
        others = [other.ground(max(other.to - 2 * LOOK_M, 0.0), other.to) for other in self.arms.values() if other.name != arm.name]
        others += [path.buffer(_PATH_M / 2, cap_style="flat") for link, path in paths.items() if arm.name != link[0 if arm.last else 2]]
        strip = arm.ground(arm.to, arm.line.length)
        both = strip.intersection(shapely.union_all(others))
        if both.area < 0.1:
            return arm.line.length - arm.to
        return min(arm.line.project(shapely.Point(point)) for point in shapely.get_coordinates(both)) - arm.to

    def crossing_room(self, arm: _Arm, paths: dict[Link, shapely.LineString]) -> float:
        """Metres from the end of a road to the first path of another stream on the way of its cars; for a road that leaves, from the last
        path that crosses the way into it to its beginning."""
        room = math.inf
        mine = [link for link in paths if arm.name == link[0 if arm.last else 2]]
        for link in mine:
            others = [path.buffer(_NEAR_M) for other, path in paths.items() if other[0] != link[0] and (arm.last or other[2] != link[2])]
            if others:
                room = min(room, _first_contact(paths[link] if arm.last else paths[link].reverse(), shapely.union_all(others)))
        return room

    def moved(self) -> bool:
        return any(arm.to != arm.now for arm in self.arms.values())

    def ahead(self, link: Link) -> float:
        """Metres between a stop line and the place where a car has to turn off, or where the next road begins: less than nothing when the
        car would have to go back. What is too sharp to drive counts as nothing."""
        a, b = self.arms[link[0], True], self.arms[link[2], False]
        (begin, out), (end, back) = a.place(a.lanes[link[1]]), b.place(b.lanes[link[3]])
        turn = _between(_heading((0.0, 0.0), tuple(out)), _heading(tuple(back), (0.0, 0.0)))
        if turn > _ROUND_DEG:
            return math.inf
        if turn < 45.0:
            way = end - begin
            return float(way @ out) - 3.0 * abs(float(way[0] * out[1] - way[1] * out[0]))
        return _to_the_corner(begin, out, end, -back)[0] - _RADIUS_M[True] * math.tan(math.radians(turn / 2)) / 2

    def leave_room_to_cross(self) -> None:
        """Where only others cross one road, both directions stop on their side of the crossing and begin again behind it."""
        for link in self.links:
            a, b = self.arms[link[0], True], self.arms[link[2], False]
            (begin, out), (end, _back) = a.place(), b.place()
            missing = CLEAR_M - float((end - begin) @ out)
            if a.stop and 0.0 < missing <= CLEAR_M and b.to - missing > CAR_M:
                b.to -= missing

    def keep_exits_behind(self) -> None:
        """A road that begins before the stop line of the cars that take it begins behind it instead. When no place on it will do, the road
        in front parts before its stop line: that cannot be drawn, and its end stays where it is."""
        for arm in self.arms.values():
            if not arm.stop or arm.to <= arm.now + MOVE_M:
                continue
            ends = {exit.name: exit.to for exit in self.arms.values() if not exit.last}
            for link in self.links:
                leaves = self.arms.get((link[2], False))
                if link[0] != arm.name or leaves is None:
                    continue
                while self.ahead(link) < 0.0 and leaves.to > max(leaves.now - LOOK_M, CAR_M):
                    leaves.to -= MOVE_M
                if self.ahead(link) < 0.0:
                    self.refused.append([self.node, arm.name, round(arm.to - arm.now, 1), "the road parts before its stop line"])
                    arm.stop, arm.to = False, arm.now
                    for name, to in ends.items():
                        self.arms[name, False].to = to
                    break

    def run_on(self) -> None:
        """Let the roads without a stop line of their own on the map run on, those that leave first."""
        for _turn in range(4):
            moved = 0.0
            for arm in sorted(self.arms.values(), key=lambda arm: (arm.last, arm.name)):
                if arm.stop or not any(arm.name == link[0 if arm.last else 2] for link in self.links):
                    continue
                paths = self.paths()
                room = min(self.crossing_room(arm, paths) - CLEAR_M, self.corner_room(arm), self.road_room(arm, paths), arm.line.length - arm.to)
                if room > MOVE_M:
                    arm.to += float(room)
                    moved = max(moved, room)
            if moved < MOVE_M:
                break


def _ways_of(edge: ET.Element) -> list[str]:
    """The ways of the map a road is made of, from its beginning to its end."""
    for param in edge.findall("lane")[-1].findall("param"):
        if param.get("key") == "origId":
            return [way.lstrip("-") for way in (param.get("value") or "").split()]
    return [edge.get("id", "").lstrip("-").split("#")[0]]


def _line_on(arm: _Arm, steps: list[_Step]) -> list[Point]:
    """Where the middle of the lanes runs on: along the map, and from where it lies now beside the line of the map to where the lanes of
    that road lie, over a few metres of road."""
    if len(steps) < 2:
        x, y = arm.middle[-1]
        way = math.radians(arm.heading)
        return [(x + LOOK_M * math.cos(way), y + LOOK_M * math.sin(way))]
    line = shapely.LineString([step.at for step in steps])
    end = shapely.Point(arm.middle[-1])
    start = line.project(end)
    points = [step.at for step in steps]
    a, b = line.interpolate(max(start - 0.5, 0.0)), line.interpolate(start + 0.5)
    now = ((end.x - a.x) * (b.y - a.y) - (end.y - a.y) * (b.x - a.x)) / (a.distance(b) or 1.0)  # right of the line of the map
    on = []
    for number, step in enumerate(steps[1:], 1):
        metres = line.project(shapely.Point(step.at)) - start
        if metres < 1.0:
            continue
        then = arm.width / 2 * (1 if arm.last else -1) if step.both_ways else 0.0
        aside = then + (now - then) * max(0.0, 1.0 - metres / (_SLOPE * abs(now - then) or 1.0))
        (x, y), (u, v) = points[number - 1], points[min(number + 1, len(points) - 1)]
        length = math.dist((x, y), (u, v)) or 1.0
        on.append((step.at[0] + aside * (v - y) / length, step.at[1] - aside * (u - x) / length))
    return on or [(end.x + LOOK_M * math.cos(math.radians(arm.heading)), end.y + LOOK_M * math.sin(math.radians(arm.heading)))]


def _find_stop(arm: _Arm, streets: _Map, ways: list[str]) -> None:
    """Set the end of a road to its stop line on the map, if it has one: the one nearest to where the road ends now, ahead or behind.

    A stop-line node goes before a crossing, which says only roughly where the cars wait. One without a direction counts where it stands
    nearer to this junction than to the one before.
    """
    found: list[tuple[float, float]] = []
    for with_traffic in (True, False):
        steps = streets.way_on(ways[::-1], arm.middle[-1], arm.heading + (0.0 if with_traffic else 180.0), with_traffic)
        for before, step, after in zip(steps, steps[1:], [*steps[2:], None]):
            at = arm.line.project(shapely.Point(step.at))
            if abs(at - arm.now) > LOOK_M or at < CAR_M:
                break
            signal = streets.signal(step, _heading(before.at, step.at) + (0.0 if with_traffic else 180.0))
            if signal and (signal.told or at > arm.now / 2):
                at -= CROSSING_M * signal.crossing
                found.append((abs(at - arm.now) + _ROUGHLY_M * signal.crossing, at))
                if with_traffic or not signal.crossing:
                    break
            if with_traffic and at > arm.now and streets.other_roads(before, step, after, into=True):
                break  # what stands behind a road that comes in is the stop line of both, or of the junction behind
    if found:
        arm.stop, arm.to = True, float(max(min(found)[1], min(CAR_M, arm.now)))


def _keep_room(arm: _Arm, roads: Roads) -> None:
    """Do not move a stop line back so far that two cars have no room between it and another light: that one cannot move (``room``)."""
    metres, piece = room_behind(roads, arm.name)
    if arm.to < arm.now and roads.start(piece) in roads.lights:
        arm.to = max(arm.to, arm.now - max(metres - ROOM_M, 0.0))


def _plan(roads: Roads, node: str, streets: _Map | None) -> _Junction:
    """Where every road at a junction is to end."""
    junction = _Junction(roads, node)
    for arm in junction.arms.values():
        ways = _ways_of(roads.edges[arm.name])
        arm.go_on(_line_on(arm, streets.way_on(ways[::-1] if arm.last else ways, arm.middle[-1], arm.heading, arm.last) if streets else []))
        if arm.last and streets:
            _find_stop(arm, streets, ways)
            _keep_room(arm, roads)
    if len(roads.neighbours(node)) < 3:
        junction.leave_room_to_cross()
    junction.keep_exits_behind()
    junction.run_on()
    for arm in junction.arms.values():
        if abs(arm.to - arm.now) <= MOVE_M:
            arm.to = arm.now
    return junction


def _make_junctions(roads: Roads) -> None:
    """Where one road simply goes on, netconvert sees no junction: it ends both parts where their borders meet, up to 30 m from where they
    are told. One centimetre more on the road in front makes it a junction (NBNode::isSimpleContinuation)."""
    for node in sorted(roads.incoming.keys() & roads.outgoing.keys()):
        incoming, outgoing = roads.incoming[node], roads.outgoing[node]
        if len(incoming) != len(outgoing) or len(incoming) > 2 or not any(end.told for end in ends_at(roads, node)):
            continue
        name = min(incoming)
        beside = {round(width_of(roads.edges[other]), 2) for other in (*outgoing, *roads.incoming[roads.start(name)])}
        lane = roads.edges[name].findall("lane")[0]
        more = next(number for number in range(10) if round(width_of(roads.edges[name]) + number / 100, 2) not in beside)
        lane.set("width", f"{float(lane.get('width') or LANE_WIDTH_M) + more / 100:.2f}")


def _draw(net: Net, junctions: list[_Junction]) -> ET.ElementTree | None:
    """The network with the roads at these junctions ended where the plan says, or None when netconvert fails."""
    trial = net.copy()
    roads = Roads(trial.root)
    nodes = {junction.node for junction in junctions}
    for element in roads.junctions:
        if element.get("id") in nodes and element.attrib.pop("customShape", None):
            element.attrib.pop("shape", None)  # drawn by hand for other ends
    tell_ends(roads, sorted(nodes))
    ends: dict[str, dict[bool, _Arm]] = defaultdict(dict)
    for junction in junctions:
        for arm in junction.arms.values():
            if arm.to != arm.now:
                ends[arm.name][arm.last] = arm
    for name, arms in ends.items():
        line = shapely.LineString(_middle(roads.edges[name]))
        begin, end = (min(arms[last].to - arms[last].now, 0.0) if last in arms else 0.0 for last in (False, True))
        points = [(x, y) for x, y in substring(line, -begin, line.length + end).coords]
        for last, arm in arms.items():
            if arm.to > arm.now:
                more = [(x, y) for x, y in substring(arm.line, arm.now, arm.to).coords][1:]
                points = [*points, *more] if last else [*more[::-1], *points]
        # A last piece of a few centimetres would give the links of the road a direction of its own.
        keep = [point for point in points[1:-1] if min(math.dist(point, points[0]), math.dist(point, points[-1])) > MOVE_M]
        set_line(roads.edges[name], [points[0], *keep, points[-1]])
        roads.edges[name].set("spreadType", "center")
    _make_junctions(roads)
    trial.keep_ends()
    return trial.convert()


def _forms(root: ET.Element, nodes: set[str]) -> dict[str, set[tuple[Any, ...]]]:
    """Paths inside junctions on which cars drive into each other: two paths of one road that cross (nobody yields), and a car that waits
    inside the junction with its tail on the path of those it waits for."""
    roads = Roads(root)
    inside = {lane.get("id", ""): points_of(lane.get("shape", "")) for edge in root.findall("edge") if edge.get("function") == "internal"
              for lane in edge.findall("lane")}
    rows, onward = defaultdict(list), {}
    for link in root.findall("connection"):
        name = f"{link.get('from')}_{link.get('fromLane')}"
        if name in inside:
            onward[name] = link.get("via", "")
        else:
            rows[name].append(link)
    found: dict[str, set[tuple[Any, ...]]] = {}
    for junction in roads.junctions:
        node = junction.get("id", "")
        if node not in nodes:
            continue
        links: list[tuple[Link, shapely.LineString | None, shapely.LineString | None]] = []
        for link in (link for lane in (junction.get("incLanes") or "").split() for link in rows[lane]):
            via, parts = link.get("via", ""), []
            while via in inside:
                parts.append(inside[via])
                via = onward.get(via, "")
            points = [point for part in parts for point in part]
            start = points_of(roads.edges[link.get("from", "")].findall("lane")[int(link.get("fromLane", "0"))].get("shape", ""))
            links.append(((link.get("from", ""), int(link.get("fromLane", "0")), link.get("to", ""), int(link.get("toLane", "0"))),
                          shapely.LineString(points) if len(points) > 1 else None,
                          shapely.LineString([*start, *parts[0]]) if parts else None))
        bad: set[tuple[Any, ...]] = set()
        for (a, path, _way), (b, other, _way_b) in itertools.combinations(links, 2):
            if a[0] == b[0] and a[1] != b[1] and a[2:] != b[2:] and path and other and path.crosses(other):
                bad.add(("two paths of one road cross", a, b))
        for request in junction.findall("request"):
            number, answer = int(request.get("index", "0")), request.get("response", "")[::-1]
            if request.get("cont") != "1" or number >= len(links) or links[number][2] is None:
                continue
            (a, _path, way) = links[number]
            car = substring(way, max(way.length - _WAITING_M, 0.0), way.length).buffer(_CAR_WIDTH_M / 2, cap_style="flat")
            if any(mark == "1" and other[0][0] != a[0] and other[1] and other[1].buffer(_CAR_WIDTH_M / 2, cap_style="flat").intersection(car).area > 0.5
                   for mark, other in zip(answer, links)):
                bad.add(("a car waits on the path of others", a))
        found[node] = bad
    return found


def _loops(junction: ET.Element) -> float:
    """The ground a junction covers in loops of its outline, beside its largest part."""
    points = points_of(junction.get("shape", ""))
    if len(points) < 3:
        return 0.0
    parts = [part.area for part in shapely.polygonize([shapely.union_all([shapely.LinearRing(points)])]).geoms]
    return sum(parts) - max(parts, default=0.0)


def _corner(line: list[Point], within_m: float) -> float:
    """The sharpest corner of a line in its last metres, in degrees."""
    way = shapely.LineString(line)
    part = list(substring(way, max(way.length - within_m, 0.0), way.length).coords)
    return max((_between(_heading(a, b), _heading(b, c)) for a, b, c in zip(part, part[1:], part[2:])), default=0.0)


def _on_each_other(junction: _Junction, roads: Roads) -> dict[tuple[str, str], float]:
    """Ground that two roads share near a junction."""
    grounds = {name: shapely.union_all([
        substring(line, max(line.length - 2 * LOOK_M, 0.0), line.length).buffer(float(lane.get("width") or LANE_WIDTH_M) / 2 - 0.1, cap_style="flat")
        for lane in roads.edges[name].findall("lane")
        for line in [shapely.LineString(points_of(lane.get("shape", ""))[:: 1 if last else -1])]]) for name, last in junction.arms}
    return {(a, b): area for a, b in itertools.combinations(sorted(grounds), 2) if (area := grounds[a].intersection(grounds[b]).area) > 0.0}


def _faults(junction: _Junction, before: Roads, after: Roads, forms: tuple[set[tuple[Any, ...]], set[tuple[Any, ...]]]) -> list[tuple[str, set[str]]]:
    """What is wrong with a junction as it is drawn now, and the roads it is wrong at."""
    faults: list[tuple[str, set[str]]] = []
    changed = {link for link, _classes in before.links.items() ^ after.links.items()} | (before.lit ^ after.lit)
    if changed := {link for link in changed if (link[0], True) in junction.arms}:
        return [("a link changed", {name for link in changed for name in (link[0], link[2])})]
    loops = [_loops(next(element for element in roads.junctions if element.get("id") == junction.node)) for roads in (before, after)]
    if loops[1] > max(loops[0], _SHARED_M2):
        faults.append(("the junction is no simple polygon", set()))
    for arm in junction.arms.values():
        lanes = [points_of(lane.get("shape", ""))[:: 1 if arm.last else -1] for lane in after.edges[arm.name].findall("lane")]
        planned, way = arm.place()
        if abs(float((np.mean([lane[-1] for lane in lanes], axis=0) - planned) @ way)) > MOVE_M:
            faults.append(("netconvert ends a road elsewhere", {arm.name}))
        more = arm.to - arm.now
        if more > MOVE_M and max(_corner(lane, more + 2.0) for lane in lanes) > max(
                _BEND_DEG, *(_corner(points_of(lane.get("shape", ""))[:: 1 if arm.last else -1], 2 * LOOK_M) for lane in before.edges[arm.name].findall("lane"))):
            faults.append(("a corner in a lane", {arm.name}))
    shared, was = _on_each_other(junction, after), _on_each_other(junction, before)
    for pair, area in shared.items():
        if area > was.get(pair, 0.0) + _SHARED_M2:
            faults.append(("two roads on the same ground", set(pair)))
    before_kinds, now_kinds = (Counter(form[0] for form in found) for found in forms)
    for form in sorted(forms[1] - forms[0]):
        if now_kinds[form[0]] > before_kinds[form[0]]:
            faults.append((form[0], {name for link in form[1:] for name in (link[0], link[2])}))
    return faults


def _sureness(arm: _Arm) -> int:
    return 2 if arm.stop else int(arm.last)


def draw_stop_lines(net: Net, osm_file: Path | None = None) -> dict[str, Any]:
    """Draw the roads at every junction with a light to their stop lines. Lanes, links and lights stay as they are."""
    roads = Roads(net.root)
    location = net.root.find("location")
    on_map = osm_file is not None and location is not None and location.get("projParameter", "!") != "!"
    streets = _Map(Path(osm_file), net.root, {way for edge in roads.edges.values() for way in _ways_of(edge)}) if on_map else None  # type: ignore[arg-type]
    junctions = [_plan(roads, node, streets) for node in sorted(roads.lights)]
    refused = [row for junction in junctions for row in junction.refused]
    wanted = [junction for junction in junctions if junction.moved()]
    report: dict[str, Any] = {"junctions": len(junctions), "map": "used" if streets else "none"}
    before = _forms(net.root, {junction.node for junction in wanted})
    tries: Counter[str] = Counter()
    for _round in range(ROUNDS):
        if not wanted:
            return {"status": "no_effect", **report, "refused": refused[:EXAMPLES]}
        tree = _draw(net, wanted)
        if tree is None:
            return {"status": "blocked", "reason": "netconvert_could_not_draw_the_stop_lines", "error": net.error, **report}
        after, now = Roads(tree.getroot()), _forms(tree.getroot(), {junction.node for junction in wanted})
        failed = False
        for junction in wanted:
            faults = _faults(junction, roads, after, (before[junction.node], now[junction.node]))
            if not faults:
                continue
            failed = True
            tries[junction.node] += 1
            moved = [arm for arm in junction.arms.values() if arm.to != arm.now]
            named = [arm for arm in moved if any(arm.name in names for _reason, names in faults)]
            # What is known least goes back first: where a road begins, where one without a stop line of its own ends, a stop line.
            guilty = [arm for arm in named or moved if _sureness(arm) == min(map(_sureness, named or moved))] if tries[junction.node] < _TRIES else moved
            refused += [[junction.node, arm.name, round(arm.to - arm.now, 1), faults[0][0], ("begin", "end", "stop line")[_sureness(arm)]] for arm in guilty]
            for arm in guilty:
                arm.to = arm.now
        if not failed:
            break
        wanted = [junction for junction in wanted if junction.moved()]
    else:
        return {"status": "blocked", "reason": "no_drawing_without_faults", **report, "refused": refused[:EXAMPLES]}
    net.take(tree)
    arms = [arm for junction in wanted for arm in junction.arms.values()]
    shorter = [[name, round(roads.length(name), 1), round(after.length(name), 1)] for name in after.edges
               if after.length(name) < roads.length(name) - MOVE_M and not any(arm.name == name and arm.to < arm.now for arm in arms)]
    report.update(junctions_drawn=len(wanted), stop_lines_on_the_map=sum(arm.stop for junction in junctions for arm in junction.arms.values()),
                  stop_lines_moved_back=sum(arm.last and arm.to < arm.now - MOVE_M for arm in arms),
                  roads_run_on=sum(arm.last and arm.to > arm.now + MOVE_M for arm in arms),
                  roads_begin_earlier=sum(not arm.last and arm.to > arm.now + MOVE_M for arm in arms),
                  other_roads_shorter=len(shorter), examples_shorter=shorter[:EXAMPLES],
                  refused_count=len(refused), refused=refused[:EXAMPLES], reasons=dict(Counter(" | ".join(row[3:5]) for row in refused)))
    return {"status": "measured", **report}
