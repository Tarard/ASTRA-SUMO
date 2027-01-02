from __future__ import annotations

import copy
import math
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import shapely
from shapely.ops import substring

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
EXAMPLES = 20

Link = tuple[str, int, str, int]  # from edge, lane, to edge, lane
Point = tuple[float, float]


def classes_of(element: ET.Element) -> frozenset[str]:
    return frozenset(_permission_set(element.attrib)) & MOTOR


def length_of(edge: ET.Element) -> float:
    return max((float(lane.get("length", "0")) for lane in edge.findall("lane")), default=0.0)


def cars_only(root: ET.Element) -> dict[str, int]:
    """Take out of a loaded net what only walkers and cycles use. Lanes are numbered again, links follow."""
    lane_shift: dict[str, dict[int, int]] = {}
    gone: set[str] = set()
    removed: Counter[str] = Counter()
    for edge in list(root.findall("edge")):
        if edge.get("function") in {"crossing", "walkingarea"}:
            root.remove(edge)
            gone.add(edge.get("id", ""))
            removed["crossings"] += edge.get("function") == "crossing"
            continue
        if edge.get("function") == "internal":
            continue
        lanes = edge.findall("lane")
        kept = [lane for lane in lanes if classes_of(lane)]
        if not kept:
            root.remove(edge)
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

    for link in list(root.findall("connection")):
        ends = []
        for side in ("from", "to"):
            edge_id, lane = link.get(side, ""), int(link.get(f"{side}Lane", "0"))
            ends.append(None if edge_id in gone else lane_shift[edge_id].get(lane) if edge_id in lane_shift else lane)
        own = {"allow", "disallow"} & link.attrib.keys()
        if None in ends or (own and not classes_of(link)) or not shared_by(link, ends):
            root.remove(link)
            removed["links_of_walkers_and_cycles"] += 1
            continue
        link.set("fromLane", str(ends[0]))
        link.set("toLane", str(ends[1]))
    lane_ids = {lane.get("id") for edge in root.findall("edge") for lane in edge.findall("lane")}
    for junction in root.findall("junction"):
        if junction.get("incLanes"):
            junction.set("incLanes", " ".join(name for name in junction.get("incLanes", "").split() if name in lane_ids))
    return dict(removed)


class Roads:
    """The edges of a net and how their lanes lead on."""

    def __init__(self, root: ET.Element) -> None:
        self.edges = {edge.get("id", ""): edge for edge in root.findall("edge") if not edge.get("function")}
        self.lanes = {name: [classes_of(lane) for lane in edge.findall("lane")] for name, edge in self.edges.items()}
        self.links: dict[Link, frozenset[str]] = {}  # with the classes that may take them
        self.ways: dict[str, dict[str, set[tuple[int, int]]]] = defaultdict(lambda: defaultdict(set))  # without turn-arounds
        self.turn_arounds: dict[str, dict[str, set[tuple[int, int]]]] = defaultdict(lambda: defaultdict(set))
        self.feeders: dict[str, set[str]] = defaultdict(set)
        self.place: dict[str, tuple[float, float]] = {}
        self.lights: set[str] = set()
        self.tracks: set[str] = set()
        for junction in root.findall("junction"):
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
            if link.get("tl"):
                self.lights.add(self.end(start))
            a, b = int(link.get("fromLane", "0")), int(link.get("toLane", "0"))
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
        # A further link to a neighbouring lane is a lane change at the node, which one road allows anywhere.
        same = (self.feeders[other] == {name} and pairs >= {(number, number) for number in range(len(self.lanes[name]))}
                and ["passenger" in lane for lane in self.lanes[name]] == ["passenger" in lane for lane in self.lanes[other]])
        return other if same else None

    def short_count(self, limit_m: float = CAR_M) -> int:
        return sum(self.length(name) < limit_m and any("passenger" in lane for lane in self.lanes[name]) for name in self.edges)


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
    """The line of an edge on the map, from node to node."""
    return points_of(roads.edges[name].get("shape") or "") or [roads.place[roads.start(name)], roads.place[roads.end(name)]]


def width_of(edge: ET.Element) -> float:
    return sum(float(lane.get("width") or LANE_WIDTH_M) for lane in edge.findall("lane"))


