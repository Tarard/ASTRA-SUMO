from __future__ import annotations

import copy
import functools
import math
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Any, NamedTuple

import shapely
from shapely.ops import nearest_points, substring

from ..command_runner import run_command
from ..network.network_layers import VEHICLE_LAYER_CLASSES
from ..osm_access import _permission_set

# One passenger car with its gap (5 m + 2.5 m), as split_junctions.SPLIT_EDGE_M.
CAR_M = 7.5
LANE_WIDTH_M = 3.2  # of a lane without a width of its own, as netconvert
MOTOR = frozenset(VEHICLE_LAYER_CLASSES) | {"private", "delivery", "moped", "emergency", "authority", "army", "vip"}
SLOW = ("pedestrian", "bicycle", "wheelchair", "scooter")
# A way back to the place a road came from that bends less than this is a loop round a block, not a turning round (lane_joins).
TURN_BACK_DEG = 150.0
_OWN_ENDS = "junctionsEndpointShape"  # of a net file: a road ends where its line ends, not where netconvert would cut it
_LOST_LIGHT = "dummy"  # netconvert's name for the light of a link that has none, though it should
_WORKED_OUT = frozenset({"via", "tl", "linkIndex", "linkIndex2", "dir", "state"})  # of a link in a net file, by netconvert
EXAMPLES = 20
ONE_POINT_M = 1.0  # roads that end this close together end at one point
_TOLD_M = 0.05  # an end this far from its node is the road's own; netconvert cuts the others itself
_LOOK_M = 12.0  # of a road, to see where it points
_TIP_M = 1.5  # a shorter first or last step of a line says nothing about its direction, but the stop line would turn with it
_ON_A_ROAD = 0.8  # of an old edge: so much of it lies on a road that it is part of it

Link = tuple[str, int, str, int]  # from edge, lane, to edge, lane
Point = tuple[float, float]


@functools.lru_cache(maxsize=None)  # a net has a few dozen of these texts, and every look at it asks for all lanes
def _classes(allow: str | None, disallow: str | None) -> frozenset[str]:
    return frozenset(_permission_set({key: text for key, text in (("allow", allow), ("disallow", disallow)) if text is not None})) & MOTOR


def classes_of(element: ET.Element) -> frozenset[str]:
    return _classes(element.get("allow"), element.get("disallow"))


def length_of(edge: ET.Element) -> float:
    return max((float(lane.get("length", "0")) for lane in edge.findall("lane")), default=0.0)


def take_out(root: ET.Element, elements: Collection[ET.Element]) -> None:
    """Take elements out of a net all at once. One by one every removal would look through the whole net."""
    if elements:
        root[:] = [element for element in root if element not in elements]


