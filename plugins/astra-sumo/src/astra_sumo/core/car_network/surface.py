"""Third rule: two roads on one level never lie on the same ground.

The map draws a road as a line. Where two roads part or meet, where two carriageways run together and where lines are simply drawn
close to each other, the roads are wider than the space between their lines, and their lanes lie on top of each other. Here every
road gets a place of its own, in one of four ways:

**Beside each other.** The roads are moved aside until their edges touch. Every metre of road pays for its move and for its bending, and
the cheapest places that keep the roads apart are taken. A road keeps its side, which is read from where the two lines are apart; two
lines that never are apart are told by the traffic. Where a single lane begins or ends beside a road that goes straight on, that road
stays and the other one is drawn in front of its own lane.

**One ends where it is clear.** Two roads that part or meet, and that together are two lanes or more wider than the road in front of them,
have no room there side by side: on the street the lanes come one after the other. One goes straight on and stays where it is; the other one ends
where it is clear of it, and the link of the junction runs on from there.

- Which one ends. Where two roads part it is the one that turns off. Where they meet it is the one whose cars let those of the other go first, by the
  right-of-way table of the network, whichever of the two turns off: its cars wait where it ends. The other way round the cars with the right of way
  drive over the last metres of the other road and through the cars that wait there, and SUMO says nothing of it: from inside a junction a car does
  not see one on a road. (At a merge each of Hamburg, Zurich and Ingolstadt, January 2027, with 500 to 900 cars an hour on each road: 163, 59 and 73
  times in 15 minutes, and never any more.)
- How much it gives up. A quarter of its length at most, or 5 m; when it is not even halfway clear then, only as much as the other one needs to stay
  in its lanes. What still lies on the other is drawn beside it. Where that would spoil a road it gives up as much as it takes. When all it has is too
  little, where two roads meet, the other one ends beside it: neither's way leads over the other road then. In all cases a road keeps 10 m, and one
  in front of a light room for two cars: 15 m, back to where roads meet (``room``).
- Two roads that meet at a light, where both wait, stay as long as they are.

**One behind the other.** Two roads in a row that share their corner at the node are taken back from each other, first the one that
was drawn past the end of its own line.

**One before the other.** Of two roads that cross at their node the one that lets the other go first, or the less important one, ends before the
ground of the other.

**Why the places are worked out here and not by netconvert.** Left to itself netconvert finds the end of a road from its neighbours.
Roads that leave a node within 20 degrees of each other are one bundle with one border, and each of them is cut, or drawn on for up to
100 m, to this border; any other road is cut back to where its edge crosses the edge of its neighbour, and by a radius more. So a
road that is moved aside by hand is swallowed by the junction or stretched over the road behind it. None of this happens where the
roads have ends of their own (``ends``): a road then begins and ends where its line does. So the places are settled first, and
netconvert only draws them. Nodes where it does not keep to the ends get an outline.

Every group of roads that has to be settled together is accepted or refused by itself, after tries of its own: no road may move, bend or lose more
than the limits below, netconvert has to draw it where it was planned, and no other road may come to lie on another for it. Short roads that are
never clear of each other are no roads but part of the junction (``places``).
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Iterable
from typing import Any, NamedTuple

import numpy as np
import shapely
from scipy.sparse import csr_matrix
from scipy.sparse.linalg import splu
from shapely.ops import substring

from .model import (
    CAR_M, EXAMPLES, LANE_WIDTH_M, Net, Point, Roads, _copied, ends_at, heading_change, line_of, points_of, set_line, side_of, tell_ends,
)
from .roads import levels_of

_TOUCH_M = 0.1  # kept free between two roads
SHARED_M2 = 1.0  # less is the rounding of a corner
_ROUNDING_M2 = 0.3  # and a plan may not add more than this
_PARALLEL = 0.7  # cosine: roads that meet at a larger angle do not run beside each other
_STEP_M, _MOST_POINTS = 2.0, 500  # from one point of a road to the next; longer on a road of more than a kilometre
_END_M = 3.0  # what is no further from an end lies at this end
_APART_M = 1.0  # lines that never are further apart than this do not tell which road lies on which side
_STRAIGHT, _NEAR_M = 0.94, 15.0  # cosine and distance: lanes in front of a road that go straight on into it
_BETWEEN_M = 2.0  # room for the links between two roads in a row
_ASIDE_M = 0.5  # a road that lies on another by no more than both can move this far aside need not end for it
# Of a gap that is too narrow, which pushes like a spring; and as often is asked at most which gaps are, until nothing moves by a millimetre: in three
# cities 8 times on average, and 50 times once.
_STIFF, _SPRINGS, _EVEN_M = 1e6, 100, 0.001
_SMALL = 200  # with up to so many points a full matrix is quicker than one of its few entries that are not zero
_LEAST_M = 10.0  # of a road that gives up ground: no shorter piece is made
_MORE_M = 0.5  # a road that gives up ground keeps so much more than it has to: netconvert and the later steps round
_TIP_M = 1.5  # the first and the last step of a line, at least
_ROUND = 1.1  # at a sharper bend the outer edge of a road is round, it does not run on into a tip
_STILL_M = 0.02  # a road that moves less does not move
_TURN_DEG = 10.0  # of two roads that part, the one that bends this much more is the one that turns off
_CAR_WIDTH_M = 1.8
# The price of a move: 1 for a metre of road that lies a metre aside. Little hangs on the exact numbers: with half and with twice of each of
# the next five all 35 places of Hamburg (January 2027) are settled as well, and the roads move 120 to 128 m in all, against 123 m.
_FADE_M = 12.0  # how far along a road a move is felt: 3 m aside at one end are gone after 40 m, on bends wider than those of a street
_MAIN = 4.0  # how many times dearer the road is that goes straight on where lanes begin or end beside it
_LINE_UP = 2.0  # what lining up with the lanes in front is worth, in lengths _FADE_M of road
_STAY = 50.0  # the same for an end at which nothing forces the road to move: it stays, and so does its junction
_ZONE_M = 40.0  # so far before and behind the shared ground two roads keep their sides
# What spoils a road: the same limits as for every other rule of the module.
_MOST_M = 6.0
_BEND_DEG = 20.0  # more than before, over _STEP_M
_LOST_M, _LOST_SHARE = 5.0, 0.25  # shorter by more than both
_EXACT_M = 1.0  # netconvert draws a road as it is planned, to the centimetre; what differs by more is a node where it does not
_PATCH_M2 = 20.0  # of its roads that a junction may cover: about a car with its gap
ROUNDS = 12
_DRAWINGS = 30  # of the network; each one refuses what came out wrong in the one before
_TRIES = 6  # of every group of roads: as often it is settled another way
_GIVE_UP = 4  # as often is a place beside each other looked for, with all ground shared so far
# As many points are solved together at most, on 8 km of road. The largest groups of Hamburg, Zurich and Ingolstadt (January 2027) have 639, 736 and
# 795, on 5 to 8 roads. Time and memory grow with the points: 1,178 of them, on 38 roads that had no room, took 0.7 s and 104 MB, 6,040 took 2.8 s and
# 159 MB. (With a matrix of all points against all the first ones took 68 s and 589 MB, and a group of an area that hung together grew without end.)
_MOST_TOGETHER = 4000
_MOST_PUSHES = 2  # as often is a push passed on to a road that lay free before


def ground_of(edge: ET.Element, last_m: float | None = None, first_m: float | None = None) -> Any:
    """The surface of the lanes of an edge, or of the last or the first metres of it."""
    lanes = []
    for lane in edge.findall("lane"):
        shape = points_of(lane.get("shape", ""))
        if len(shape) < 2:
            continue
        line = shapely.LineString(shape)
        if last_m is not None:
            line = substring(line, max(line.length - last_m, 0.0), line.length)
        elif first_m is not None:
            line = substring(line, 0.0, min(first_m, line.length))
        if line.length:
            lanes.append(line.buffer(float(lane.get("width") or LANE_WIDTH_M) / 2 - _TOUCH_M, cap_style="flat"))
    return shapely.union_all(lanes)


def on_one_level(roads: Roads, first: str, second: str, ground: Any) -> bool:
    """Whether two roads run on one level where both have this ``ground``. A road that is one with the end of its bridge has two levels."""
    there = []
    for name in (first, second):
        levels = levels_of(roads.edges[name])
        if len(levels) > 1:
            line = shapely.LineString(line_of(roads, name))
            at = shapely.line_locate_point(line, shapely.points(shapely.get_coordinates(ground)), normalized=True)
            begins = [0.0, *(stretch.end for stretch in levels)]
            levels = [stretch for begin, stretch in zip(begins, levels) if begin <= at.max() and stretch.end >= at.min()]
        there.append({stretch.level for stretch in levels})
    return bool(there[0] & there[1])


def never_apart(roads: Roads, limit_m: float) -> set[str]:
    """Roads shorter than ``limit_m`` that share ground with a road beside them from the node they both leave, or both enter, to their
    other end. There is no place where the two are two roads: on the map a junction has been drawn with lines inside it. The road
    beside them is part of it too when it is as short."""
    found = set()
    for together, far in ((roads.outgoing, {"last_m": _END_M}), (roads.incoming, {"first_m": _END_M})):
        for names in together.values():
            for name in names:
                if roads.length(name) >= limit_m:
                    continue
                end = ground_of(roads.edges[name], **far)
                beside = {other for other in names if other != name and roads.length(other) >= roads.length(name)
                          and (both := shapely.intersection(end, ground_of(roads.edges[other]))).area > SHARED_M2
                          and on_one_level(roads, name, other, both)}
                if beside:
                    found |= {name} | {other for other in beside if roads.length(other) < limit_m}
    return found


class Shared(NamedTuple):
    """Ground that two roads share."""

    m2: float
    first: str
    second: str
    ground: Any
    kind: str  # beside; in a row: what they share is the corner where they meet; across: they cross at their node

    @property
    def pair(self) -> tuple[str, str]:
        return self.first, self.second

    @property
    def beside(self) -> bool:
        return self.kind == "beside"


def _in_a_row(roads: Roads, tips: dict[str, Any], first: str, second: str, along: float, ground: Any) -> bool:
    """Whether two roads lie on opposite sides of the node they share, with the ground that they share at the ends of both. ``along`` is
    the cosine between their directions. A joined junction can be long: two roads may end at it and run beside each other before.
    ``tips``: where planned roads begin and end."""
    away = []
    for node in {roads.start(first), roads.end(first)} & {roads.start(second), roads.end(second)}:
        sign = along
        for name in (first, second):
            which = 0 if roads.start(name) == node else -1
            tip = [tips[name][which]] if name in tips else [
                points_of(lane.get("shape", ""))[which] for lane in roads.edges[name].findall("lane")]
            if shapely.MultiPoint(tip).distance(ground) > LANE_WIDTH_M + _END_M:
                break
            sign *= 1 if which == 0 else -1
        else:
            away.append(sign)
    return bool(away) and max(away) < 0


def shared_ground(roads: Roads, beside_only: bool = True) -> list[Shared]:
    """The ground that two roads on one level share, the largest first; of roads that run beside each other, or also of roads in a row."""
    rows = _shared(roads, {name: ground_of(edge) for name, edge in roads.edges.items()}, SHARED_M2)
    return [row for row in rows if row.beside or (row.kind == "in a row" and not beside_only)]


def _shared(roads: Roads, grounds: dict[str, Any], least_m2: float, of: Iterable[str] | None = None,
            tips: dict[str, Any] | None = None) -> list[Shared]:
    """The same for all roads, at any angle, when they lie on ``grounds``. ``of``: only pairs with one of these roads. ``tips``: where
    roads begin and end that do not lie as they are drawn."""
    names = [name for name, ground in grounds.items() if not ground.is_empty]
    tree = shapely.STRtree([grounds[name] for name in names])
    asked = names if of is None else [name for name in of if not grounds[name].is_empty]
    rows: list[Shared] = []
    if not asked:
        return rows
    seen = set()
    for index, other in tree.query([grounds[name] for name in asked], predicate="intersects").T:
        first, second = sorted((asked[index], names[other]))
        if first == second or (first, second) in seen:
            continue
        seen.add((first, second))
        both = shapely.intersection(grounds[first], grounds[second])
        if both.area <= least_m2 or not on_one_level(roads, first, second, both):
            continue
        here = both.representative_point()
        ways = []
        for name in (first, second):
            line = shapely.LineString(line_of(roads, name))
            at = line.project(here)
            a, b = line.interpolate(max(at - _STEP_M, 0.0)), line.interpolate(min(at + _STEP_M, line.length))
            ways.append(np.array([b.x - a.x, b.y - a.y]) / (a.distance(b) or 1.0))
        along = float(ways[0] @ ways[1])
        kind = "across" if abs(along) < _PARALLEL else "in a row" if _in_a_row(roads, tips or {}, first, second, along, both) else "beside"
        rows.append(Shared(round(both.area, 2), first, second, both, kind))
    return sorted(rows, key=lambda row: (-row.m2, row.pair))


def _unit(way: np.ndarray) -> np.ndarray:
    return way / max(float(np.hypot(*way)), 1e-9)


def _across(points: np.ndarray) -> np.ndarray:
    """For every point of a line the step to its right that keeps the line parallel to itself: at a bend it is longer than one."""
    ahead = np.diff(points, axis=0)
    ahead /= np.maximum(np.hypot(*ahead.T), 1e-9)[:, None]
    right = np.column_stack([ahead[:, 1], -ahead[:, 0]])
    before, after = np.vstack([right[:1], right]), np.vstack([right, right[-1:]])
    after = np.where((before * after).sum(1)[:, None] < -0.99, before, after)  # the line turns back
    return (before + after) / np.maximum(1.0 + (before * after).sum(1), 0.3)[:, None]


def _leading_on(points: np.ndarray, right: np.ndarray) -> list[int]:
    """The points of a line that lead on. ``right``: the direction across the road at every point.

    netconvert cuts the lanes square to the first and the last step of the line, so these must be long enough to have a direction; and
    the inner side of a bend that is moved further in would make a loop."""
    ahead = np.column_stack([-right[:, 1], right[:, 0]]) / np.maximum(np.hypot(*right.T), 1e-9)[:, None]
    kept = [0]
    for number in range(1, len(points) - 1):
        if (points[number] - points[kept[-1]]) @ ahead[number] > (_TIP_M if len(kept) == 1 else 0.05):
            kept.append(number)
    while len(kept) > 1 and (points[-1] - points[kept[-1]]) @ ahead[-1] < _TIP_M:
        kept.pop()
    return [*kept, len(points) - 1]


def _lanes_beside(roads: Roads, name: str) -> tuple[float, list[tuple[float, float]]]:
    """How far the middle of the lanes of a road lies to the right of its line, which ``spreadType`` and left-hand traffic decide; and
    for every lane how far to the right of this middle it lies, and its width."""
    line, lanes = np.array(line_of(roads, name)), roads.edges[name].findall("lane")
    widths = [float(lane.get("width") or LANE_WIDTH_M) for lane in lanes]
    far = np.vstack([line[0] - 100 * _unit(line[1] - line[0]), line[1:-1], line[-1] + 100 * _unit(line[-1] - line[-2])])
    halfway = [shapely.LineString(points_of(lane.get("shape", ""))).interpolate(0.5, normalized=True) for lane in (lanes[0], lanes[-1])]
    side = [side_of([(x, y) for x, y in far], (point.x, point.y)) for point in halfway]
    kerb = -1.0 if side[0] < side[1] - 0.1 else 1.0  # lanes are counted from the kerb; -1: it is on the left
    middle = (side[0] + kerb * widths[0] / 2 + side[1] - kerb * widths[-1] / 2) / 2
    return middle, [(kerb * (sum(widths) / 2 - sum(widths[:number]) - width / 2), width) for number, width in enumerate(widths)]


class _Road:
    """A road that can be moved aside: the middle of its lanes, from its begin to its end, which are cut at a right angle.

    ``aside`` is the plan: metres to the right by which every point is moved. ``right``: the step of one metre to the right at every
    point. ``which`` names an end, as an index: 0 the begin, -1 the end.
    """

    def __init__(self, middle: np.ndarray, lanes: list[tuple[float, float]], at_a_light: bool) -> None:
        self.lanes, self.width, self.at_a_light = lanes, sum(width for _metres, width in lanes), at_a_light
        self.cut = [0.0, 0.0]
        self._lay(middle[_leading_on(middle, _across(middle))])

    def _lay(self, points: np.ndarray) -> None:
        line = shapely.LineString(points)
        points = shapely.get_coordinates(shapely.segmentize(line, max(_STEP_M, line.length / _MOST_POINTS)))
        self.middle = points[np.append(True, np.hypot(*np.diff(points, axis=0).T) > 0.01)]
        self.at = np.append(0.0, np.cumsum(np.hypot(*np.diff(self.middle, axis=0).T)))
        self.right = _across(self.middle)
        self.ahead = np.column_stack([-self.right[:, 1], self.right[:, 0]]) / np.maximum(np.hypot(*self.right.T), 1e-9)[:, None]
        self.aside = np.zeros(len(self.at))

    @property
    def length(self) -> float:
        return float(self.at[-1])

    @property
    def moved(self) -> bool:
        return any(self.cut) or float(np.abs(self.aside).max()) > _STILL_M

    def from_end(self, which: int, at: np.ndarray | float) -> Any:
        """How far inside the road a place is, counted from one of its ends."""
        return at if which == 0 else self.at[-1] - at

    def shorten(self, which: int, metres: float) -> None:
        """Take metres off one end. The plan for the rest stays."""
        old, aside, before = self.at, self.aside, metres if which == 0 else 0.0
        line = substring(shapely.LineString(self.middle), before, before + self.length - metres)
        self._lay(shapely.get_coordinates(line))
        self.aside = np.interp(self.at + before, old, aside)
        self.cut[which] += metres

    def places(self) -> tuple[np.ndarray, np.ndarray]:
        """Where the points of the middle are moved to, without those that do not lead on then, and their numbers. A bend gets shorter when
        it is moved to its inner side; a road in front of a light then begins earlier, so that as many cars find room on it as before."""
        points = self.middle + self.aside[:, None] * self.right
        number = np.array(_leading_on(points, self.right))
        points = points[number]
        less = self.length - float(np.hypot(*np.diff(points, axis=0).T).sum())
        if self.at_a_light and less > 0.0:
            points[0] -= min(less, _BETWEEN_M) * _unit(points[1] - points[0])
        return points, number

    def drawn(self) -> np.ndarray:
        """The same as a line for netconvert."""
        return np.round(shapely.get_coordinates(shapely.LineString(self.places()[0]).simplify(0.02)), 2)

    def corner(self, which: int, metres: float) -> np.ndarray:
        """The point of an end that lies ``metres`` to the right of the middle, where the road is moved to."""
        line = self.drawn()
        return line[which] + metres * _across(line)[which]

    def ground(self, less: float = 0.0) -> Any:
        """The surface of its lanes where the road is moved to, each ``less`` metres narrower on both sides."""
        line = self.drawn()
        lanes = [(shapely.LineString(line + metres * _across(line)), width / 2 - less) for metres, width in self.lanes]
        return shapely.union_all([lane.buffer(half, cap_style="flat") for lane, half in lanes])


class _Foot(NamedTuple):
    """The places on a line beside some points."""

    at: np.ndarray
    step: np.ndarray  # the step of the line it lies on
    share: np.ndarray  # and how much of that step lies before it
    aside: np.ndarray  # how far the points lie to the right
    grows: np.ndarray  # the direction in which that distance grows
    ahead: np.ndarray


def _foot(line: np.ndarray, points: np.ndarray) -> _Foot:
    ahead = np.diff(line, axis=0)
    long = np.maximum(np.hypot(*ahead.T), 1e-9)
    begin = np.append(0.0, np.cumsum(long))
    at = shapely.line_locate_point(shapely.LineString(line), shapely.points(points))
    step = np.clip(np.searchsorted(begin, at, side="right") - 1, 0, len(long) - 1)
    ahead, share = (ahead / long[:, None])[step], np.clip((at - begin[step]) / long[step], 0.0, 1.0)
    # Beside a sharp bend the two steps that meet there may not agree where right is.
    bend = (share < 0.001) | (share > 0.999)
    right = np.where(bend[:, None], _across(line)[step + (share > 0.5)], np.column_stack([ahead[:, 1], -ahead[:, 0]]))
    away = points - line[step] - ahead * (share * long[step])[:, None]
    far = np.hypot(*away.T)
    sign = np.where((away * right).sum(1) < 0, -1.0, 1.0)
    grows = np.where(far[:, None] > 0.05, away * (sign / np.maximum(far, 1e-9))[:, None], right)
    return _Foot(at, step, share, sign * far, grows, ahead)


def _between_the_ends(line: np.ndarray, width: float, points: np.ndarray, at: np.ndarray, margin: float) -> np.ndarray:
    """Whether points beside a road, at the places ``at`` along its middle, lie between its begin and its end."""
    length, inside = float(np.hypot(*np.diff(line, axis=0).T).sum()), np.ones(len(points), dtype=bool)
    for tip, inner, from_end in ((line[0], line[1], at), (line[-1], line[-2], length - at)):
        inside &= (from_end > width + 2.0) | ((points - tip) @ _unit(inner - tip) > -margin)
    return inside


Gap = tuple[list[tuple[int, int, float]], float]  # road (0 or 1 of the pair), point, metres gained per metre aside; and the metres missing


def _gaps(one: _Road, other: _Road, side: np.ndarray, same_way: np.ndarray) -> list[Gap]:
    """What keeps the edge of ``one`` that looks at ``other`` off the ground of ``other``, reckoned from where both are planned now.

    For every point of ``one``: ``side``, on which side of ``other`` it belongs (1 right, -1 left, 0 nothing to keep), and ``same_way``, 1
    where the two run in one direction, else -1."""
    (line, number), (there, beside) = one.places(), other.places()
    side, facing = side[number], (-side * same_way * one.width / 2)[number]
    across = _across(line)
    across /= np.maximum(np.hypot(*across.T) / _ROUND, 1.0)[:, None]
    edge = np.vstack([line + facing[:, None] * across, one.corner(0, facing[0]), one.corner(-1, facing[-1])])
    number, side = np.append(number, number[[0, -1]]), np.append(side, side[[0, -1]])
    foot = _foot(there, edge)
    missing = other.width / 2 + _TOUCH_M - side * foot.aside
    gaps = []
    for row in np.flatnonzero((side != 0) & (missing > -_MOST_M) & _between_the_ends(there, other.width, edge, foot.at, 0.3)):
        grows, point, share = side[row] * foot.grows[row], int(number[row]), float(foot.share[row])
        before, after = (int(beside[foot.step[row] + more]) for more in (0, 1))
        gains = [(0, point, float(one.right[point] @ grows)), (1, before, -(1 - share) * float(other.right[before] @ grows)),
                 (1, after, -share * float(other.right[after] @ grows))]
        gaps.append((gains, float(missing[row]) + sum(gain * (one, other)[road].aside[at] for road, at, gain in gains)))
    return gaps


def _bending(at: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """For every inner point of a line what makes its bending out of the places of the point before it, itself and the one behind it; and the metres
    that each point of the line stands for."""
    gaps = np.maximum(np.diff(at), 0.05)
    before, after = gaps[:-1], gaps[1:]
    return (np.column_stack([2 / (before * (before + after)), -2 / (before * after), 2 / (after * (before + after))]),
            (np.append(gaps, 0.0) + np.append(0.0, gaps)) / 2)


def _who_lets_go_first(root: ET.Element, roads: Roads) -> set[tuple[str, str]]:
    """Every two roads at the end of which the cars of the first let those of the second go first, by the right-of-way table of their junction."""
    comes_from: dict[str, dict[int, str]] = defaultdict(dict)  # junction: the number of a way in its table, and the road the way comes from
    for link in root.findall("connection"):
        start, via = link.get("from", ""), link.get("via")
        if via and start in roads.edges:
            node, edge, lane = via[1:].rsplit("_", 2)
            comes_from[node][int(edge) + int(lane)] = start
    found = set()
    for junction in roads.junctions:
        ways = comes_from.get(junction.get("id", ""), {})
        for row in junction.findall("request"):
            start = ways.get(int(row.get("index", "0")))
            found |= {(start, ways[number]) for number, bit in enumerate(reversed(row.get("response", ""))) if start and bit == "1" and number in ways}
    return {(start, other) for start, other in found if start != other}


class _Wishes(NamedTuple):
    """What decides, next to the gaps, where the roads of a group lie."""

    ties: set[tuple[str, str]]  # roads that go on in one another: what one does at their node the other does too
    goals: dict[tuple[str, int], float | None]  # of an end: metres aside that line it up with the lanes in front; None: free
    weight: dict[str, float]
    redrawn: dict[str, np.ndarray]  # points that lay on another road: their bends on the map do not count


def _cheapest(rows: csr_matrix, price: np.ndarray, goal: np.ndarray, firm: int, places: np.ndarray) -> np.ndarray:
    """The places at which the sum of ``price`` times the square of what ``rows`` miss their ``goal`` by is lowest. From row ``firm`` on a row costs only
    while it is below its goal: a gap that is too narrow pushes like a stiff spring, one that is wide enough does nothing. Which gaps push comes out by
    turns: for those that are too narrow now the places follow from linear equations with a few unknowns in each. The roads go towards these places as
    far as the cost falls; on the way other gaps become too narrow, and it is their turn. ``places``: where to begin."""
    small = len(places) <= _SMALL

    def equations(some: Any, prices: np.ndarray, goals: np.ndarray) -> tuple[Any, np.ndarray]:
        priced = some.T * prices if small else some.T.multiply(prices).tocsr()
        return priced @ some, priced @ goals

    def solved(left: Any, right: np.ndarray) -> np.ndarray:
        return np.linalg.solve(left, right) if small else splu(left.tocsc(), permc_spec="MMD_AT_PLUS_A", diag_pivot_thresh=0.0,
                                                               options={"SymmetricMode": True}).solve(right)

    road, gap = (rows[:firm].toarray(), rows[firm:].toarray()) if small else (rows[:firm], rows[firm:])
    always, wish = equations(road, price[:firm], goal[:firm])
    stiff, wide = price[firm:], goal[firm:]
    misses = wide - gap @ places
    for _again in range(_SPRINGS):
        pushes = misses > 0.0
        springs, push = equations(gap[pushes], stiff[pushes], wide[pushes])
        way = solved(always + springs, wish + push) - places
        opens, begins, rises = gap @ way, way @ (always @ places - wish), way @ (always @ way)

        def falls(share: float) -> bool:
            """Whether the cost still falls after this share of the way."""
            return begins + share * rises < (stiff * opens) @ np.maximum(misses - share * opens, 0.0)

        share, low, high = 1.0, 0.0, 1.0
        while high - low > 1e-5 and not falls(1.0):
            share = (low + high) / 2
            low, high = (share, high) if falls(share) else (low, share)
        places, misses = places + share * way, misses - share * opens
        if np.abs(way).max() < _EVEN_M or (share == 1.0 and ((misses > 0.0) == pushes).all()):
            break
    return places


def _move(road: dict[str, _Road], names: list[str], gaps: list[tuple[tuple[str, str], Gap]], wishes: _Wishes) -> tuple[float, float]:
    """Move a group of roads aside so that every gap gets what it misses, at the lowest price: every metre of road pays for the square of its move and
    of its bending. Returns the longest step of a point, and the metres that the worst gap misses still."""
    first = dict(zip(names, np.cumsum([0, *(len(road[name].at) for name in names)]).tolist()))
    rows: list[Any] = []  # gains, number of the row, points
    price: list[Any] = []
    goal: list[Any] = []

    def pay(points: Any, gains: Any, prices: Any, goals: Any = 0.0) -> None:
        """One row for each row of ``points``: the sum of their places times ``gains``."""
        points = np.atleast_2d(points)
        rows.append((np.broadcast_to(gains, points.shape).ravel(), np.repeat(sum(map(len, price)) + np.arange(len(points)), points.shape[1]), points.ravel()))
        price.append(np.broadcast_to(prices, len(points)))
        goal.append(np.broadcast_to(goals, len(points)))

    ties = [tie for tie in sorted(wishes.ties) if tie[0] in first and tie[1] in first]
    tied = {(before, -1) for before, _after in ties} | {(after, 0) for _before, after in ties}
    turning = _FADE_M ** 4 / _STEP_M ** 3
    for name in names:
        one, own = road[name], first[name] + np.arange(len(road[name].at))
        worth, (bends, metres) = one.width ** 0.5 * wishes.weight.get(name, 1.0), _bending(one.at)
        pay(own[:, None], 1.0, worth * metres)
        three = np.arange(len(bends))[:, None] + np.arange(3)
        bent = ((bends[:, :, None] * one.middle[three]).sum(1) * one.right[1:-1]).sum(1)
        pay(own[three], bends, worth * _FADE_M ** 4 * metres[1:-1], -bent * wishes.redrawn[name][1:-1] if name in wishes.redrawn else 0.0)
        for which, beside in ((0, 1), (-1, -2)):
            aside = wishes.goals.get((name, which), 0.0)
            if aside is not None and (name, which) not in tied:
                pay(own[which], 1.0, worth * _FADE_M * (_LINE_UP if (name, which) in wishes.goals else _STAY), aside)
            if (name, which) not in wishes.goals and (name, which) not in tied:  # a stop line that stays does not turn either
                pay(own[[which, beside]], (1.0, -1.0), worth * turning)
    for before, after in ties:  # at one place, and in one direction
        last, begin, worth = first[before] + len(road[before].at) - 1, first[after], 2 * max(road[before].width, road[after].width) ** 0.5
        pay([last, begin], (1.0, -1.0), worth * 2000 * _FADE_M)
        pay([last - 1, last, begin, begin + 1], (1.0, -1.0, -1.0, 1.0), worth * turning)
    firm = sum(map(len, price))
    rows.append(tuple(zip(*((gain, number, first[pair[which]] + point) for number, (pair, (gains, _metres)) in enumerate(gaps, firm)
                            for which, point, gain in gains))))
    price.append(np.full(len(gaps), _STIFF))
    goal.append([metres for _pair, (_gains, metres) in gaps])
    gains, number, points = map(np.concatenate, zip(*rows))
    bill, wanted = csr_matrix((gains, (number.astype(int), points.astype(int)))), np.concatenate(goal)
    places = _cheapest(bill, np.concatenate(price), wanted, firm, np.concatenate([road[name].aside for name in names]))
    step = 0.0
    for name in names:
        aside = places[first[name]:first[name] + len(road[name].at)]
        step = max(step, float(np.abs(aside - road[name].aside).max()))
        road[name].aside = aside
    return step, float((wanted - bill @ places)[firm:].max())


class _Plan:
    """Where the roads are to lie. Everything is worked out from the drawing of the network; netconvert only draws the result."""

    def __init__(self, root: ET.Element) -> None:
        self.roads, self.left_hand = Roads(root), root.get("lefthand") == "true"
        self.told = Roads(_copied(root))  # the same roads, with ends of their own wherever one may move
        self.told_at: set[str] = set()
        self.beyond: dict[tuple[str, int], float] = {}  # metres by which a road was drawn beyond the end of its line
        self.grounds = {name: ground_of(edge) for name, edge in self.roads.edges.items()}
        self.drawn = dict(self.grounds)
        self.shared = _shared(self.roads, self.grounds, 0.05)
        self.drawn_m2 = {row.pair: row.m2 for row in self.shared}
        self.road: dict[str, _Road] = {}
        self.pairs: dict[tuple[str, str], list[Any]] = {}  # roads to be held apart, with the ground they shared, drawn or planned
        self.ties: set[tuple[str, str]] = set()
        self.loose: set[tuple[str, str]] = set()  # ties that would bring too many roads together: the end stays where it is
        self.settled: set[tuple[str, str]] = set()  # the pairs, and roads in a row or across, which are only made shorter
        self.largest = (0, 0)  # points and roads of the largest group that was solved at once
        self.ended: set[str] = set()
        self.spared: dict[tuple[tuple[str, str], int], float] = {}  # a fork or a merge of a pair: the metres one may still give up for the other
        self.tried: set[tuple[tuple[str, str], int]] = set()  # the forks and merges of pairs where another way was tried
        self.tries: dict[str, int] = {}  # road: how often its group was settled another way
        self.refused: dict[tuple[str, str], str] = {}
        self.outlined: set[str] = set()  # nodes that need an outline
        self.cramped: set[str] = set()  # roads of groups that have no room
        self.pushed: dict[str, int] = {}  # 0: shared ground on the drawing; 1: another road was pushed onto it; 2: and onto it that one
        self.spread: set[str] = set()  # roads of groups that would push one road after the other aside
        self._stale: set[str] = set()  # roads whose group has to be settled again
        self._into: dict[str, list[tuple[str, int, int]]] = {}  # other road, its lane, own lane
        self._out_of: dict[str, list[tuple[str, int, int]]] = {}
        for start, a, end, b in self.roads.links:
            self._into.setdefault(end, []).append((start, a, b))
            self._out_of.setdefault(start, []).append((end, b, a))
        self._after = {name: after for name in self.roads.edges if (after := self._goes_on_in(name))}
        self._before = {after: name for name, after in self._after.items()}
        self._lets_go_first = _who_lets_go_first(root, self.roads)
        self.goes_first: set[tuple[str, str]] = set()  # a road and the one that lets its cars go first: where netconvert has to be told
        self._room: dict[str, float] = {}
        self._wide: dict[tuple[str, int], tuple[float, float]] = {}  # of an end: the metres on a wider road, and how far aside that road ends

    def _goes_on_in(self, name: str) -> str | None:
        """The road that takes this one on: lane by lane, or because no other road is at the node. Not over a long junction: a car has room
        there to go over to a road that lies further aside."""
        node = self.roads.end(name)
        here = self.at(node)
        only = here[1] if len(here) == 2 and here[0] == name and not self.roads.turns_back(*here) else None
        after = self.roads.next_road(name) or only
        if not after or min(self.roads.length(name), self.roads.length(after)) < CAR_M:
            return None
        end, begin = (points_of(self.roads.edges[road].findall("lane")[0].get("shape", ""))[which] for road, which in ((name, -1), (after, 0)))
        return after if math.dist(end, begin) <= _NEAR_M else None

    def _as_told(self, name: str) -> _Road:
        line, (right_m, lanes) = np.array(line_of(self.told, name)), _lanes_beside(self.roads, name)
        return _Road(line + right_m * _across(line), lanes, self.roads.end(name) in self.roads.lights)

    def nodes(self, name: str) -> tuple[str, str]:
        return self.roads.start(name), self.roads.end(name)

    def at(self, node: str) -> list[str]:
        return [*self.roads.incoming.get(node, ()), *self.roads.outgoing.get(node, ())]

    def of(self, name: str) -> _Road:
        """A road that may move. All roads at its nodes get ends of their own, as they will when the plan is drawn."""
        if name not in self.road:
            for node in set(self.nodes(name)) - self.told_at:
                self.told_at.add(node)
                self.beyond |= {(end.road, -int(end.last)): max(0.0, -end.cut_m) for end in ends_at(self.told, node)}
                tell_ends(self.told, [node])
                for other in self.at(node):
                    self.grounds[other] = self._as_told(other).ground(_TOUCH_M)
            self.road[name] = self._as_told(name)
        return self.road[name]

    def moved(self) -> set[str]:
        return {name for name, one in self.road.items() if one.moved}

    def drawn_as(self, name: str) -> _Road:
        """A road as it will be drawn at a node where another one moves."""
        return self.road[name] if name in self.road else self._as_told(name)

    def groups(self, solved: bool = False) -> list[set[str]]:
        """Roads that are accepted or refused together. ``solved``: only those whose places hang on each other."""
        group: dict[str, set[str]] = {}
        for first, second in [*(self.pairs if solved else self.settled), *self.ties]:
            together = group.get(first, {first}) | group.get(second, {second})
            group.update(dict.fromkeys(together, together))
        return sorted({id(names): names for names in group.values()}.values(), key=min)

    def too_many(self, first: str, second: str) -> bool:
        """Whether two roads would bring more points together than are solved at once."""
        names = {first, second}.union(*(names for names in self.groups(solved=True) if names & {first, second}))
        return sum(len(self.of(name).at) for name in names) > _MOST_TOGETHER

    # What the map says about two roads that part or meet.

    def in_front(self, name: str, which: int) -> list[tuple[str, int, int]]:
        """The lanes that lead into a road at its begin (0), or that it leads into at its end (-1)."""
        return (self._into if which == 0 else self._out_of).get(name, [])

    def forks(self, first: str, second: str) -> list[tuple[str, int]]:
        """The nodes where two roads part (0) or meet (-1)."""
        return [(own, which) for which in (0, -1) if (own := self.nodes(first)[which]) == self.nodes(second)[which]]

    def surplus(self, first: str, second: str, which: int) -> int:
        """How many lanes two roads have together more than the lanes that lead into them, or that they lead into."""
        front = {row[:2] for name in (first, second) for row in self.in_front(name, which)}
        return len(self.roads.lanes[first]) + len(self.roads.lanes[second]) - len(front)

    def turn(self, name: str, which: int) -> float:
        """Degrees between a road and the straightest of the roads in front of it."""
        own, lines = line_of(self.roads, name), [line_of(self.roads, other) for other in {row[0] for row in self.in_front(name, which)}]
        return min((heading_change(line, own) if which == 0 else heading_change(own, line) for line in lines), default=180.0)

    def who_gives_way(self, first: str, second: str, which: int) -> tuple[str, str, bool]:
        """Of two roads that part or meet the one that gives way, the other one, and whether that is the main road: it goes straight on
        where the other turns off, or is the more important one."""
        turns = {name: self.turn(name, which) for name in (first, second)}
        rank = {name: int(self.roads.edges[name].get("priority") or 0) for name in (first, second)}
        if abs(turns[first] - turns[second]) > _TURN_DEG:
            lesser = max(turns, key=lambda name: turns[name])
        else:
            lesser = min((first, second), key=lambda name: (rank[name], self.of(name).width, self.roads.length(name)))
        return lesser, second if lesser == first else first, abs(turns[first] - turns[second]) > _TURN_DEG or rank[first] != rank[second]

    def yields(self, first: str, second: str) -> str:
        """Of two roads that meet without a light the one whose cars let those of the other go first; empty when neither does, or both."""
        lets = (first, second) in self._lets_go_first, (second, first) in self._lets_go_first
        if lets[0] == lets[1] or self.nodes(first)[1] != self.nodes(second)[1] or self.nodes(first)[1] in self.roads.lights:
            return ""
        return first if lets[0] else second

    def turned_round(self, lets_go_first: set[tuple[str, str]]) -> set[tuple[str, str]]:
        """Of every two roads that were settled and have changed sides in a new drawing the one that had the right of way, and the other one."""
        found = set()
        for pair in self.settled:
            lesser = self.yields(*pair)
            other = pair[1] if lesser == pair[0] else pair[0]
            if lesser and (other, lesser) in lets_go_first and (lesser, other) not in lets_go_first:
                found.add((other, lesser))
        return found

    def who_ends(self, first: str, second: str, which: int) -> tuple[str, str, bool]:
        """The same for two roads with no room for both up to their node: first the one that ends where it is clear of the other. Where they
        meet it is the one whose cars wait for those of the other, whichever of the two turns off."""
        lesser = self.yields(first, second) if which else ""
        return (lesser, second if lesser == first else first, True) if lesser else self.who_gives_way(first, second, which)

    def spans(self, name: str, grounds: list[Any]) -> list[tuple[float, float]]:
        """From where to where along a road every piece of some shared ground lies."""
        way = shapely.LineString(self.of(name).middle)
        at = [shapely.line_locate_point(way, shapely.points(shapely.get_coordinates(part)))
              for ground in grounds for part in getattr(ground, "geoms", [ground]) if not part.is_empty]
        return [(float(part.min()), float(part.max())) for part in at]

    def reach(self, name: str, which: int, grounds: list[Any]) -> float:
        """How far shared ground reaches along a road from one of its ends; 0.0 when it does not lie at this end."""
        one = self.of(name)
        spans = [sorted((one.from_end(which, begin), one.from_end(which, end))) for begin, end in self.spans(name, grounds)]
        return max((far for near, far in spans if near < _END_M), default=0.0)

    # One ends where it is clear.

    def room(self, name: str) -> float:
        """Metres from the begin of a road to the light it leads to, when no road comes in or goes out before it; infinite without a light."""
        if name not in self._room:
            row = [name]
            while (node := self.roads.end(row[-1])) not in self.roads.lights:
                onward = [other for other in self.roads.outgoing.get(node, ()) if self.roads.end(other) != self.roads.start(row[-1])]
                if len(onward) != 1 or onward[0] in row or [other for other in self.roads.incoming[node]
                                                            if self.roads.start(other) != self.roads.end(onward[0])] != row[-1:]:
                    row.clear()
                    break
                row += onward
            self._room[name] = sum(map(self.roads.length, row)) if row else math.inf
        return self._room[name]

    def spare(self, name: str) -> float:
        """Metres that a road can give up: it keeps ``_LEAST_M``, and room for two cars in front of the light it leads to."""
        one = self.of(name)
        return min(one.length - _LEAST_M, self.room(name) - sum(one.cut) - 2 * CAR_M) - _MORE_M

    def to_clear(self, name: str, other: str, which: int, aside: float = 0.0) -> float:
        """Metres that one road has to give up at this end to be clear of the other, or to be so when each moves ``aside``; and a metre more: else
        the two still press on each other with their corners."""
        metres = self.reach(name, which, [shapely.intersection(self.of(name).ground(aside - _TOUCH_M), self.of(other).ground(aside - _TOUCH_M))])
        return metres + _BETWEEN_M / 2 if metres > 0.0 else 0.0

    def end_where_clear(self, first: str, second: str) -> None:
        """Let one of two roads end where it is clear of the other, when there is no room for both side by side: two lanes more than in front
        of them, and no light that both wait at. It gives up a quarter at most, when it is at least halfway clear then. Where it is not, it gives up
        only what the other road needs to stay in its lanes (``make_way``)."""
        for node, which in self.forks(first, second):
            if self.surplus(first, second, which) < 2 or (which and node in self.roads.lights):
                continue
            lesser, other, _clear = self.who_ends(first, second, which)
            metres, most = self.to_clear(lesser, other, which), min(max(_LOST_M, _LOST_SHARE * self.roads.length(lesser)), self.spare(lesser))
            if 0.0 < metres <= 2 * most:
                self.cut(lesser, which, min(metres, most))
                return
            if metres > 0.0:
                self.spared[(first, second), which] = most

    def make_way(self) -> bool:
        """Where a road that goes straight on had to leave its lanes, let the one beside it begin later, or end earlier, a few metres at a time, until
        the first one has room to go aside behind the place where they part. Returns whether there is something to settle anew."""
        found = False
        for (pair, which), most in self.spared.items():
            if pair not in self.pairs:
                continue
            lesser, main, clear = self.who_ends(*pair, which)
            rest, aside = most - self.of(lesser).cut[which], self.of(main).aside[which] - (self.line_up(main, which) or 0.0)
            if clear and abs(aside) > LANE_WIDTH_M / 2 and rest > _BETWEEN_M / 2:
                self.cut(lesser, which, min(rest, _BETWEEN_M))
                self._stale.add(lesser)
                found = True
        return found

    def other_way(self, names: set[str], spoilt: set[str]) -> bool:
        """For roads that would be spoilt beside each other, one way more, at all their forks and merges without a light at once. The one that gives
        way ends where it is clear of the other, though it loses more than usual, and next time a little further on, where a bend may lie behind it.
        When all it can give up is too little, where two roads meet, the other one ends beside it: nobody's way leads over the other road. When it has
        nothing left the other one ends where it is clear."""
        ends = [(pair, which) for pair in self.pairs if pair[0] in names and spoilt & set(pair) for node, which in self.forks(*pair)
                if not (which and node in self.roads.lights)]
        for name in names if ends else ():
            self.of(name).aside[:] = 0.0
        found = False
        for pair, which in ends:
            lesser, other, _clear = self.who_ends(*pair, which)
            needs = self.to_clear(lesser, other, which, _ASIDE_M)
            if (pair, which) in self.tried and lesser in spoilt:
                needs += _LOST_M
            self.tried.add((pair, which))
            metres = min(needs, self.spare(lesser))
            if metres >= _BETWEEN_M:
                self.cut(lesser, which, metres)
                if metres < needs and which and (beside := min(self.of(lesser).cut[which] - self.of(other).cut[which], self.spare(other))) > 0.0:
                    self.cut(other, which, beside)
            elif 0.0 < (metres := self.to_clear(other, lesser, which, _ASIDE_M)) <= self.spare(other):
                self.cut(other, which, metres)
            else:
                continue
            found = True
        if found:
            self._stale |= names
            self.spread -= names
        return found

    def cut(self, name: str, which: int, metres: float) -> None:
        self.of(name).shorten(which, metres)
        self.ended.add(name)

    def end_before(self, first: str, second: str) -> bool:
        """Let one of two roads that cross at their node end before the ground of the other, at a light too: no stop line lies on another
        road. First the one whose cars let those of the other go first, or the less important one; if half of it is left."""
        for node in sorted(set(self.nodes(first)) & set(self.nodes(second))):
            order = sorted((first, second), key=lambda name: (name != self.yields(first, second), int(self.roads.edges[name].get("priority") or 0),
                                                              self.of(name).width, name))
            for name, other in (order, order[::-1]):
                which = 0 if self.nodes(name)[0] == node else -1
                metres = self.to_clear(name, other, which)
                if 0.0 < metres <= min(self.spare(name), self.of(name).length - self.roads.length(name) / 2):
                    self.cut(name, which, metres)
                    return True
        return False

    def take_back(self, first: str, second: str, ground: Any) -> None:
        """Part two roads in a row, half a metre at a time, first the one that was drawn further beyond the end of its line, and last a
        road that has just room for two cars in front of its light."""
        node = min(set(self.nodes(first)) & set(self.nodes(second)), key=lambda node: (ground.distance(shapely.Point(self.roads.place[node])), node))
        which = {name: 0 if self.nodes(name)[0] == node else -1 for name in (first, second)}
        beyond = {name: self.beyond.get((name, which[name]), 0.0) for name in which}

        def spare(name: str) -> tuple[bool, float, float]:
            one = self.of(name)
            return not one.at_a_light or one.length >= 2 * CAR_M + _MORE_M, round(beyond[name], 1), one.length

        for _half_metre in range(80):
            if self.of(first).ground().distance(self.of(second).ground()) >= _BETWEEN_M:
                break
            name = max(which, key=spare)
            beyond[name] -= 0.5
            if self.of(name).length > 1.0:
                self.of(name).shorten(which[name], 0.5)

    def settle(self, row: Shared) -> None:
        """Choose the way in which two roads come off each other."""
        first, second = row.pair
        if min(map(self.roads.length, row.pair)) < CAR_M:
            self.refused[row.pair] = "a piece shorter than a car"
            return
        self.settled.add(row.pair)
        self._stale |= set(row.pair)
        drawn = self.drawn_m2.get(row.pair, 0.0) > SHARED_M2
        step = 0 if drawn else 1 + min((self.pushed[name] for name in row.pair if name in self.pushed), default=0)
        for name in row.pair:
            self.pushed[name] = min(step, self.pushed.get(name, step))
        if row.kind == "across":
            if not self.end_before(first, second):
                self.refused[row.pair] = "they cross, and neither can end before the other"
                self.settled.discard(row.pair)
        elif row.pair in self.pairs:
            self.pairs[row.pair].append(row.ground)
        elif not row.beside:
            self.take_back(first, second, row.ground)
        elif self.too_many(first, second):
            self.refused[row.pair] = "too many roads hang together"
            self.settled.discard(row.pair)
        elif shapely.intersection(self.of(first).ground(_TOUCH_M), self.of(second).ground(_TOUCH_M)).area > _ROUNDING_M2:
            self.end_where_clear(first, second)
            self.pairs[row.pair] = [row.ground]

    # Beside each other.

    def line_up(self, name: str, which: int) -> float | None:
        """Metres aside by which the lanes of a road go straight on from the lanes in front of them."""
        one, metres = self.of(name), []
        ahead = one.ahead[which]
        for other, lane, own in self.in_front(name, which):
            shape = np.array(points_of(self.roads.edges[other].findall("lane")[lane].get("shape", "")))
            tip, way = (shape[-1], _unit(shape[-1] - shape[-2])) if which == 0 else (shape[0], _unit(shape[1] - shape[0]))
            far = float((one.middle[which] - tip) @ ahead)
            if way @ ahead >= _STRAIGHT and abs(far) <= _NEAR_M:
                metres.append(float((tip + way * far / (way @ ahead) - one.middle[which]) @ one.right[which]) - one.lanes[own][0])
        return float(np.mean(metres)) if metres else None

    def sides(self, first: _Road, second: _Road, pair: tuple[str, str]) -> list[tuple[np.ndarray, np.ndarray]]:
        """For the points of both roads: on which side of the other road they belong, and whether the two run the same way there.

        Each piece of shared ground decides for ``_ZONE_M`` before and behind it; pieces closer together decide together."""
        foot, at = _foot(second.middle, first.middle), first.at
        along = (first.ahead * foot.ahead).sum(1)
        use = (np.abs(along) >= _PARALLEL) & _between_the_ends(second.middle, second.width, first.middle, foot.at, 1.0)
        side, same_way = np.zeros(len(at)), np.ones(len(at))
        zones: list[list[float]] = []
        for begin, end in sorted(self.spans(pair[0], self.pairs[pair])):
            if zones and begin - zones[-1][1] <= _ZONE_M:
                zones[-1][1] = max(zones[-1][1], end)
            else:
                zones.append([begin, end])
        for begin, end in zones:
            zone = (at > begin - _ZONE_M) & (at < end + _ZONE_M)
            near = use & (at > begin - _STEP_M) & (at < end + _STEP_M)
            way = float(np.sign(along[near if near.any() else use & zone].sum()) or 1.0)
            told = use & zone & (np.sign(along) == way)
            if not told.any():
                continue
            if np.abs(foot.aside[told]).max() >= _APART_M:
                value = float(np.sign(foot.aside[told].sum()) or 1.0)
            elif way < 0:  # opposite directions on one line
                value = 1.0 if self.left_hand else -1.0
            else:  # the right lanes lead into the right one of two roads, or the right one leads into them
                which = 0 if self.nodes(pair[0])[0] == self.nodes(pair[1])[0] else -1
                lanes = [np.mean([row[1] for row in self.in_front(name, which)] or [0.0]) for name in pair]
                value = 1.0 if (lanes[0] <= lanes[1]) != self.left_hand else -1.0
            side[zone], same_way[zone] = value, way
        nearest = np.clip(np.searchsorted(at, _foot(first.middle, second.middle).at), 0, len(at) - 1)
        return [(side, same_way), (-side[nearest] * same_way[nearest], same_way[nearest])]

    def wishes(self, roads: set[str]) -> _Wishes:
        """What decides where these roads lie, which are whole groups."""
        wishes = _Wishes(self.ties, {}, {}, {})
        self._wide = {end: wide for end, wide in self._wide.items() if end[0] not in roads}
        for pair, grounds in ((pair, grounds) for pair, grounds in self.pairs.items() if pair[0] in roads):
            for name in pair:  # an end that another road lies on is free to move
                wishes.goals.update({(name, which): None for which in (0, -1)
                                     if self.reach(name, which, grounds) > 0.0 and (name, which) not in wishes.goals})
            for _node, which in self.forks(*pair):
                reach = {name: self.reach(name, which, grounds) for name in pair}
                if not any(reach.values()):
                    continue
                lined_up = {name: self.line_up(name, which) for name in pair}
                if self.surplus(*pair, which) >= 2:
                    lesser, main, clear = self.who_ends(*pair, which)
                    clear = clear and not self.of(main).cut[which]  # else both end before the node, beside each other
                    if clear:
                        wishes.goals[main, which] = lined_up[main] or 0.0
                else:
                    lesser, main, clear = self.who_gives_way(*pair, which)
                    wishes.goals.update({(name, which): metres for name, metres in lined_up.items() if metres is not None})
                    beside = sum(self.of(name).width for name in pair) / 2 + 2 * _TOUCH_M
                    self._wide |= {(name, which): max((metres, beside), self._wide.get((name, which), (0.0, 0.0))) for name, metres in reach.items()}
                if clear:
                    wishes.weight[main] = _MAIN
                    one = self.of(lesser)
                    on_it = one.from_end(which, one.at) <= self.reach(lesser, which, grounds[:1])
                    wishes.redrawn[lesser] = np.maximum(wishes.redrawn.get(lesser, 0.0), on_it.astype(float))
        for name in roads:  # one that goes on in another takes it along
            for which, tie in ((0, (self._before.get(name), name)), (-1, (name, self._after.get(name)))):
                if None not in tie and tie not in self.loose:
                    wishes.goals.setdefault((name, which), None)
        return wishes

    def push(self) -> None:
        """Move the roads of every group that changed aside. More than once, from where they are then: a road that is moved also turns
        a little, and where one would go too far the other ones go further."""
        groups = [names for names in self.groups(solved=True) if names & self._stale]
        wishes = self.wishes(set().union(*groups))
        for names in groups:
            self.largest = max(self.largest, (sum(len(self.of(name).at) for name in names), len(names)))
            pairs, rows, missing = [pair for pair in self.pairs if pair[0] in names], [], 0.0
            sides = {pair: self.sides(self.of(pair[0]), self.of(pair[1]), pair) for pair in pairs}
            for _again in range(4):
                rows += [(way, gap) for pair in pairs for way, side in zip((pair, pair[::-1]), sides[pair])
                         for gap in _gaps(self.of(way[0]), self.of(way[1]), *side)]
                if not rows:
                    break
                step, missing = _move(self.road, sorted(names), rows, wishes)
                if step < _TOUCH_M / 2:
                    break
                rows += [((name, name), ([(0, int(point), -float(np.sign(self.of(name).aside[point])))], _TOUCH_M - float(self.most(name)[point])))
                         for name in sorted(names) for point in np.flatnonzero(self.too_far(name) > 0.0)]
            self.cramped = self.cramped - names | (names if missing > _TOUCH_M else set())
        self._stale.clear()

    def run(self) -> dict[str, str]:
        """Settle what shares ground, then what would share ground with the roads where they are planned, until nothing does. Returns the
        roads that this would spoil, with the reason."""
        fresh = [row for row in self.shared if row.m2 > SHARED_M2 and row.pair not in self.refused and row.pair not in self.settled]
        for _round in range(ROUNDS):
            for row in fresh:
                self.settle(row)
            self.push()
            while self.make_way():
                self.push()
            moved, lost = self.moved(), self.lost()
            lies = self.grounds | {name: self.road[name].ground(_TOUCH_M) for name in moved}
            tips = {name: self.road[name].drawn()[[0, -1]] for name in moved}
            rows = [row for row in _shared(self.roads, lies, _ROUNDING_M2, moved.union(*self.settled), tips) if self.grown(row)]
            # A place that is lost does not look for more: its roads are pushed far aside there, and would come to lie on ever more others.
            fresh = [row for row in rows if not lost & set(row.pair) and len(self.pairs.get(row.pair, ())) < _GIVE_UP and self.may_join(row)]
            ties = {(a, b) for name in moved - lost for a, b, which in ((name, self._after.get(name), -1), (self._before.get(name), name, 0))
                    if a and b and a != b and abs(self.road[name].aside[which]) > _STILL_M} - self.ties - self.loose
            if not ties and not fresh:
                break
            for tie in sorted(ties):
                (self.loose if self.too_many(*tie) else self.ties).add(tie)
                self._stale |= set(tie)
                step = min(self.pushed.get(name, _MOST_PUSHES) for name in tie)
                for name in tie:
                    self.pushed.setdefault(name, step)
        on_and_on = self.spread.union(*(names for names in self.groups(solved=True) if names & self.spread))
        spoilt = {name: f"no room beside {mate}" for row in rows for name, mate in (row.pair, row.pair[::-1]) if name not in on_and_on}
        spoilt |= dict.fromkeys(self.spread, "it would push one road after the other aside")
        return spoilt | {name: reason for name in self.road.keys() - on_and_on if (reason := self.wrong(name))}

    def most(self, name: str) -> np.ndarray:
        """How far every point of a road may move aside: ``_MOST_M``, and where it lies on a wider road that it leaves or enters as far as it takes
        to lie beside that one. The map draws it to the middle of that road."""
        one = self.of(name)
        most = np.full(len(one.at), _MOST_M)
        for which in (0, -1):
            reach, metres = self._wide.get((name, which), (0.0, 0.0))
            most[one.from_end(which, one.at) <= reach] = max(_MOST_M, metres)
        return most

    def too_far(self, name: str) -> np.ndarray:
        """Metres by which every point of a road would move further than it may."""
        return np.abs(self.of(name).aside) - self.most(name)

    def find_places(self) -> None:
        """Plan until no road would be spoilt. Every group of roads has tries of its own: one that has used them up stays as it is drawn, and the
        others go on."""
        changed = True
        while changed:
            spoilt, changed = self.run(), False
            for names in self.groups():
                if bad := sorted(names & spoilt.keys()):
                    tries = 1 + max(self.tries.get(name, 0) for name in names)
                    self.tries |= dict.fromkeys(names, tries)
                    if tries <= _TRIES and self.other_way(names, set(bad)):
                        changed = True
                    else:
                        changed |= self.refuse(names, f"{bad[0]}: {spoilt[bad[0]]}")

    def lost(self) -> set[str]:
        """Roads of groups for which the plan is no answer: there is no room, a road would go too far, or one pushes the next."""
        bad = self.cramped | self.spread | {name for name in self.road if self.too_far(name).max() > 0.0}
        return bad.union(*(names for names in self.groups(solved=True) if names & bad))

    def grown(self, row: Shared) -> bool:
        """Whether a pair shares ground because one of the two moved. An end that is only told is cut square, and may touch a neighbour
        with a corner: that brings no pair in, else one place would lead to the next through the whole city."""
        corner = 0.0 if row.pair in self.settled else shapely.intersection(self.grounds[row.first], self.grounds[row.second]).area
        known = max(m2 if m2 <= SHARED_M2 else 0.0 for m2 in (self.drawn_m2.get(row.pair, 0.0), corner))
        return row.pair not in self.refused and row.m2 > known + _ROUNDING_M2

    def may_join(self, row: Shared) -> bool:
        """Whether two roads may be settled that only share ground because one was pushed onto the other. A push is passed on twice at
        most. Where it would go further the first move is the wrong answer, and its group is settled another way, or not at all."""
        known = [self.pushed[name] for name in row.pair if name in self.pushed]
        if len(known) == 2 or min(known, default=0) < _MOST_PUSHES:
            return True
        for names in self.groups(solved=True):
            if names & set(row.pair):
                self.spread |= {name for name in names if self.pushed.get(name) == 0}
        return False

    def wrong(self, name: str) -> str:
        """What the plan would spoil on a road; empty when nothing."""
        one, length = self.road[name], self.roads.length(name)
        if length - one.length > max(_LOST_M, _LOST_SHARE * length) and name not in self.ended:
            return f"it would lose {length - one.length:.0f} m"
        if (beyond := self.too_far(name)).max() > 0.0:
            return f"it would move {abs(one.aside[beyond.argmax()]):.1f} m"
        bent = _bend(one.drawn()) - _bend(one.middle)
        return f"it would bend by {bent:.0f} degrees more" if bent > _BEND_DEG else ""

    def refuse(self, names: set[str], reason: str) -> bool:
        """Leave a group of roads as it is drawn. Returns whether there was anything to take back."""
        pairs = [pair for pair in self.settled if pair[0] in names]
        for pair in pairs:
            self.refused[pair] = reason
            self.settled.discard(pair)
            self.pairs.pop(pair, None)
        self.ties -= {tie for tie in self.ties if tie[0] in names}
        for name in names:
            self.road.pop(name, None)
            self.pushed.pop(name, None)
            self.ended.discard(name)
        self.spread -= names
        self.cramped -= names
        return bool(pairs)


def _bend(points: np.ndarray) -> float:
    """The sharpest turn of a line, in degrees, between ``_STEP_M`` metres before and behind a place."""
    line = shapely.LineString(points)
    at = np.arange(_STEP_M, max(line.length - _STEP_M, _STEP_M) + 0.01, _STEP_M / 4)
    here, before, behind = (shapely.get_coordinates(shapely.line_interpolate_point(line, at + more)) for more in (0.0, -_STEP_M, _STEP_M))
    return max((heading_change([tuple(a), tuple(b)], [tuple(b), tuple(c)]) for a, b, c in zip(before, here, behind)), default=0.0)


def _outline(plan: _Plan, node: str) -> list[Point]:
    """A junction through the corners of all its roads where they are planned, counter-clockwise."""
    ends = [[one.corner(0, one.width / 2), one.corner(0, -one.width / 2)] for one in map(plan.drawn_as, plan.roads.outgoing.get(node, ()))]
    ends += [[one.corner(-1, -one.width / 2), one.corner(-1, one.width / 2)] for one in map(plan.drawn_as, plan.roads.incoming.get(node, ()))]
    centre = np.mean(ends, axis=(0, 1))
    ends.sort(key=lambda corners: float(np.arctan2(*(np.mean(corners, axis=0) - centre)[::-1])))
    return [(round(float(x), 2), round(float(y), 2)) for corners in ends for x, y in corners]


def _covered_m2(outline: list[Point], roads: Iterable[Any]) -> float:
    """How much ground of its roads a junction covers."""
    return shapely.make_valid(shapely.Polygon(outline)).intersection(shapely.union_all(list(roads))).area if len(outline) > 2 else 0.0


def _drawn(net: Net, plan: _Plan) -> ET.ElementTree | None:
    """The network with every road where it is planned, or None with the reason in ``net.error``."""
    trial = net.copy()
    trial.keep_ends()
    roads, written = Roads(trial.root), plan.moved()
    for name in plan.moved():
        # Two directions of one road that are drawn from the middle of both (roadCenter): netconvert does so only while they share a line.
        written |= {other for other in roads.outgoing[roads.end(name)] if roads.end(other) == roads.start(name)
                    and {roads.edges[way].get("spreadType") for way in (name, other)} == {"roadCenter"}}
    nodes = {node for name in written for node in plan.nodes(name)}
    tell_ends(roads, sorted(nodes))
    for name in written:
        roads.edges[name].set("spreadType", "center")
        set_line(roads.edges[name], [(float(x), float(y)) for x, y in plan.drawn_as(name).drawn()])
    for junction in roads.junctions:
        if junction.get("id") in nodes:  # an outline from before was made for roads that end elsewhere
            junction.attrib.pop("customShape", None)
        if junction.get("id") in nodes & plan.outlined:
            junction.set("shape", " ".join(f"{x},{y}" for x, y in _outline(plan, junction.get("id", ""))))
            junction.set("customShape", "1")
    patch = ET.Element("connections")
    for first, second in sorted(plan.goes_first):
        for onward in sorted(roads.ways[first].keys() & roads.ways[second].keys()):
            ET.SubElement(patch, "prohibition", prohibitor=f"{first}->{onward}", prohibited=f"{second}->{onward}")
    tree = trial.convert(patch=patch, patch_option="--connection-files") if len(patch) else trial.convert()
    net.error = trial.error
    return tree


def _as_drawn(before: Roads, after: Roads, name: str) -> bool:
    """Whether a road lies to the centimetre where it lay."""
    return [lane.get("shape") for lane in before.edges[name].findall("lane")] == [lane.get("shape") for lane in after.edges[name].findall("lane")]


def _misdrawn(plan: _Plan, name: str, after: Roads) -> dict[str, str]:
    """The nodes where netconvert ends a road elsewhere than it was planned, or than it was before, and what it did there."""
    moved, found = name in plan.moved(), {}
    line = plan.road[name].drawn() if moved else None
    for which, node in zip((0, -1), plan.nodes(name)):
        before, now = (np.mean([points_of(lane.get("shape", ""))[which] for lane in roads.edges[name].findall("lane")], axis=0)
                       for roads in (plan.roads, after))
        metres = float(np.hypot(*(now - (line[which] if moved else before))))
        if metres > _EXACT_M:
            found[node] = f"netconvert ends it {metres:.0f} m from its place"
    return found


def _driven_over(root: ET.Element, roads: Roads, nodes: set[str]) -> dict[tuple[str, str, str], tuple[float, bool]]:
    """Where cars drive over another road inside one of these junctions. By the roads they come from and go to and the road under them: how many m2 of it
    a car covers, and whether cars wait there while they pass: those that let them go first, or that have a light."""
    inside = {lane.get("id"): lane.get("shape", "") for edge in root.findall("edge") if edge.get("function") == "internal"
              and edge.get("id", "")[1:].rsplit("_", 1)[0] in nodes for lane in edge.findall("lane")}
    links = root.findall("connection")
    onward = {f"{link.get('from')}_{link.get('fromLane')}": link.get("via") for link in links if link.get("from", "").startswith(":")}
    strips: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for link in links:
        start, end, via, line = link.get("from", ""), link.get("to", ""), link.get("via"), []
        if start in roads.edges and roads.end(start) in nodes and not roads.turns_back(start, end):
            while via:
                line += points_of(inside.get(via, ""))
                via = onward.get(via)
            if len(line) > 1:
                strips[start, end].append(shapely.LineString(line).buffer(_CAR_WIDTH_M / 2, cap_style="flat"))
    grounds = {name: ground_of(roads.edges[name]) for node in nodes for name in (*roads.incoming.get(node, ()), *roads.outgoing.get(node, ()))}
    lets_go_first, found = _who_lets_go_first(root, roads), {}
    for (start, end), its in strips.items():
        driven, node = shapely.union_all(its), roads.end(start)
        for name in {*roads.incoming[node], *roads.outgoing[node]} - {start, end}:
            if (m2 := shapely.intersection(driven, grounds[name]).area) > SHARED_M2:
                found[start, end, name] = m2, roads.end(name) == node and (node in roads.lights or (name, start) in lets_go_first)
    return found


def keep_roads_apart(net: Net) -> dict[str, Any]:
    """Give roads that lie on each other places of their own. Lanes, links, lights and the right of way of these roads stay as they are.

    The last metres of a road that ends earlier lie in the junction then, and no two roads share them any more. ``m2_driven_over`` in the report says what
    cars drive over there on their way between two other roads, at the junctions of all roads that were moved, before and after; and ``where_cars_wait`` how
    much of that is ground on which other cars stand and wait for them."""
    plan, before = _Plan(net.root), net.root
    roads = after = plan.roads
    shared = {row.pair: row for row in plan.shared if row.m2 > SHARED_M2}
    report: dict[str, Any] = {"pairs_before": len(shared), "m2_before": round(sum(row.m2 for row in shared.values()), 1)}
    if not shared:
        return {"status": "no_effect", **report}
    left = list(shared.values())
    for _drawing in range(_DRAWINGS):
        plan.find_places()
        if not plan.moved():
            left = list(shared.values())  # not those of a drawing that was given up
            break
        tree = _drawn(net, plan)
        if tree is None:
            return {"status": "blocked", "reason": "netconvert_could_not_draw_the_roads", "error": net.error, **report}
        after = Roads(tree.getroot())
        if after.links != roads.links or after.lit != roads.lit:
            return {"status": "blocked", "reason": "a_link_between_two_roads_changed", **report}
        # Of two roads of one rank netconvert lets the straighter one go first, and the end of a road that was moved points elsewhere. Who goes first
        # was asked before, and it stays.
        if turned := plan.turned_round(_who_lets_go_first(tree.getroot(), after)) - plan.goes_first:
            plan.goes_first |= turned
            continue
        left = _shared(after, {name: plan.drawn[name] if _as_drawn(roads, after, name) else ground_of(edge) for name, edge in after.edges.items()}, SHARED_M2)
        new = {name for row in left if row.pair not in shared or row.m2 > shared[row.pair].m2 + _ROUNDING_M2 for name in row.pair}
        moved = plan.moved()
        # A piece shorter than a car that was not moved lies in a junction: no car stands on it, wherever netconvert draws it there.
        misdrawn = {name: found for name in {name for other in moved for node in plan.nodes(other) for name in plan.at(node)}
                    if (name in moved or roads.length(name) >= CAR_M) and (found := _misdrawn(plan, name, after))}
        # Where a road only goes on in the next one netconvert looks for the ends by itself, whatever the lines say. And the corner between
        # two roads that run side by side it draws as a tip that may reach far over both.
        touched = {node for name in moved for node in plan.nodes(name)}
        alone = {node for found in misdrawn.values() for node in found} & touched
        for junction in after.junctions:
            node = junction.get("id", "")
            if node in touched - plan.outlined - alone and len(plan.at(node)) > 1:
                grounds = [ground_of(after.edges[name]) for name in plan.at(node)]
                covered = _covered_m2(points_of(junction.get("shape", "")), grounds)
                if covered > _PATCH_M2 and _covered_m2(_outline(plan, node), grounds) < covered / 2:
                    alone.add(node)
        if alone - plan.outlined:
            plan.outlined |= alone
            continue
        refused = len(plan.refused)
        for names in plan.groups():
            near = names | {name for other in names & moved for node in plan.nodes(other) for name in plan.at(node)}
            reason = next((f"{name}: {next(iter(misdrawn[name].values()))}" for name in sorted(near & misdrawn.keys())), "")
            if not reason and names & new:
                reason = f"{min(names & new)}: it would lie on another road"
            if reason:
                plan.refuse(names, reason)
        if len(plan.refused) == refused:
            net.take(tree)
            break
    else:
        return {"status": "blocked", "reason": "no_drawing_without_a_spoilt_road", **report}
    moved = plan.moved()
    at = {node for name in moved for node in plan.nodes(name)}
    driven = {"before": _driven_over(before, roads, at), "after": _driven_over(net.root, after, at)} if moved else {}
    return {"status": "measured" if moved else "no_effect", **report, "pairs_after": len(left), "m2_after": round(sum(row.m2 for row in left), 1),
            **{f"m2_driven_over_{when}": round(sum(m2 for m2, _wait in ways.values()), 1) for when, ways in driven.items()},
            **{f"m2_driven_over_where_cars_wait_{when}": round(sum(m2 for m2, wait in ways.values() if wait), 1) for when, ways in driven.items()},
            "driven_over_where_cars_wait": sorted(([round(m2, 1), *way] for way, (m2, wait) in driven.get("after", {}).items() if wait), reverse=True)[:EXAMPLES],
            "roads_moved_aside": sum(not any(plan.road[name].cut) for name in moved), "roads_ended_where_clear": sorted(plan.ended)[:EXAMPLES],
            "metres_given_up": {name: [round(float(sum(plan.road[name].cut)), 1), round(roads.length(name), 1)] for name in sorted(plan.ended)[:EXAMPLES]},
            "largest_group": dict(zip(("points", "roads"), plan.largest)),
            "settled": [[row.m2, *pair] for pair, row in shared.items() if pair not in plan.refused][:EXAMPLES],
            "refused": [[shared[pair].m2, *pair, reason] for pair, reason in plan.refused.items() if pair in shared][:EXAMPLES],
            "junctions_with_an_outline": sorted(plan.outlined & {node for name in moved for node in plan.nodes(name)})[:EXAMPLES],
            "left": [[row.m2, *row.pair] for row in left[:EXAMPLES]]}
