"""The map of a build, read in the coordinates of its network: where every road of the network lies on it, where the map lets it
lead at its end, and how its lanes are painted there.

Each rule that asks the map asks it here. A road of the network is found on the ways it was made of (``origId``), by the pieces that
run beside it in its direction. From the end of a road ``exits`` follows the map through the junction, over the nodes and ways that a
join has swallowed: one-way roads, closed roads and turn restrictions hold, every class of vehicles has its own answer, and the way
stays on the ground between the ends of the roads. Who may use a road of the network is taken from the network itself; only for the
pieces that are in no road any more the tags tell it.
"""
from __future__ import annotations

import gzip
import heapq
import itertools
import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import shapely
from pyproj import Transformer

from ..lane_joins import MAIN_ROADS, STRAIGHT_ON_DEG
from ..osm_access import _MODE_KEYS, CLOSING_WORDS
from ..osm_lanes import _lanes_towards, car_lane_arrows, is_one_way, is_reversed, lane_arrows
from ..split_junctions import _elements
from .model import CAR_M, MOTOR, TURN_BACK_DEG, Point, Roads, points_of

CAR = "passenger"
_ROADS = MAIN_ROADS | {"unclassified", "residential", "living_street", "road", "service"}
_SHUT = frozenset({"no", "bus", "psv"})
# Who may drive there only to get to a place on the way itself: it is no way through a junction to another street.
_NOT_THROUGH = frozenset({"destination", "customers", "private", "permit", "residents"})
# An edge lies on a piece of a way that runs within so many metres and degrees of it and does not end before it.
_BESIDE_M, _ALONG_DEG, _PAST_M = 14.0, 40.0, 1.0
_STEP_M = 6.0
# The map may draw a road before a junction as several roads side by side; they part at most so far before its end.
_PARTS_M = 60.0
# What a joined junction may have swallowed of a road before the stop line.
STOP_LINE_M = 20.0
# A road that leaves a junction and is shorter than this lies inside it (``places.GAP_M``).
_INSIDE_M = 15.0
# A way through a junction keeps this close to the ground between the ends of its roads. With less, ways straight on are lost; with more,
# only turnings back over the yards beside the junction are added. And a restriction makes the way to a road longer by 25 m at most where a
# slip road leads there, by 34 m or more where one would have to drive on and come back (Hamburg, Zurich, Ingolstadt, January 2027).
_AROUND_M = 30.0
# The order of the roads round a junction is taken so far out on each of them. Between 5 m and 40 m it is the same for all but 10 of 11,000
# approaches (Hamburg, Zurich, Ingolstadt, January 2027).
_OUT_M = 20.0
# The arrows from left to right, and the turn each stands for, in degrees to the right.
ARROWS = {"sharp_left": -135.0, "left": -90.0, "slight_left": -40.0, "through": 0.0, "slight_right": 40.0, "right": 90.0, "sharp_right": 135.0}
_ALSO = {"next_left": "left", "next_right": "right"}
# Which restrictions count: none, those that forbid a turn, or also those that allow only one.
NONE, NO, ALL = range(3)

Arrival = tuple[str, bool, int]  # a way, whether driven against its direction, and the number of the node on it that is reached
Kinds = frozenset[str]  # classes of vehicles


def _heading(start: Point, end: Point) -> float:
    return math.degrees(math.atan2(end[0] - start[0], end[1] - start[1]))


def _bend(before: float, after: float) -> float:
    """Degrees from one heading to another: to the right positive, to the left negative."""
    return (after - before + 180.0) % 360.0 - 180.0


def _first_turn(turned: Sequence[float]) -> float:
    """The first real turn of a way, from the degrees turned up to each of its nodes: as far as it goes to one side before it turns back to the
    other by more than it takes for a turn. Without that, all of it."""
    furthest = 0.0
    for turn in turned:
        if abs(furthest) > STRAIGHT_ON_DEG and abs(turn - furthest) > STRAIGHT_ON_DEG and (turn - furthest) * furthest < 0.0:
            return furthest
        if abs(turn) > abs(furthest):
            furthest = turn
    return turned[-1]


def _end_heading(line: Sequence[Point]) -> float:
    """The heading at the end of a line, over the length of a car: its last piece may be a few centimetres in any direction."""
    left = CAR_M
    for start, stop in zip(line[-2::-1], line[:0:-1]):
        length = math.dist(start, stop)
        if length >= left:
            share = left / length
            return _heading((stop[0] + (start[0] - stop[0]) * share, stop[1] + (start[1] - stop[1]) * share), line[-1])
        left -= length
    return _heading(line[0], line[-1])


class Ban(NamedTuple):
    """A turn restriction: who comes over ``ways``, the last of them left at ``node`` if one is named, may not go on to ``to``, or may
    go on to nothing else. ``relation``: its number on the map."""
    ways: tuple[str, ...]
    node: str
    to: str
    only: bool
    kinds: Kinds
    relation: str

    def counts(self, level: int) -> bool:
        return level > (NO if self.only else NONE)


class Paint(NamedTuple):
    """The arrows of an approach, from the left for every car lane; whether they state all ways on: every car lane has one, and there is one for
    every lane of the road; all arrows, also of the lanes that are closed to cars; the way they are on, and its tag ``turn:lanes``."""
    arrows: list[list[str]]
    complete: bool
    every: frozenset[str]
    way: str
    text: str