def cars_only(root: ET.Element) -> dict[str, int]:
    """Take out of a loaded net what only walkers and cycles use. Lanes are numbered again, links follow."""
    lane_shift: dict[str, dict[int, int]] = {}
    gone: set[str] = set()
    out: set[ET.Element] = set()
    removed: Counter[str] = Counter()
    for edge in root.findall("edge"):
        if edge.get("function") in {"crossing", "walkingarea"}:
            out.add(edge)
            gone.add(edge.get("id", ""))
            removed["crossings"] += edge.get("function") == "crossing"
            continue
        if edge.get("function") == "internal":
            continue
        lanes = edge.findall("lane")
        kept = [lane for lane in lanes if classes_of(lane)]
        if not kept:
            out.add(edge)
            gone.add(edge.get("id", ""))
            removed["edges_without_motor_vehicles"] += 1
            continue
        lane_shift[edge.get("id", "")] = {lanes.index(lane): number for number, lane in enumerate(kept)}
        for lane in lanes:
            if lane not in kept:
                edge.remove(lane)
                removed["pavements_and_cycle_lanes"] += 1
        for number, lane in enumerate(kept):
            lane.set("index", str(number))
            lane.set("id", f"{edge.get('id')}_{number}")
            denied = (_permission_set({}) - _permission_set(lane.attrib)) | set(SLOW)
            lane.attrib.pop("allow", None)
            lane.set("disallow", " ".join(sorted(denied)))
    kept_lanes = {edge.get("id", ""): [classes_of(lane) for lane in edge.findall("lane")]
                  for edge in root.findall("edge") if edge.get("id") in lane_shift}

    def shared_by(link: ET.Element, ends: list[int | None]) -> bool:
        """Whether some motor vehicle may use both lanes: two lanes can have nothing in common but the bicycle."""
        lanes = [kept_lanes.get(link.get(side, ""), []) for side in ("from", "to")]
        return not all(lanes) or bool(lanes[0][ends[0] or 0] & lanes[1][ends[1] or 0])

    for link in root.findall("connection"):
        ends = []
        for side in ("from", "to"):
            edge_id, lane = link.get(side, ""), int(link.get(f"{side}Lane", "0"))
            ends.append(None if edge_id in gone else lane_shift[edge_id].get(lane) if edge_id in lane_shift else lane)
        own = {"allow", "disallow"} & link.attrib.keys()
        if None in ends or (own and not classes_of(link)) or not shared_by(link, ends):
            out.add(link)
            removed["links_of_walkers_and_cycles"] += 1
            continue
        link.set("fromLane", str(ends[0]))
        link.set("toLane", str(ends[1]))
    take_out(root, out)
    lane_ids = {lane.get("id") for edge in root.findall("edge") for lane in edge.findall("lane")}
    for junction in root.findall("junction"):
        if junction.get("incLanes"):
            junction.set("incLanes", " ".join(name for name in junction.get("incLanes", "").split() if name in lane_ids))
    return dict(removed)


class Roads:
    """The edges of a net and how their lanes lead on."""

    def __init__(self, root: ET.Element) -> None:
        self.left_hand = root.get("lefthand", "false") in {"true", "1"}  # cars drive on the left, and lane 0 is the left one
        self.edges = {edge.get("id", ""): edge for edge in root.findall("edge") if not edge.get("function")}
        self.junctions = root.findall("junction")
        self.lanes = {name: [classes_of(lane) for lane in edge.findall("lane")] for name, edge in self.edges.items()}
        self.links: dict[Link, frozenset[str]] = {}  # with the classes that may take them
        self.lit: set[Link] = set()  # those with a light
        self.ways: dict[str, dict[str, set[tuple[int, int]]]] = defaultdict(lambda: defaultdict(set))  # without turn-arounds
        self.turn_arounds: dict[str, dict[str, set[tuple[int, int]]]] = defaultdict(lambda: defaultdict(set))
        self.feeders: dict[str, set[str]] = defaultdict(set)
        self.place: dict[str, tuple[float, float]] = {}
        self.lights: set[str] = set()
        self.tracks: set[str] = set()
        for junction in self.junctions:
            kind, name = junction.get("type") or "", junction.get("id", "")
            if kind == "internal":
                continue
            self.place[name] = float(junction.get("x", "0")), float(junction.get("y", "0"))
            if kind.startswith("traffic_light"):
                self.lights.add(name)
            elif kind.startswith("rail"):
                self.tracks.add(name)
        self.rings = [set((ring.get("nodes") or "").split()) for ring in root.findall("roundabout")]
        self.incoming: dict[str, list[str]] = defaultdict(list)
        self.outgoing: dict[str, list[str]] = defaultdict(list)
        for name, edge in self.edges.items():
            self.incoming[edge.get("to", "")].append(name)
            self.outgoing[edge.get("from", "")].append(name)
        for link in root.findall("connection"):
            start, end = link.get("from", ""), link.get("to", "")
            if start not in self.edges or end not in self.edges:
                continue
            a, b = int(link.get("fromLane", "0")), int(link.get("toLane", "0"))
            if link.get("tl", _LOST_LIGHT) != _LOST_LIGHT:
                self.lights.add(self.end(start))
                self.lit.add((start, a, end, b))
            classes = self.lanes[start][a] & self.lanes[end][b]
            if {"allow", "disallow"} & link.attrib.keys():
                classes &= classes_of(link)
            self.links[start, a, end, b] = classes
            if self.turns_back(start, end):
                self.turn_arounds[start][end].add((a, b))
            else:
                self.ways[start][end].add((a, b))
                self.feeders[end].add(start)

    def start(self, name: str) -> str:
        return self.edges[name].get("from", "")

    def end(self, name: str) -> str:
        return self.edges[name].get("to", "")

    def length(self, name: str) -> float:
        return length_of(self.edges[name])

    def turns_back(self, name: str, following: str) -> bool:
        """Whether a car that goes on from ``name`` into ``following`` turns round, back to where it came from."""
        return self.start(name) == self.end(following) and (
            heading_change(line_of(self, name), line_of(self, following)) >= TURN_BACK_DEG)

    def neighbours(self, node: str) -> set[str]:
        return ({self.start(name) for name in self.incoming.get(node, ())}
                | {self.end(name) for name in self.outgoing.get(node, ())}) - {node}

    def next_road(self, name: str) -> str | None:
        """The one road this one continues in lane by lane, whatever speed and lines say."""
        following = self.ways.get(name, {})
        if len(following) != 1:
            return None
        other, pairs = next(iter(following.items()))
        # A further link to a neighbouring lane is a lane change at the node, which one road allows anywhere. A link that not everybody
        # on both lanes may take is a turn restriction.
        same = (self.feeders[other] == {name} and pairs >= {(number, number) for number in range(len(self.lanes[name]))}
                and all(self.links[name, number, other, number] == mine & self.lanes[other][number]
                        for number, mine in enumerate(self.lanes[name]) if number < len(self.lanes[other]))
                and ["passenger" in lane for lane in self.lanes[name]] == ["passenger" in lane for lane in self.lanes[other]])
        return other if same else None

    def short_count(self, limit_m: float = CAR_M) -> int:
        return sum(self.length(name) < limit_m and any("passenger" in lane for lane in self.lanes[name]) for name in self.edges)