def centre_line(roads: Roads, name: str) -> list[Point]:
    """The middle of the lanes of an edge: as they are drawn, and on to the nodes along the line of the map."""
    edge = roads.edges[name]
    right = edge.findall("lane")[0]
    shape = points_of(right.get("shape", ""))
    lanes = shapely.LineString(moved_right(shape, (float(right.get("width") or LANE_WIDTH_M) - width_of(edge)) / 2))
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


def set_line(edge: ET.Element, line: list[Point]) -> None:
    edge.set("shape", " ".join(f"{x:.2f},{y:.2f}" for x, y in line))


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


class Net:
    """The network on its way through the steps, with the place every old edge has in it."""

    def __init__(self, net_file: Path, work: Path, timeout_seconds: float) -> None:
        self.work, self.timeout_seconds = work, timeout_seconds
        self.tree = ET.parse(net_file)
        self.root = self.tree.getroot()
        self.places: dict[str, tuple[str, float, float] | None] = {}  # old edge: edge, from, to; None: inside a junction
        self.old_lanes: dict[str, list[Point]] = {}  # old edge: its right lane as it was drawn
        self.made_of: dict[str, set[str]] = {}  # joined junction: the nodes it was joined from
        self.in_pieces: set[str] = set()  # edges of roads that are left in their pieces, because a merge changed a link
        self.error = ""

    def copy(self) -> Net:
        other = copy.copy(self)
        other.take(copy.deepcopy(self.tree))
        other.places, other.made_of, other.in_pieces = dict(self.places), dict(self.made_of), set(self.in_pieces)
        return other

    def start_places(self, roads: Roads) -> None:
        self.places = {name: (name, 0.0, roads.length(name)) for name in roads.edges}
        self.old_lanes = {name: points_of(edge.findall("lane")[0].get("shape", "")) for name, edge in roads.edges.items()}

    def old_edges(self, roads: Roads) -> dict[str, dict[str, Any]]:
        """Where every old edge lies now, for those that changed: ``inside`` a junction, or from which metre to which of an
        ``edge``. ``shift_m`` carries a position over: new position = ``shift_m`` + old position. It is below zero where the old edge
        began in what is now the junction."""
        rows: dict[str, dict[str, Any]] = {}
        pieces: dict[str, list[tuple[float, float, str]]] = defaultdict(list)
        for old, now in self.places.items():
            if now is None:
                rows[old] = {"inside": "junction"}
            else:
                pieces[now[0]].append((now[1], now[2], old))
        for name, parts in pieces.items():
            line = shapely.LineString(points_of(roads.edges[name].findall("lane")[0].get("shape", "")))
            length, reckoned = roads.length(name), max(end for _start, end, _old in parts)
            for start, end, old in sorted(parts):
                # Metres reckoned from the lengths of the pieces are off by the junctions between them; the lines on the map are not.
                begin, stop = (_metre_of(line, point, metre / reckoned * line.length) * length / line.length
                               for point, metre in ((self.old_lanes[old][0], start), (self.old_lanes[old][-1], end)))
                if name != old or abs(begin) > 1.0 or abs(stop - length) > 1.0:
                    rows[old] = {"edge": name, "from_m": round(min(max(begin, 0.0), length), 2),
                                 "to_m": round(min(max(stop, 0.0), length), 2), "shift_m": round(begin, 2)}
        return dict(sorted(rows.items()))

    def moved(self, place: dict[str, tuple[str, float] | None]) -> None:
        """``place``: for edges that are no longer themselves, the edge they are part of and where they start on it."""
        for old, now in self.places.items():
            if now is not None and now[0] in place:
                target = place[now[0]]
                self.places[old] = None if target is None else (target[0], target[1] + now[1], target[1] + now[2])

    def convert(self, *options: str, patch: ET.Element | None = None, patch_option: str = "") -> ET.ElementTree | None:
        """The network through netconvert, or None with the reason in ``error``. The own network is not changed."""
        source, target = self.work.with_suffix(".in.xml"), self.work.with_suffix(".out.xml")
        self.tree.write(source, encoding="utf-8", xml_declaration=True)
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

    def take(self, tree: ET.ElementTree) -> None:
        self.tree, self.root = tree, tree.getroot()