class Went(NamedTuple):
    """The way a search went for one class of vehicles: for every node it came to the one before and the metres driven, and for every road
    the last node before it and the first one on it."""
    kind: str
    nodes: dict[Arrival, tuple[Arrival | None, float]]
    roads: dict[str, tuple[Arrival, Arrival]]

    def to(self, at: Arrival | None) -> list[Arrival]:
        """The nodes passed on the way to one, and that one."""
        row = []
        while at is not None:
            row.append(at)
            at = self.nodes[at][0]
        return row[::-1]


def _names_of(kind: str) -> tuple[str, ...]:
    """The names a class of vehicles goes by in OSM, from general to specific."""
    return ("access", "vehicle", "motor_vehicle", *_MODE_KEYS.get(kind, ("motorcar",)))


def _banned(tags: Mapping[str, str]) -> dict[str, set[str]]:
    """What a restriction says, with the classes it says it to.

    One for a class of its own (``restriction:bus``) comes before the general one, and ``except`` takes classes out of that. One for some
    hours (``restriction:conditional``) is not read: the network has no clock."""
    found: dict[str, set[str]] = defaultdict(set)
    spared = set((tags.get("except") or "").replace(" ", "").split(";"))
    for kind in MOTOR:
        names = (*_names_of(kind), kind)
        own = next((f"restriction:{name}" for name in reversed(names) if f"restriction:{name}" in tags), "")
        value = tags.get(own) if own else None if spared & set(names) else tags.get("restriction")
        if value:
            found[value].add(kind)
    return found


def _open_by_tags(tags: Mapping[str, str], backward: bool) -> Kinds:
    """The classes that may drive a way in one direction by its tags. Where cars may, all may: the network takes over no ban for
    lorries or mopeds alone. Where they may not, those may that a tag of their own lets in."""
    against = backward if is_one_way(tags) else is_reversed(tags) and not backward
    side = ":backward" if backward else ":forward"

    def may(kind: str) -> bool:
        return next((tags[key] for name in reversed(_names_of(kind)) for key in (name + side, name) if key in tags), "") not in _SHUT | CLOSING_WORDS.keys()

    return frozenset() if against else MOTOR if may(CAR) else frozenset(filter(may, MOTOR))


def _ways_of(edge: ET.Element) -> list[str]:
    """The ways of the map an edge was made of, in driving order."""
    texts = [param.get("value", "") for lane in edge.findall("lane") for param in lane.findall("param") if param.get("key") == "origId"]
    return list(dict.fromkeys(" ".join(texts).split() or [re.sub(r"^-|#.*$", "", edge.get("id", ""))]))