def attributes_of_links(root: ET.Element) -> dict[Link, dict[str, str]]:
    """What is written for every link that netconvert does not work out by itself: the lanes, and a shape, classes, a speed or a waiting
    place of its own. A link that is written anew needs all of it again."""
    return {(link.get("from", ""), int(link.get("fromLane", "0")), link.get("to", ""), int(link.get("toLane", "0"))):
            {key: value for key, value in link.attrib.items() if key not in _WORKED_OUT}
            for link in root.findall("connection") if not link.get("from", "").startswith(":")}


def points_of(text: str) -> list[Point]:
    return [(float(x), float(y)) for x, y, *_ in (point.split(",") for point in text.split())]


def side_of(line: list[Point], point: Point) -> float:
    """How far ``point`` lies to the right of ``line`` (to the left: negative)."""
    best = (math.inf, 0.0)
    for (ax, ay), (bx, by) in zip(line, line[1:]):
        length = math.hypot(bx - ax, by - ay)
        if not length:
            continue
        along = min(1.0, max(0.0, ((point[0] - ax) * (bx - ax) + (point[1] - ay) * (by - ay)) / length ** 2))
        away = math.dist(point, (ax + along * (bx - ax), ay + along * (by - ay)))
        right = ((point[0] - ax) * (by - ay) - (point[1] - ay) * (bx - ax)) / length
        best = min(best, (away, math.copysign(away, right)))
    return best[1]


def moved_right(line: list[Point], metres: float) -> list[Point]:
    moved = []
    for index, (x, y) in enumerate(line):
        before, after = line[max(index - 1, 0)], line[min(index + 1, len(line) - 1)]
        length = math.dist(before, after) or 1.0
        moved.append((x + metres * (after[1] - before[1]) / length, y - metres * (after[0] - before[0]) / length))
    return moved


def line_of(roads: Roads, name: str) -> list[Point]:
    """The line of an edge on the map, from node to node. Of a road of a few centimetres netconvert may write one point alone."""
    line = points_of(roads.edges[name].get("shape") or "")
    return line if len(line) > 1 else [roads.place[roads.start(name)], roads.place[roads.end(name)]]


def width_of(edge: ET.Element) -> float:
    return sum(float(lane.get("width") or LANE_WIDTH_M) for lane in edge.findall("lane"))


def other_direction(roads: Roads, name: str) -> str | None:
    """The road that leads back beside this one: on the same line of the map, or on one so near that the two would lie on each other with
    their lanes in the middle of their lines. A road on the other side of an island is a road of its own."""
    middle = shapely.LineString(line_of(roads, name)).interpolate(0.5, normalized=True)
    return next((other for other in roads.outgoing.get(roads.end(name), ()) if roads.end(other) == roads.start(name)
                 and shapely.LineString(line_of(roads, other)).distance(middle) < (width_of(roads.edges[name]) + width_of(roads.edges[other])) / 2), None)


def centre_line(roads: Roads, name: str) -> list[Point]:
    """The middle of the lanes of an edge: as they are drawn, and on to the nodes along the line of the map."""
    edge = roads.edges[name]
    outer = edge.findall("lane")[0]
    inwards = (float(outer.get("width") or LANE_WIDTH_M) - width_of(edge)) / 2
    lanes = shapely.LineString(moved_right(points_of(outer.get("shape", "")), -inwards if roads.left_hand else inwards))
    line = line_of(roads, name)
    middle = lanes.interpolate(0.5, normalized=True)
    line = shapely.LineString(moved_right(line, side_of(line, (middle.x, middle.y))))
    begin, end = (line.project(shapely.Point(point)) for point in (lanes.coords[0], lanes.coords[-1]))
    parts = [substring(line, 0.0, begin).coords if begin > 0.5 else [], lanes.coords,
             substring(line, end, line.length).coords if line.length - end > 0.5 else []]
    points: list[Point] = []
    for x, y in (point for part in parts for point in part):
        if not points or math.dist(points[-1], (x, y)) > 0.05:
            points.append((x, y))
    return points


def heading_change(before: list[Point], after: list[Point]) -> float:
    """Degrees between the end of one line and the start of the next, 0 to 180."""
    (ax, ay), (bx, by) = before[-2:]
    (cx, cy), (dx, dy) = after[:2]
    turn = math.degrees(math.atan2(by - ay, bx - ax) - math.atan2(dy - cy, dx - cx))
    return abs((turn + 180.0) % 360.0 - 180.0)


def direction_of(line: list[Point], last: bool) -> float:
    """Of a road at one end, pointing away from the node there, in degrees."""
    way = shapely.LineString(line[::-1] if last else line)
    (x, y), (u, v) = way.coords[0], way.interpolate(min(_LOOK_M, way.length)).coords[0]
    return math.degrees(math.atan2(v - y, u - x))


def set_line(edge: ET.Element, line: list[Point]) -> None:
    edge.set("shape", " ".join(f"{x:.2f},{y:.2f}" for x, y in line))


class End(NamedTuple):
    """One end of a road at a node."""

    road: str
    last: bool  # the end of the road, not its beginning
    cut_m: float  # between the end of the line and the lanes; negative: the lanes go beyond the line
    told: bool  # the line does not end at the node: the road has an end of its own


def ends_at(roads: Roads, node: str) -> list[End]:
    ends = []
    for last, names in ((True, roads.incoming.get(node, ())), (False, roads.outgoing.get(node, ()))):
        for name in names:
            line = line_of(roads, name)
            lanes = [points_of(lane.get("shape", ""))[-1 if last else 0] for lane in roads.edges[name].findall("lane")]
            middle = sum(x for x, _ in lanes) / len(lanes), sum(y for _, y in lanes) / len(lanes)
            at, before = (line[-1], line[-2]) if last else (line[0], line[1])
            drawn = shapely.LineString(line[::-1] if last else line)
            cut = drawn.project(shapely.Point(middle))
            if cut < 1e-6:
                cut = ((middle[0] - at[0]) * (before[0] - at[0]) + (middle[1] - at[1]) * (before[1] - at[1])) / (math.dist(at, before) or 1.0)
            ends.append(End(name, last, cut, math.dist(at, roads.place[node]) > 0.01))
    return ends