def _along(line: Sequence[Point]) -> tuple[np.ndarray, np.ndarray]:
    """Points along a line, one in the middle of every step, and the headings there."""
    drawn = shapely.LineString(line)
    count = max(3, int(drawn.length // _STEP_M) + 1)
    where = (np.arange(count) + 0.5) * drawn.length / count
    points, before, after = (shapely.get_coordinates(shapely.line_interpolate_point(drawn, np.clip(where + aside, 0.0, drawn.length))) for aside in (0.0, -0.5, 0.5))
    return points, np.degrees(np.arctan2(*(after - before).T))


def _read_arrows(lane: Iterable[str]) -> list[str]:
    """The arrows of a lane that name a turn; a lane that is to merge with the next one has none."""
    return [arrow for arrow in (_ALSO.get(name, name) for name in lane) if arrow in ARROWS or arrow == "reverse"]


def on_the_map(root: ET.Element) -> bool:
    """Whether a network says where on the earth it lies."""
    location = root.find("location")
    return location is not None and location.get("projParameter", "").startswith("+")


class StreetMap:
    """The roads of an OSM file in the coordinates of a network, and where the edges of the network lie on them."""

    def __init__(self, osm_file: Path, root: ET.Element, roads: Roads) -> None:
        self.roads = roads
        self.left_hand = root.get("lefthand", "false").lower() in {"true", "1", "yes"}
        self.by_the_hour: dict[str, str] = {}  # restrictions for some hours only
        self.ways_of = {name: _ways_of(edge) for name, edge in roads.edges.items()}
        self._read(Path(osm_file), root, {way for ways in self.ways_of.values() for way in ways})
        self.ways_of = {name: [way for way in ways if way in self.nodes] for name, ways in self.ways_of.items()}
        self._on_node: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for way, nodes in self.nodes.items():
            for number, node in enumerate(nodes):
                self._on_node[node].append((way, number))
        lanes = {name: edge.findall("lane") for name, edge in roads.edges.items()}
        self._line = {name: points_of(row[len(row) // 2].get("shape", "")) for name, row in lanes.items()}  # of the middle lane
        self.ends = {name: _end_heading(line) for name, line in self._line.items()}
        self.starts = {name: _end_heading(line[::-1]) + 180.0 for name, line in self._line.items()}
        self._edges_on: dict[tuple[str, int, bool], set[str]] = defaultdict(set)  # way, number of its piece, against its direction
        self._starts_on: dict[tuple[str, int, bool], set[str]] = defaultdict(set)
        self._begins: dict[str, Point] = {}
        self._first: dict[str, Arrival] = {}
        self._fronts: dict[str, Arrival | None] = {}
        for name, line in self._line.items():
            points, headings = _along(line)
            beside = [(number, (way, *piece)) for way in self.ways_of[name]
                      for number, piece in enumerate(self._pieces(way, points, headings, _BESIDE_M, _PAST_M)) if piece is not None]
            for _number, piece in beside:
                self._edges_on[piece].add(name)
            # A join may leave only a stub of a road, or draw it on beyond its ways, even round a corner. It begins and ends at the piece
            # nearest to its ends, else at the first and the last one that it lies on.
            start = self._nearest(name, line[0], self.starts[name]) or min(beside, default=(0, None))[1]
            end = self._nearest(name, line[-1], self.ends[name]) or max(beside, default=(0, None))[1]
            if start is not None:
                self._starts_on[start].add(name)
                self._begins[name] = self.place[self.nodes[start[0]][start[1] + start[2]]]
                self._first[name] = start[0], start[2], start[1] + (not start[2])
            self._fronts[name] = None if end is None else (end[0], end[2], end[1] + (not end[2]))
        self._open: dict[tuple[str, bool], Kinds] = {}
        self._exits: dict[tuple[str, int], dict[str, Kinds]] = {}
        self._allowed: dict[str, dict[str, Kinds]] = {}
        self._middle: dict[str, Point] = {}
        self._turned: dict[tuple[str, str], tuple[float, float]] = {}
        self._banned: dict[str, dict[str, tuple[Kinds, dict[str, Any]]]] = {}

    # Reading

    def _read(self, osm_file: Path, root: ET.Element, in_use: set[str]) -> None:
        self.tags: dict[str, dict[str, str]] = {}
        self.nodes: dict[str, list[str]] = {}
        self.lights: set[str] = set()
        names, lon, lat, relations = [], [], [], []
        with (gzip.open(osm_file) if osm_file.suffix == ".gz" else osm_file.open("rb")) as stream:
            for element in _elements(stream):
                name, tags = element.get("id", ""), {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag")}
                if element.tag == "node":
                    names.append(name)
                    lon.append(float(element.get("lon", "0")))
                    lat.append(float(element.get("lat", "0")))
                    if "traffic_signals" in {tags.get("highway"), tags.get("crossing")} or tags.get("crossing:signals") == "yes":
                        self.lights.add(name)
                elif element.tag == "way" and (name in in_use or tags.get("highway") in _ROADS):
                    self.tags[name], self.nodes[name] = tags, [node.get("ref", "") for node in element.findall("nd")]
                elif element.tag == "relation" and tags.get("type") == "restriction":
                    relations.append((name, tags, [(part.get("role"), part.get("type"), part.get("ref", "")) for part in element.findall("member")]))
        location = root.find("location")
        east, north = map(float, location.get("netOffset", "0,0").split(","))
        x, y = Transformer.from_crs("EPSG:4326", location.get("projParameter"), always_xy=True).transform(lon, lat)
        self.place: dict[str, Point] = {name: (a + east, b + north) for name, a, b in zip(names, x, y)}
        self.nodes = {way: kept for way, nodes in self.nodes.items() if len(kept := [node for node in nodes if node in self.place]) > 1}
        self._lines = {way: np.array([self.place[node] for node in nodes]) for way, nodes in self.nodes.items()}
        self.bans: dict[str, list[Ban]] = defaultdict(list)  # by the way they start on
        for name, tags, members in relations:
            self.by_the_hour.update((name, text) for key, text in tags.items() if key.endswith(":conditional"))
            starts, between, ends = ([ref for role, kind, ref in members if (role, kind) == (wanted, "way")] for wanted in ("from", "via", "to"))
            at = [ref for role, kind, ref in members if (role, kind) == ("via", "node")]
            for value, kinds in _banned(tags).items():
                if not value.startswith(("no_", "only_")) or (len(at) != 1 and not between):
                    continue
                for start, end in itertools.product(starts, ends):
                    ways = self._in_a_row(start, between)
                    if ways:
                        self.bans[start].append(Ban(ways, "" if between else at[0], end, value.startswith("only_"), frozenset(kinds), name))

    def _in_a_row(self, start: str, between: Iterable[str]) -> tuple[str, ...]:
        """The ways of a restriction in the order they are driven, which the relation need not keep; () if they do not hang together."""
        row, left = [start], list(between)
        while left:
            following = next((way for way in left if set(self.nodes.get(way, ())) & set(self.nodes.get(row[-1], ()))), None)
            if following is None:
                return ()
            row.append(following)
            left.remove(following)
        return tuple(row)

    # Where the edges lie

    def _pieces(self, way: str, points: np.ndarray, headings: np.ndarray, within_m: float, past_m: float = math.inf) -> list[tuple[int, bool] | None]:
        """For each point of an edge the nearest piece of a way that runs in its direction, and whether against the way. ``past_m``: how
        far a point may lie past the ends of a piece."""
        start, step = self._lines[way][:-1], np.diff(self._lines[way], axis=0)
        length = np.maximum(np.hypot(step[:, 0], step[:, 1]), 1e-6)
        offset = points[:, None, :] - start[None, :, :]
        where = (offset * step).sum(axis=2) / length  # metres from the start of the piece
        along = np.clip(where, 0.0, length)
        away = np.hypot(*np.moveaxis(offset - (along / length)[:, :, None] * step, 2, 0))
        bend = np.abs((np.degrees(np.arctan2(step[:, 0], step[:, 1])) - headings[:, None] + 180.0) % 360.0 - 180.0)
        away[(np.abs(where - along) > past_m) | (np.minimum(bend, 180.0 - bend) > _ALONG_DEG)] = np.inf
        return [(int(piece), bool(bend[row, piece] > 90.0)) if away[row, piece] <= within_m else None for row, piece in enumerate(away.argmin(axis=1))]

    def bend(self, name: str, other: str) -> float:
        """Degrees from the end of one edge to the start of another, the way round that leads to its place: a road that begins on the left and
        leads back to the right is a turn to the left by more than 180 degrees."""
        bend, place = _bend(self.ends[name], self.starts[other]), self.clockwise(name, other) - 180.0
        return min((bend, bend - 360.0, bend + 360.0), key=lambda turned: abs(turned - place))

    def turned(self, name: str, other: str) -> tuple[float, float]:
        """The degrees from one edge to another on the map: at the node where a car leaves the one road or comes onto the other, and between the
        last 20 m before and the first 20 m behind. The second is the turn: a short piece may stand across where two roads meet. The ends of
        the edges do not tell it, for they are cut back from there, and a join may have drawn them round."""
        if (name, other) not in self._turned:
            row = self.driven(name, other)
            last, first = (row[0], row[-1]) if row else (self.front(name), self._first.get(other))
            if last is None or first is None:
                self._turned[name, other] = (self.bend(name, other),) * 2
                return self._turned[name, other]
            for here, there in itertools.pairwise(row):  # the road may run on inside the junction
                if there[:2] != here[:2] or there is first:
                    last = here
                    break
            for there, here in itertools.pairwise(row[::-1]):
                if here[:2] != first[:2] or here is last:
                    break
                first = here
            out = _bend(self._heading_out(name, last, False) + 180.0, self._heading_out(other, first, True))
            self._turned[name, other] = _bend(self._heading_to(last), self._heading_to(first)), out
        return self._turned[name, other]

    def driven(self, name: str, other: str) -> list[Arrival]:
        """The nodes that a car passes on the map from the end of one edge to the first one on another, by the best way there is: a lawful one,
        else the shortest, else one with very sharp bends; [] without any."""
        for level, any_way in ((ALL, False), (NONE, False), (NONE, True)):
            went = Went(CAR, {}, {})
            self._search(name, level, any_way, went)
            if other in went.roads:
                at, last = went.roads[other]
                return [*went.to(at), last]
        return []

    def turns_back(self, name: str, other: str) -> bool:
        """Whether an edge leads back on the street that another one comes from: out of one half of a street into the other half of the same
        one, by the same name, or both without one, and by more than 150 degrees. A sharp turn into another street is a turn."""
        front, first = self.front(name), self._first.get(other)
        return (front is None or first is None or self.street(front[0]) == self.street(first[0])) and abs(self.turned(name, other)[1]) > TURN_BACK_DEG

    def _heading_out(self, name: str, at: Arrival, ahead: bool) -> float:
        """The heading from a junction along an edge, over its first metres on the map: ahead from where it begins, or back from its end."""
        way, backward, number = at
        nodes, place = (self.nodes[way][::-1], len(self.nodes[way]) - 1 - number) if backward else (self.nodes[way], number)
        line, left = nodes[place - 1:] if ahead else nodes[place::-1], [other for other in self.ways_of[name] if other != way]
        drawn = shapely.LineString([self.place[node] for node in line])
        while drawn.length < _OUT_M:
            following = next((other for other in left if line[-1] in (self.nodes[other][0], self.nodes[other][-1])), None)
            if following is None:
                break
            left.remove(following)
            line = [*line, *(self.nodes[following][1:] if self.nodes[following][0] == line[-1] else self.nodes[following][-2::-1])]
            drawn = shapely.LineString([self.place[node] for node in line])
        return _heading(self.place[line[0]], shapely.get_coordinates(shapely.line_interpolate_point(drawn, _OUT_M))[0])

    def made_for_turning(self, name: str, other: str) -> bool:
        """Whether the way from one half of a street into the other runs over a link road that is there for that and leads nowhere else."""
        row, halves = self.driven(name, other), {*self.ways_of[name], *self.ways_of[other]}
        link = [at for at in row if at[0] not in halves]
        ways, street = {way for way, *_ in link}, self.street(self._first[other][0]) if other in self._first else ""
        ends = [(way for way, _number in self._on_node[self.node(at)] if way not in ways) for at in link]
        return bool(link) and all(self.tags[way].get("highway", "").endswith("_link") for way in ways) and all(
            at is link[-1] and self.street(way) == street for at, others in zip(link, ends) for way in others)

    def street(self, way: str) -> str:
        return self.tags[way].get("name", "")

    def clockwise(self, name: str, other: str) -> float:
        """Degrees round the junction from where one edge comes in, clockwise, to where another goes out: the order of the roads from the
        left. The bends do not tell it: at a fork two roads begin side by side in one direction."""
        node = self.roads.end(name)
        if node not in self._middle:
            ends = [self._line[road][-1] for road in self.roads.incoming[node]] + [self._line[road][0] for road in self.roads.outgoing[node]]
            self._middle[node] = tuple(np.mean(ends, axis=0))
        comes, goes = (shapely.get_coordinates(shapely.line_interpolate_point(shapely.LineString(self._line[road]), out))[0]
                       for road, out in ((name, -_OUT_M), (other, _OUT_M)))
        return (_heading(self._middle[node], goes) - _heading(self._middle[node], comes)) % 360.0

    def node(self, arrival: Arrival) -> str:
        return self.nodes[arrival[0]][arrival[2]]

    def before(self, arrival: Arrival) -> Arrival:
        """The node that is passed before, on the same way; its number may be one too few or too many where the way begins."""
        way, backward, number = arrival
        return way, backward, number + (1 if backward else -1)

    def _from(self, node: str) -> Iterator[Arrival]:
        """The next node on every way from a node, in both directions."""
        for way, number in self._on_node[node]:
            for backward, there in ((False, number + 1), (True, number - 1)):
                if 0 <= there < len(self.nodes[way]):
                    yield way, backward, there

    def _back(self, arrival: Arrival) -> Arrival:
        """The same piece of a way driven in the other direction."""
        way, backward, number = self.before(arrival)
        return way, not backward, number

    def _edges_to(self, arrival: Arrival, which: Mapping[tuple[str, int, bool], set[str]] | None = None) -> set[str]:
        """The edges on the piece of a way that leads to ``arrival``, or those that begin there."""
        way, backward, number = arrival
        return (self._edges_on if which is None else which).get((way, number if backward else number - 1, backward), set())

    def open_to(self, arrival: Arrival) -> Kinds:
        """Who may drive the piece of a way that leads to ``arrival``: where the network has a road there, who may use that."""
        on = self._edges_to(arrival)
        if on:
            return frozenset().union(*(kinds for name in on for kinds in self.roads.lanes[name]))
        way, backward, _number = arrival
        if (way, backward) not in self._open:
            self._open[way, backward] = _open_by_tags(self.tags[way], backward)
        return self._open[way, backward]

    def _nearest(self, name: str, point: Point, heading: float) -> tuple[str, int, bool] | None:
        """The nearest piece of the ways of an edge that runs in a direction: the way, the number of the piece, whether against it."""
        best = math.inf, None
        for way in self.ways_of[name]:
            (piece,) = self._pieces(way, np.array([point]), np.array([heading]), _PARTS_M)
            if piece is not None:
                away = shapely.LineString(self._lines[way][piece[0]:piece[0] + 2]).distance(shapely.Point(point))
                best = min(best, (away, (way, *piece)), key=lambda row: row[0])
        return best[1]

    def front(self, name: str) -> Arrival | None:
        """The way a road lies on at its end, and the node it drives to there. Where a joined junction has drawn the road on beyond its
        last way, it is the end of that way."""
        return self._fronts[name]

    def arrivals(self, name: str) -> list[tuple[Arrival, float]]:
        """Where a car may still choose at the end of a road, with the metres from there: the node in front of it, and the nodes in its
        last metres, where the map lets a road part that is one road in the network."""
        first = self.front(name)
        if first is None:
            return []
        end = self._line[name][-1]
        found = [(first, math.dist(end, self.place[self.node(first)]))]
        todo = [(self.before(first), math.dist(end, self.place[self.node(self.before(first))]))]
        seen = set()
        while todo:
            at, metres = todo.pop()
            if at in seen or metres > min(_PARTS_M, self.roads.length(name) - 1.0):
                continue
            seen.add(at)
            way, backward, number = at
            before = [at]
            if number == (len(self.nodes[way]) - 1 if backward else 0):  # the way begins here: the one before it on this road
                before = [other for other in map(self._back, self._from(self.node(at)))
                          if other[0] in self.ways_of[name] and other[0] != way and self.open_to(other)]
            for other in before:
                found.append((other, metres))
                behind = self.before(other)
                todo.append((behind, metres + math.dist(self.place[self.node(at)], self.place[self.node(behind)])))
        return found

    def _heading_to(self, arrival: Arrival) -> float:
        return _heading(self.place[self.node(self.before(arrival))], self.place[self.node(arrival)])

    # What the map allows

    def onward(self, at: Arrival, kinds: Kinds, under: frozenset[tuple[Ban, int]] = frozenset(), level: int = ALL, most_deg: float = TURN_BACK_DEG,
               barred: dict[Arrival, Ban] | None = None, whoever: bool = False) -> Iterator[tuple[Arrival, float, Kinds, frozenset[tuple[Ban, int]]]]:
        """The next node on every way that goes on from a node, the bend, who may go there, and the restrictions they are then under.

        Nobody turns round on the spot. ``under``: restrictions over several ways, with the number of ways already driven. ``most_deg``:
        the sharpest bend from one way into another. ``barred`` takes up what nobody may take because of a restriction, and which one.
        ``whoever``: also where the tags of the way let nobody of ``kinds`` drive."""
        node, before, rows = self.node(at), self.node(self.before(at)), []
        for there in self._from(node):
            bend = _bend(self._heading_to(at), self._heading_to(there))
            if self.node(there) != before and abs(bend) <= most_deg and (may := kinds if whoever else kinds & self.open_to(there)):
                rows.append([there, bend, may])
        named = {(ban, driven): ban.to if driven == len(ban.ways) else ban.ways[driven] for ban, driven in itertools.chain(
            under, ((ban, 1) for ban in self.bans.get(at[0], ()) if ban.counts(level) and ban.node in {"", node}))}
        free: dict[str, Kinds] = defaultdict(frozenset)  # the ways on, and who may drive on them
        for there, _bend_, may in rows:
            free[there[0]] |= may
        bound = {way for (ban, _driven), way in named.items() if ban.only and way in free}
        for (ban, driven), way in named.items():
            # "Only this way on" is no word for those who may not drive there.
            held = ban.kinds & free.get(way, frozenset()) if ban.only else ban.kinds
            for row in rows:
                if (held and row[0][0] not in bound) if ban.only else (driven == len(ban.ways) and row[0][0] == way != at[0]):
                    row[2] = row[2] - held
                    if barred is not None and not row[2]:
                        barred.setdefault(row[0], ban)
        for there, bend, may in rows:
            if may:
                yield there, bend, may, under if there[0] == at[0] else frozenset(
                    (ban, driven + 1) for (ban, driven), way in named.items() if driven < len(ban.ways) and way == there[0])

    def exits(self, name: str, level: int = ALL) -> dict[str, Kinds]:
        """The roads that leave the junction at the end of a road and that the map has a way to from there, with the classes that may
        take it. ``level``: which restrictions count. To drive on and come back is no way round a restriction: the way may not get
        longer by more than a slip road beside the junction would be. Nor is a way that is only for those who have to get to a place on it."""
        if (name, level) not in self._exits:
            metres, restricted = self._search(name, level)
            free = self._search(name, NONE)[0] if restricted else metres
            self._exits[name, level] = {other: kinds for other, row in metres.items() if (
                kinds := frozenset(kind for kind, length in row.items() if length <= free[other][kind] + _AROUND_M))}
        return self._exits[name, level]

    def forbidden(self, name: str) -> dict[str, Kinds]:
        """The roads that only a restriction keeps somebody from, with the classes it holds for."""
        return {other: shut for other, kinds in self.exits(name, NONE).items() if (shut := kinds - self.exits(name).get(other, frozenset()))}

    def allowed(self, name: str) -> dict[str, Kinds]:
        """The roads that the map may be meant to have a way to: nothing forbids it, and some way is there over the ground of the junction,
        however sharp its bends and whatever roads it runs on. The map may draw one turn over two nodes, forth and back."""
        if name not in self._allowed:
            forbidden = self.forbidden(name)
            self._allowed[name] = {other: may for other, row in self._search(name, NONE, any_way=True)[0].items()
                                   if (may := frozenset(row) - forbidden.get(other, frozenset()))}
        return self._allowed[name]

    def _search(self, name: str, level: int, any_way: bool = False, went: Went | None = None, whoever: bool = False, yards: bool = False,
                ) -> tuple[dict[str, dict[str, float]], bool]:
        """The roads reached from the end of a road over the ground between the ends of the roads of the junction, with the metres to them
        for every class; and whether a restriction was met. ``went`` takes up the way of one class. ``whoever``: as for ``onward``.
        ``yards``: also over ways that are only there to get to a place on them; ``any_way`` has them too."""
        node, arrivals = self.roads.end(name), self.arrivals(name)
        leaving = set(self.roads.outgoing.get(node, ()))
        corners = [*(self._line[other][-1] for other in self.roads.incoming[node]), *(self._line[other][0] for other in leaving),
                   *(self._begins[other] for other in leaving & self._begins.keys()), *(self.place[self.node(at)] for at, _metres in arrivals)]
        inside = shapely.buffer(shapely.convex_hull(shapely.multipoints(np.array(corners))), _AROUND_M)
        shapely.prepare(inside)
        streets = {way for road in leaving.union(self.roads.incoming[node]) for way in self.ways_of[road]}
        found: dict[str, dict[str, float]] = defaultdict(dict)
        number = itertools.count()
        todo = [(metres, next(number), at, MOTOR, frozenset(), None) for at, metres in arrivals]
        heapq.heapify(todo)
        done: dict[tuple[Arrival, frozenset[tuple[Ban, int]]], Kinds] = defaultdict(frozenset)
        restricted = False
        for at, metres in arrivals[:1]:  # a road may begin on the very piece of the map on which this one ends
            for other in self._edges_to(at, self._starts_on) & leaving:
                found[other] = dict.fromkeys(self.open_to(at), metres)
                if went is not None:
                    went.roads[other] = at, at
        while todo:
            metres, _, at, kinds, under, before = heapq.heappop(todo)
            kinds = kinds - done[at, under]
            if not kinds:
                continue
            done[at, under] |= kinds
            if went is not None and went.kind in kinds:
                went.nodes.setdefault(at, (before, metres))
            restricted |= bool(under) or any(ban.counts(level) for ban in self.bans.get(at[0], ()))
            for there, _bend_, may, then in self.onward(at, kinds, under, level, 180.0 if any_way else TURN_BACK_DEG, whoever=whoever):
                on = self._edges_to(there) | (self._edges_to(there, self._starts_on) & leaving)
                if not (on or any_way or yards or there[0] in streets) and _NOT_THROUGH & {self.tags[there[0]].get(key) for key in _names_of(CAR)}:
                    continue
                for other in on & leaving:
                    for kind in may:
                        found[other].setdefault(kind, metres)
                    if went is not None and went.kind in may:
                        went.roads.setdefault(other, (at, there))
                # On another road the way has left the junction, but not on a short piece inside it.
                if name not in on and (any_way or (on <= leaving and not (on and all(self.roads.length(other) >= _INSIDE_M for other in on)))) and (
                        shapely.contains_xy(inside, *self.place[self.node(there)])):
                    heapq.heappush(todo, (metres + math.dist(self.place[self.node(at)], self.place[self.node(there)]), next(number), there, may, then, at))
        return found, restricted

    def banned(self, name: str) -> dict[str, tuple[Kinds, dict[str, Any]]]:
        """The roads that a restriction keeps somebody from: the classes, and the number of the restriction (``relation``) with the ways
        between its own and the road (``over``).

        It may name the turn itself: from the street of the edge, over the ways it names, into the road. One that bars the shortest way at
        another turn inside the junction holds for those who have no lawful way there on the ground of the junction, however long."""
        if name not in self._banned:
            self._banned[name] = {}
            lawful = self._search(name, ALL, yards=True)[0] if self.forbidden(name) else {}
            for other, kinds in self.forbidden(name).items():
                found = self._restriction(name, other, CAR if CAR in kinds else min(kinds))
                if found is None:
                    continue
                ban, before, after = found
                names_it = len(after) == 1 and len({*map(self.street, before)} - {""}) < 2
                if shut := kinds & ban.kinds - (frozenset() if names_it else lawful.get(other, {}).keys()):
                    self._banned[name][other] = shut, self._told(found)
        return self._banned[name]

    @staticmethod
    def _told(found: tuple[Ban, list[str], list[str]]) -> dict[str, Any]:
        ban, _before, after = found
        return {"relation": ban.relation, **({"over": after[:-1]} if after[1:] else {})}

    def _restriction(self, name: str, other: str, kind: str, any_way: bool = False) -> tuple[Ban, list[str], list[str]] | None:
        """The restriction that bars the shortest way from one road to another, the ways driven up to the first one it names, and those from
        the node where it bars the way to the road."""
        went = Went(kind, {}, {})
        self._search(name, NONE, any_way, went)
        if other not in went.roads:
            return None
        at, last = went.roads[other]
        row, under = [*went.to(at), last], frozenset()
        for number, (at, there) in enumerate(itertools.pairwise(row)):
            barred: dict[Arrival, Ban] = {}
            most_deg = 180.0 if any_way else TURN_BACK_DEG
            onward = {to: then for to, _bend_, _may, then in self.onward(at, frozenset({kind}), under, ALL, most_deg, barred)}
            if there not in onward:
                ban = barred[there]
                before, after = (list(dict.fromkeys(way for way, _backward, _number in part)) for part in (row[:number + 1], row[number + 1:]))
                return ban, before[:len(before) - len(ban.ways) + 1], after
            under = onward[there]
        return None

    def barred(self, name: str, other: str) -> tuple[Kinds, str, dict[str, Any]]:
        """Who may not go from one road to another by the map, why, and what says so: a restriction (``banned``), or the tags of the way
        there: ``way`` is the first piece that is closed to cars, or one-way against them, and ``tags`` what it says. If others may go there it is
        a piece of their way. A restriction that holds for buses alone says nothing of the cars."""
        held, evidence = self.banned(name).get(other, (frozenset(), {}))
        if CAR not in held and (shut := self._shut(name, other))[0]:
            return shut[0] | held, *shut[1:]
        return held, "a restriction forbids it" if held else "", evidence

    def _shut(self, name: str, other: str) -> tuple[Kinds, str, dict[str, Any]]:
        """The same for a turn that no restriction (``banned``) keeps the cars from."""
        others = self.allowed(name).get(other, frozenset())
        if CAR in self.exits(name, NONE).get(other, ()) or self.turns_back(name, other):
            return frozenset(), "", {}
        if CAR in others:  # a way with a very sharp bend, or over a yard: that one may be forbidden as well
            shut = others - self._search(name, ALL, any_way=True)[0].get(other, {}).keys()
            found = self._restriction(name, other, CAR, any_way=True) if CAR in shut else None
            return (shut, "a restriction forbids it", self._told(found)) if found else (frozenset(), "", {})
        went = Went(min(others, default=CAR), {}, {})
        self._search(name, NONE, any_way=True, went=went, whoever=not others)
        if other not in went.roads:
            return frozenset(), "", {}
        at, last = went.roads[other]
        way, backward, _number = next(there for there in [*went.to(at), last] if CAR not in self.open_to(there))
        against = backward if is_one_way(self.tags[way]) else is_reversed(self.tags[way]) and not backward
        names = {"junction", "oneway"} if against else {*_names_of(CAR), *(name for kind in MOTOR for name in _names_of(kind))}
        return MOTOR - others, "the way there is closed to cars", {
            "way": way, "tags": {key: value for key, value in self.tags[way].items() if key.split(":")[0] in names}}

    def doubt(self, name: str, other: str) -> tuple[str, dict[str, Any]] | None:
        """What speaks against a way for cars from one road to another, if anything does. Besides what ``barred`` says: a restriction that bars
        the shortest way, while a longer one is lawful; or the map has no way there at all, and ``way`` is the last one on which a search
        came near to the road, ``metres`` from the end of the first."""
        if CAR in self.exits(name).get(other, ()) or self.turns_back(name, other):
            return None
        kinds, why, evidence = self.barred(name, other)
        if CAR in kinds:
            return why, evidence
        if CAR in self.forbidden(name).get(other, ()) and (found := self._restriction(name, other, CAR)):
            return "a restriction bars the shortest way there, a longer one is lawful", self._told(found)
        if CAR in self.allowed(name).get(other, ()):
            return None
        went = Went(CAR, {}, {})
        self._search(name, NONE, any_way=True, went=went)
        begins = self._begins.get(other, self._line[other][0])
        at = min(went.nodes, key=lambda at: math.dist(self.place[self.node(at)], begins), default=None)
        return "the map has no way there", {} if at is None else {"way": at[0], "metres": round(went.nodes[at][1], 1)}

    # What is painted

    def stop_line(self, name: str) -> list[tuple[str, bool]]:
        """The way a road lies on at its end, and those a joined junction has swallowed between there and the stop line: on from the
        end as long as there is one way on, no light is passed and no other road of the network begins."""
        arrivals = self.arrivals(name)
        if not arrivals:
            return []
        at, metres = arrivals[0]
        found, seen = [at[:2]], {self.node(at)}
        if any(self.node(passed) in self.lights and behind <= STOP_LINE_M for passed, behind in arrivals[1:]):
            return found
        while metres <= STOP_LINE_M and self.node(at) not in self.lights:
            onward = [(there, bend) for there, bend, _may, _under in self.onward(at, frozenset({CAR}))]
            if len(onward) != 1 or abs(onward[0][1]) > _ALONG_DEG or self.node(onward[0][0]) in seen or self._edges_to(onward[0][0]) - {name}:
                break
            there = onward[0][0]
            if there[:2] != found[-1]:
                found.append(there[:2])
            metres += math.dist(self.place[self.node(at)], self.place[self.node(there)])
            seen.add(self.node(there))
            at = there
        return found

    def paint(self, name: str, lanes: int) -> Paint:
        """What is painted on the ``lanes`` car lanes of an approach. No arrows at all without any, or when they do not fit the lanes.

        One arrow more than ``lanes`` counts is that of the cycle lane at the kerb where the map names one (``car_lane_arrows``)."""
        found = Paint([], False, frozenset(), "", "")
        for way, backward in self.stop_line(name):
            tags, side = self.tags[way], "backward" if backward else "forward"
            row = lane_arrows(tags, backward)
            whole = row is not None and len(row) == lanes
            if not whole and _lanes_towards(tags, backward) == lanes:
                row = car_lane_arrows(tags, backward, lanes, self.left_hand)
            if row is not None and len(row) == lanes:
                text = tags.get(f"turn:lanes:{side}") or tags.get("turn:lanes", "")
                every = [_read_arrows(lane.split(";")) for lane in text.split("|")]  # with the lanes that are closed to cars
                read, count = [_read_arrows(lane) for lane in row], _lanes_towards(tags, backward)
                found = Paint(read, whole and all(read) and len(every) == len(self.roads.lanes[name]), frozenset(itertools.chain(*every)), way, text)
            elif found.complete and _lanes_towards(tags, backward) != count:  # the lanes change after the arrows: these are not those of the junction
                found = found._replace(complete=False)
        return found

    def lines(self, name: str, other: str, first: Paint) -> list[tuple[Paint, float, float]]:
        """The painted lines that a car passes on its lawful way from one road to another, each with the degrees it turns from there to the next
        one, or from the last one to the road, and those of the first real turn on that way: at a crossing with an offset one turns left and
        then right, and ends up straight ahead. ``first`` is the line of the approach. A joined junction may hold further ones, as between
        the two carriageways of a road that is crossed; the lanes there, and what is painted on them, are others. A way round a restriction
        is no such way: for it, and for a road that the map has no way to, only the bend of the road itself counts."""
        went = Went(CAR, {}, {})
        if CAR in self.exits(name).get(other, ()):
            self._search(name, ALL, went=went)
        if other not in went.roads:
            return [(first, self.bend(name, other), self.bend(name, other))]
        at, last = went.roads[other]
        row, own = [*went.to(at), last], {way for way, _backward in self.stop_line(name)} | set(self.ways_of[name])
        turned = [0.0, *itertools.accumulate(_bend(self._heading_to(here), self._heading_to(there)) for here, there in itertools.pairwise(row))]
        found, leaves = [first], [max((number for number, (way, *_) in enumerate(row) if way in own), default=0)]
        enters = []
        for number, (way, backward, _node) in enumerate(row):
            tags, side = self.tags[way], "backward" if backward else "forward"
            text = tags.get(f"turn:lanes:{side}") or tags.get("turn:lanes", "")
            if number <= leaves[0] or way in self.ways_of[other] or not text:
                continue
            if way == found[-1].way:
                leaves[-1] = number
                continue
            read, every = lane_arrows(tags, backward), [_read_arrows(lane.split(";")) for lane in text.split("|")]
            complete = bool(read) and all(map(_read_arrows, read)) and len(every) == _lanes_towards(tags, backward)
            found.append(Paint([], complete, frozenset(itertools.chain(*every)), way, text))
            leaves.append(number)
            enters.append(number)
        parts = [[turn - turned[start] for turn in turned[start:to + 1]] for start, to in zip(leaves, [*enters, len(row) - 1])]
        return [(line, part[-1] if enters else self.bend(name, other), _first_turn(part)) for line, part in zip(found, parts)]

    def arrows(self, name: str, lanes: int) -> list[list[str]]:
        """The arrows of the car lanes of an approach, from the left."""
        return self.paint(name, lanes).arrows

    def closed_roads(self, name: str) -> list[float]:
        """The roads closed to cars that go off at the end of a road, as degrees from it. A one-way road towards us is no closed road."""
        return [_bend(self._heading_to(at), self._heading_to(there)) for at, metres in self.arrivals(name) if metres <= STOP_LINE_M
                for there in self._from(self.node(at)) if CAR not in self.open_to(there) | self.open_to(self._back(there))]

    def has_arrows(self, name: str) -> bool:
        """Whether any arrow is painted at the end of a road, however many lanes the map gives them."""
        return any(lane for way, backward in self.stop_line(name) for lane in lane_arrows(self.tags[way], backward) or ())