def _with_clear_ends(line: list[Point]) -> list[Point]:
    """Without the points that lie less than ``_TIP_M`` from an end."""
    return [line[0], *(point for point in line[1:-1] if min(math.dist(point, line[0]), math.dist(point, line[-1])) >= _TIP_M), line[-1]]


def tell_ends(roads: Roads, nodes: Iterable[str], cuts: dict[tuple[str, bool], float] | None = None) -> None:
    """Write the ends of all roads at ``nodes`` into their lines: where ``cuts`` says, else where they are drawn.

    All roads of a node have to be told: netconvert stretches a road without an end of its own that meets one with.
    """
    short: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for node in nodes:
        for end in ends_at(roads, node):
            cut = (cuts or {}).get((end.road, end.last), end.cut_m)
            short[end.road][end.last] = cut if end.told or abs(cut) > _TOLD_M else _TOLD_M
    for name, (begin, end) in short.items():
        line = _with_clear_ends(line_of(roads, name))
        for last, cut in ((False, begin), (True, end)):
            if cut < 0:  # the lanes go on beyond the line, straight on
                (x, y), (u, v) = line[-2:] if last else line[1::-1]
                more = -cut / (math.dist((x, y), (u, v)) or 1.0)
                line[-1 if last else 0] = u + more * (u - x), v + more * (v - y)
        whole = shapely.LineString(line)
        begin, end = max(begin, 0.0), max(end, 0.0)
        most = max(whole.length - 0.3, 0.0) / (begin + end or 1.0)
        begin, end = (begin, end) if most >= 1.0 else (begin * most, end * most)
        set_line(roads.edges[name], _with_clear_ends([(x, y) for x, y in substring(whole, begin, whole.length - end).coords]))


def _metre_of(line: shapely.LineString, point: Point, about: float, window_m: float = 80.0) -> float:
    """The metre of ``line`` beside ``point``, looked for round ``about``: a road may pass a point twice. Before the line: negative."""
    low, high = max(0.0, about - window_m), min(line.length, about + window_m)
    part = substring(line, low, high) if high > low else line
    metre = low + part.project(shapely.Point(point))
    for end, side, beside in ((0.0, -1.0, min(1.0, line.length / 2)), (line.length, 1.0, max(line.length - 1.0, line.length / 2))):
        if abs(metre - end) < 0.01:
            (x, y), (u, v) = line.interpolate(end).coords[0], line.interpolate(beside).coords[0]
            beyond = ((point[0] - x) * (x - u) + (point[1] - y) * (y - v)) / (math.dist((x, y), (u, v)) or 1.0)
            return end + side * max(0.0, beyond)
    return metre


def _corners(roads: Roads, end: End) -> list[Point]:
    """The two corners of a road where its line ends: the lanes lie to the right of the line, or to both sides."""
    edge, line = roads.edges[end.road], line_of(roads, end.road)
    (x, y), (u, v) = line[-2:] if end.last else line[:2]
    length = math.dist((x, y), (u, v)) or 1.0
    right = (v - y) / length, (x - u) / length
    width, (px, py) = width_of(edge), line[-1 if end.last else 0]
    sides = (-width / 2, width / 2) if edge.get("spreadType", "right") == "center" else (0.0, -width if roads.left_hand else width)
    return [(px + side * right[0], py + side * right[1]) for side in sides]


def _strips(roads: Roads, node: str, ends: list[End]) -> shapely.Polygon | None:
    """The ground between the roads at a node where every road only goes on into one other, each direction for itself."""
    onward = [(name, *roads.ways.get(name, {})) for name in roads.incoming.get(node, ())]
    if len(onward) != len(roads.outgoing.get(node, ())) or any(len(way) != 2 for way in onward) or len({way[-1] for way in onward}) < len(onward):
        return None
    corners = {(end.road, end.last): _corners(roads, end) for end in ends}
    strips = [shapely.MultiPoint(corners[name, True] + corners[other, False]).convex_hull.buffer(0.05, join_style="mitre") for name, other in onward]
    bridge = [shapely.LineString(nearest_points(strips[0], other)).buffer(0.05) for other in strips[1:] if not strips[0].intersects(other)]
    shape = shapely.union_all([*strips, *bridge])
    return shape if shape.geom_type == "Polygon" else None


def _copied(element: ET.Element) -> ET.Element:
    """As ``copy.deepcopy`` in half the time: that looks at every text of every attribute by itself."""
    new = ET.Element(element.tag, element.attrib)
    new.text, new.tail = element.text, element.tail
    new.extend([_copied(part) for part in element])
    return new


class Net:
    """The network on its way through the steps, with the place every old edge has in it."""

    def __init__(self, net_file: Path, work: Path, timeout_seconds: float) -> None:
        self.work, self.timeout_seconds = work, timeout_seconds
        self.tree = ET.parse(net_file)
        self.root = self.tree.getroot()
        self.places: dict[str, tuple[str, float, float] | None] = {}  # old edge: edge, from, to; None: inside a junction
        self.old_lanes: dict[str, list[Point]] = {}  # old edge: its right lane as it was drawn
        self.old_nodes: dict[str, tuple[str, str]] = {}  # old edge: where it began and ended
        self.made_of: dict[str, set[str]] = {}  # joined junction: the nodes it was joined from
        self.in_pieces: set[str] = set()  # edges of roads that are left in their pieces, because a merge changed a link
        self.map_lines: dict[str, list[Point]] = {}  # lines of the roads from node to node, before they ended where they are drawn
        self.begins: dict[str, str] = {}  # road that was cut in two (``exits``): its first part; what follows has the name of the road
        self.error = ""

    def copy(self) -> Net:
        other = copy.copy(self)
        other.take(ET.ElementTree(_copied(self.root)))
        other.places, other.made_of, other.in_pieces, other.begins = dict(self.places), dict(self.made_of), set(self.in_pieces), dict(self.begins)
        return other

    def start_places(self, roads: Roads) -> None:
        self.places = {name: (name, 0.0, roads.length(name)) for name in roads.edges}
        self.old_lanes = {name: points_of(edge.findall("lane")[0].get("shape", "")) for name, edge in roads.edges.items()}
        self.old_nodes = {name: (roads.start(name), roads.end(name)) for name in roads.edges}

    def old_edges(self, roads: Roads) -> dict[str, dict[str, Any]]:
        """Where every old edge lies now, for those that changed: from which metre to which of an ``edge``, or ``inside`` a junction.

        ``shift_m`` carries a position over: new position = ``shift_m`` + old position. It is below zero where the old edge began in what is now
        the junction. An edge that lies wholly in a junction has no position on a road: where it was the end or the beginning of one, ``edge``
        and ``at_m`` name the place where that road stops now. Where a road was cut an old edge can lie on two: the row is that of the one with
        the most of it, and ``also`` has the rows of the others."""
        rows: dict[str, dict[str, Any]] = {}
        pieces: dict[str, list[tuple[float, float, str]]] = defaultdict(list)

        def put(old: str, *places: tuple[str, float, float]) -> None:
            """``places``: a road and where the old edge begins and stops on it; the same for every part of a road that was cut."""
            on, off = [], []
            for name, begin, stop in places:
                length = roads.length(name)
                if begin >= length or stop <= 0.0:
                    off.append({"inside": "junction", "edge": name, "at_m": round(length, 2) if begin >= length else 0.0})
                elif len(places) > 1 or name != old or abs(begin) > 1.0 or abs(stop - length) > 1.0:
                    on.append({"edge": name, "from_m": round(max(begin, 0.0), 2), "to_m": round(min(stop, length), 2), "shift_m": round(begin, 2)})
            on.sort(key=lambda row: row["from_m"] - row["to_m"])
            if on:
                also = [row for row in on[1:] if row["to_m"] - row["from_m"] > 1.0]
                rows[old] = {**on[0], **({"also": also} if also else {})}
            elif off:
                rows[old] = next((row for row in reversed(off) if row["at_m"]), off[0])

        part_of = {node: joined for joined, members in self.made_of.items() for node in members}
        for old, now in self.places.items():
            if now is not None:
                pieces[now[0]].append((now[1], now[2], old))
            elif place := self._on_a_road(roads, old, {part_of.get(node, node) for node in self.old_nodes[old]}):
                put(old, place)
            else:
                rows[old] = {"inside": "junction"}
        for name, parts in pieces.items():
            line, at = self._whole(roads, name)
            reckoned = max(end for _start, end, _old in parts)
            for start, end, old in sorted(parts):
                # Metres reckoned from the lengths of the pieces are off by the junctions between them; the lines on the map are not.
                begin, stop = (_metre_of(line, point, metre / reckoned * line.length)
                               for point, metre in ((self.old_lanes[old][0], start), (self.old_lanes[old][-1], end)))
                put(old, *((part, *((metre - low) * roads.length(part) / (high - low) for metre in (begin, stop))) for part, low, high in at))
        return dict(sorted(rows.items()))

    def _whole(self, roads: Roads, name: str) -> tuple[shapely.LineString, list[tuple[str, float, float]]]:
        """The right lane of a road, over all its parts where it was cut; and where on this line each part begins and ends."""
        parts, points, at = [name], [], []
        while parts[0] in self.begins:
            parts.insert(0, self.begins[parts[0]])
        for part in parts:
            lane = points_of(roads.edges[part].findall("lane")[0].get("shape", ""))
            at.append((part, shapely.LineString([*points, lane[0]]).length if points else 0.0, shapely.LineString([*points, *lane]).length))
            points += lane
        return shapely.LineString(points), at

    def _on_a_road(self, roads: Roads, old: str, nodes: set[str]) -> tuple[str, float, float] | None:
        """The road at one of these junctions that an old edge lies on all the same, from which metre to which: a join took the piece for its
        own, and a later step drew the road back or on over it."""
        piece = shapely.LineString(self.old_lanes[old])
        for node in sorted(nodes) if piece.length > ONE_POINT_M else ():
            for name in (*roads.outgoing.get(node, ()), *roads.incoming.get(node, ())):
                lanes = [shapely.LineString(points_of(lane.get("shape", ""))) for lane in roads.edges[name].findall("lane")]
                line, share = lanes[0], roads.length(name) / lanes[0].length
                begin, stop = (_metre_of(line, point, 0.0 if roads.start(name) == node else line.length) for point in (piece.coords[0], piece.coords[-1]))
                low, high = max(begin, 0.0), min(stop, line.length)
                if high - low >= _ON_A_ROAD * piece.length:
                    middle = piece.interpolate(((low + high) / 2 - begin) / (stop - begin), normalized=True)
                    if min(lane.distance(middle) for lane in lanes) <= LANE_WIDTH_M / 2:
                        return name, begin * share, stop * share
        return None

    def moved(self, place: dict[str, tuple[str, float] | None]) -> None:
        """``place``: for edges that are no longer themselves, the edge they are part of and where they start on it."""
        for old, now in self.places.items():
            if now is not None and now[0] in place:
                target = place[now[0]]
                self.places[old] = None if target is None else (target[0], target[1] + now[1], target[1] + now[2])

    def convert(self, *options: str, patch: ET.Element | None = None, patch_option: str = "") -> ET.ElementTree | None:
        """The network through netconvert, or None with the reason in ``error``. The own network is not changed."""
        if self.root.get(_OWN_ENDS):
            self._settle_ends()
        tree = self._netconvert(self.tree, *options, patch=patch, patch_option=patch_option)
        return self._with_its_lights(tree) if tree is not None else None

    def _netconvert(self, net: ET.ElementTree, *options: str, patch: ET.Element | None, patch_option: str) -> ET.ElementTree | None:
        source, target = self.work.with_suffix(".in.xml"), self.work.with_suffix(".out.xml")
        net.write(source, encoding="utf-8", xml_declaration=True)
        command = ["netconvert", "--sumo-net-file", str(source), *options, "--output.original-names", "true",
                   "--output-file", str(target)]
        written = [source, target]
        if patch is not None:
            file = self.work.with_suffix(".patch.xml")
            ET.ElementTree(patch).write(file, encoding="utf-8", xml_declaration=True)
            command += [patch_option, str(file)]
            written.append(file)
        result = run_command(command, cwd=self.work.parent, timeout_seconds=self.timeout_seconds)
        tree = None
        if result.status == "pass" and target.is_file():
            tree = ET.parse(target)
        else:
            self.error = (result.stderr or result.error)[-800:]
        for file in written:
            file.unlink(missing_ok=True)
        return tree

    def _with_its_lights(self, tree: ET.ElementTree) -> ET.ElementTree | None:
        """The network with a new light where netconvert has dropped one.

        Where all links of a light are written anew, as in a join of a stop line with the junction behind it, netconvert 1.27.1 forgets its
        program. It writes ``tl="dummy"`` on the links then, and neither netconvert nor SUMO reads such a file. Told once more that these links
        have a light and that there is one at their junction, it makes a program for them."""
        dark = [link for link in tree.getroot().iter("connection") if link.get("tl") == _LOST_LIGHT]
        if not dark:
            return tree
        ends = {edge.get("id"): edge.get("to", "") for edge in tree.getroot().iter("edge")}
        patch = ET.Element("connections")
        for link in dark:
            for key in ("tl", "linkIndex", "linkIndex2"):
                link.attrib.pop(key, None)
            patch.append(ET.Element("connection", {**{key: value for key, value in link.attrib.items() if key not in _WORKED_OUT}, "uncontrolled": "false"}))
        return self._netconvert(tree, "--tls.set", ",".join(sorted({ends[link.get("from")] for link in dark})), patch=patch, patch_option="--connection-files")

    def keep_ends(self) -> None:
        """Let netconvert, now and in every later run, end a road where its line ends."""
        self.root.set(_OWN_ENDS, "true")

    def _settle_ends(self) -> None:
        """Three places where netconvert does not keep the ends of the roads by itself:

        - it stretches a road without an end of its own that meets one with: where one is told, all are;
        - where all roads of a node end at one point, the node lies there, and their ends are no longer told;
        - where a road simply goes on through a node (a foot crossing with a light), it does not look at the ends but cuts both
          directions where the edges of their lanes happen to meet, up to 86 m away: such a node gets its shape from us.
        """
        roads = Roads(self.root)
        ends = {node: ends_at(roads, node) for node in sorted(roads.incoming.keys() | roads.outgoing.keys())}
        told = {node: at for node, at in ends.items() if any(end.told for end in at)}
        # an end that is told already stays where it was put, wherever the lanes lie until netconvert draws them again
        tell_ends(roads, [node for node, at in told.items() if not all(end.told for end in at)],
                  {(end.road, end.last): 0.0 for at in told.values() for end in at if end.told})
        at_node = {junction.get("id"): junction for junction in self.root.findall("junction")}
        for node, at in told.items():
            points = [line_of(roads, end.road)[-1 if end.last else 0] for end in at]
            junction = at_node[node]
            if max(math.dist(point, points[0]) for point in points) <= ONE_POINT_M:
                x, y = (sum(values) / len(points) for values in zip(*points))
                junction.set("x", f"{x:.2f}")
                junction.set("y", f"{y:.2f}")
                junction.attrib.pop("customShape", None)
                for end in at:
                    line = line_of(roads, end.road)
                    line[-1 if end.last else 0] = round(x, 2), round(y, 2)
                    set_line(roads.edges[end.road], line)
            elif (shape := _strips(roads, node, at)) is not None:
                junction.set("shape", " ".join(f"{x:.2f},{y:.2f}" for x, y in shape.exterior.coords[:-1]))
                junction.set("customShape", "true")

    def take(self, tree: ET.ElementTree) -> None:
        self.tree, self.root = tree, tree.getroot()
