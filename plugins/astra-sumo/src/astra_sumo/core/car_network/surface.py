"""Third rule: two roads on one level never lie on the same ground.

The map draws a road as a line. Where two roads part or meet, where two carriageways run together and where lines are simply
drawn close to each other, the roads are wider than the space between their lines, and their lanes lie on top of each other. Here
both roads are moved aside until their edges touch: each keeps its side, the narrower one moves more, and the move fades out
along the road, ``SLOPE`` metres of road for one metre aside. Where two roads leave one road they then start side by side, exactly
as wide as the lanes that lead into them.

Which road lies on which side is read from where the two lines are apart. Two lines that never are apart are told by the traffic:
opposite directions keep to the driving side, roads in one direction take the order of the lanes that lead into or out of them.

Where that would bend a road (a ramp that joins a bridge), the lesser road ends where the two are clear of each other instead, and the
link of the junction runs on from there. Short roads that are never clear of each other are part of the junction (``places``).
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any, NamedTuple

import numpy as np
import shapely
from shapely.ops import substring

from .model import (
    CAR_M, EXAMPLES, LANE_WIDTH_M, Net, Point, Roads, centre_line, heading_change, line_of, points_of, set_line, width_of,
)
from .roads import level_of

SLOPE = 8.0
ROUNDS = 16
_STEP_M = 2.0
_TOUCH_M = 0.1  # kept free between two roads
_SHARED_M2 = 1.0  # less is the rounding of a corner
_CORNER_M2 = 5.0  # two roads in a row may share this much more at their node than before
_PARALLEL = 0.7  # cosine: roads that cross at a larger angle are a bridge or a junction, not neighbours
_APART_M = 1.0
_ZONE_M = 40.0
_END_M = 3.0
_MOST_M = 12.0  # no road is moved further
_BEND_DEG = 20.0  # nor bent more than it was by this much over _STEP_M
_LOST_M, _LOST_SHARE = 5.0, 0.25  # a road that gets shorter by more than both was swallowed by a junction


def _ground(edge: ET.Element, last_m: float | None = None, first_m: float | None = None) -> Any:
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


def never_apart(roads: Roads, limit_m: float) -> set[str]:
    """Roads shorter than ``limit_m`` that share ground with a road beside them from the node they both leave, or both enter, to
    their other end. There is no place where the two are two roads: on the map a junction has been drawn with lines inside it."""
    found = set()
    for together, far in ((roads.outgoing, {"last_m": _END_M}), (roads.incoming, {"first_m": _END_M})):
        for names in together.values():
            for name in names:
                if roads.length(name) >= limit_m:
                    continue
                end = _ground(roads.edges[name], **far)
                if any(level_of(roads.edges[name]) == level_of(roads.edges[other]) and roads.length(other) >= roads.length(name)
                       and shapely.intersection(end, _ground(roads.edges[other])).area > _SHARED_M2
                       for other in names if other != name):
                    found.add(name)
    return found


class Shared(NamedTuple):
    """Ground that two roads share."""

    m2: float
    first: str
    second: str
    ground: Any
    beside: bool  # False: one behind the other, what they share is the corner where they meet

    @property
    def pair(self) -> tuple[str, str]:
        return self.first, self.second


def _in_a_row(roads: Roads, first: str, second: str, along: float) -> bool:
    """Whether two roads lie on opposite sides of the node they share; ``along`` is the cosine between their directions."""
    away = [(1 if node == roads.start(first) else -1) * (1 if node == roads.start(second) else -1) * along
            for node in {roads.start(first), roads.end(first)} & {roads.start(second), roads.end(second)}]
    return bool(away) and max(away) < 0


def shared_ground(roads: Roads, beside_only: bool = True) -> list[Shared]:
    """The ground that two roads on one level share, the largest first; of roads that run beside each other, or of all."""
    names, grounds = [], []
    for name, edge in roads.edges.items():
        ground = _ground(edge)
        if not ground.is_empty:
            names.append(name)
            grounds.append(ground)
    tree = shapely.STRtree(grounds)
    rows = []
    for first, second in tree.query(grounds, predicate="intersects").T:
        if first >= second or level_of(roads.edges[names[first]]) != level_of(roads.edges[names[second]]):
            continue
        both = shapely.intersection(grounds[first], grounds[second])
        if both.area <= _SHARED_M2:
            continue
        here = both.representative_point()
        ways = []
        for name in (names[first], names[second]):
            line = shapely.LineString(line_of(roads, name))
            at = line.project(here)
            a, b = line.interpolate(max(at - _STEP_M, 0.0)), line.interpolate(min(at + _STEP_M, line.length))
            ways.append(np.array([b.x - a.x, b.y - a.y]) / (a.distance(b) or 1.0))
        along = float(ways[0] @ ways[1])
        beside = not _in_a_row(roads, names[first], names[second], along)
        if abs(along) >= _PARALLEL and (beside or not beside_only):
            rows.append(Shared(round(both.area, 1), names[first], names[second], both, beside))
    return sorted(rows, key=lambda row: (-row.m2, row.pair))


class _Band:
    """A road as a line with a width that can be moved aside, point by point."""

    def __init__(self, roads: Roads, name: str) -> None:
        line = shapely.LineString(centre_line(roads, name))
        corners = [line.project(shapely.Point(point)) for point in line.coords[1:-1]]
        self.at = np.unique(np.round([*np.arange(0.0, line.length, _STEP_M), *corners, line.length], 3))
        points = shapely.line_interpolate_point(line, self.at)
        self.line, self.width = line, width_of(roads.edges[name])
        self.points = np.column_stack([shapely.get_x(points), shapely.get_y(points)])
        ahead = np.gradient(self.points, axis=0)
        ahead /= np.maximum(np.hypot(*ahead.T), 1e-9)[:, None]
        self.ahead, self.right = ahead, np.column_stack([ahead[:, 1], -ahead[:, 0]])
        self.aside = np.zeros(len(self.at))  # metres to the right

    def fade(self) -> None:
        step = np.diff(self.at) / SLOPE
        for sign in (1.0, -1.0):
            part = np.maximum(sign * self.aside, 0.0)
            for index in range(1, len(part)):
                part[index] = max(part[index], part[index - 1] - step[index - 1])
            for index in range(len(part) - 2, -1, -1):
                part[index] = max(part[index], part[index + 1] - step[index])
            if sign > 0:
                right = part
            else:
                self.aside = np.where(right >= part, right, -part)

    def drawn(self) -> list[Point]:
        moved = shapely.LineString(self.points + self.aside[:, None] * self.right).simplify(0.05)
        return [(float(x), float(y)) for x, y in moved.coords]


class _Neighbours:
    """Where two roads run beside each other: for the points of ``one`` the place beside it on ``other``."""

    def __init__(self, one: _Band, other: _Band) -> None:
        self.one, self.other, self.need = one, other, (one.width + other.width) / 2 + _TOUCH_M
        points = shapely.points(one.points)
        self.at = shapely.line_locate_point(other.line, points)
        foot = shapely.line_interpolate_point(other.line, self.at)
        away = one.points - np.column_stack([shapely.get_x(foot), shapely.get_y(foot)])
        near = np.clip(np.searchsorted(other.at, self.at), 0, len(other.at) - 1)
        self.along = (one.ahead * other.ahead[near]).sum(1)
        self.aside = (away * other.right[near]).sum(1)  # of ``one``, to the right of ``other``
        self.turn = (one.right * other.right[near]).sum(1)
        beside = np.abs((away * other.ahead[near]).sum(1)) < 1.0  # not past the end of the other road
        self.use = beside & (np.abs(self.along) >= _PARALLEL)
        self.side = np.zeros(len(one.at))  # where ``one`` belongs: 1.0 right of ``other``, -1.0 left, 0.0 nothing to keep

    def zones(self) -> list[np.ndarray]:
        """The stretches of ``one`` on which the two roads share ground, with the metres before and behind."""
        close = np.flatnonzero(self.use & (np.abs(self.aside) < self.need))
        parts = np.split(close, np.flatnonzero(np.diff(self.one.at[close]) > _ZONE_M) + 1) if len(close) else []
        at = self.one.at
        return [self.use & (at > at[part[0]] - _ZONE_M) & (at < at[part[-1]] + _ZONE_M)
                & (np.sign(self.along) == np.sign(self.along[part].sum())) for part in parts]

    def missing(self) -> np.ndarray:
        """Metres between the two roads that are missing now, for every point of ``one``."""
        apart = self.side * (self.aside + self.turn * self.one.aside - np.interp(self.at, self.other.at, self.other.aside))
        return np.where(self.side != 0.0, np.maximum(self.need - apart, 0.0), 0.0)

    def push(self, missing: np.ndarray) -> None:
        """Move ``one`` to its side of ``other`` by its share of what is missing: the narrower road moves more."""
        share = self.other.width / (self.one.width + self.other.width)
        self.one.aside = np.clip(self.one.aside + self.side * self.turn * missing * share, -_MOST_M, _MOST_M)


def _take_sides(roads: Roads, first: str, second: str, there: _Neighbours, back: _Neighbours, left_hand: bool) -> None:
    """Settle for every stretch on which side of ``second`` the road ``first`` belongs, seen in the direction of ``second``."""
    for zone in there.zones():
        aside = there.aside[zone]
        if np.abs(aside).max() >= _APART_M:
            side = float(np.sign(aside.sum()) or 1.0)
        elif there.along[zone].mean() < 0:  # opposite directions on one line
            side = 1.0 if left_hand else -1.0
        else:
            side = _side_by_lanes(roads, first, second)
        there.side[zone] = side
    nearest = np.clip(np.searchsorted(there.one.at, back.at), 0, len(there.one.at) - 1)
    back.side = np.where(back.use, -there.side[nearest] * np.sign(back.along), 0.0)


def _side_by_lanes(roads: Roads, first: str, second: str) -> float:
    """Two roads in one direction on one line: the one that the right lanes lead into, or that leads into the right lanes."""
    lanes = []
    for name in (first, second):
        into = [a for (_start, a, end, _b) in roads.links if end == name]
        out = [b for (start, _a, _end, b) in roads.links if start == name]
        lanes.append((sum(into) / len(into) if into else 0.0, sum(out) / len(out) if out else 0.0))
    end = 0 if roads.start(first) == roads.start(second) else 1
    return 1.0 if lanes[0][end] <= lanes[1][end] else -1.0


def _groups(roads: Roads, pairs: list[tuple[str, str]]) -> list[tuple[list[tuple[str, str]], list[tuple[str, str]]]]:
    """Pairs that have to be moved together, each group with its roads that go on in one another."""
    follow = []
    for name in {name for pair in pairs for name in pair}:
        for one, other in ((name, _only_road_after(roads, name)), (_only_road_before(roads, name), name)):
            if one and other and one != other and (one, other) not in follow:
                follow.append((one, other))
    of: dict[str, set[str]] = {}
    for one, other in (*pairs, *follow):
        together = of.get(one, {one}) | of.get(other, {other})
        for name in together:
            of[name] = together
    groups = []
    for together in {id(names): names for names in of.values()}.values():
        groups.append(([pair for pair in pairs if pair[0] in together], [pair for pair in sorted(follow) if pair[0] in together]))
    return groups


def _side_by_side(roads: Roads, pairs: list[tuple[str, str]], follow: list[tuple[str, str]], left_hand: bool) -> dict[str, list[Point]] | None:
    """New lines for a group of roads that lie on each other, or None when they cannot be moved apart without bending them."""
    bands = {name: _Band(roads, name) for pair in (*pairs, *follow) for name in pair}
    beside = []
    for first, second in pairs:
        there, back = _Neighbours(bands[first], bands[second]), _Neighbours(bands[second], bands[first])
        _take_sides(roads, first, second, there, back, left_hand)
        beside += [there, back]
    for _turn in range(80):
        gaps = [pair.missing() for pair in beside]  # of all pairs first, so that both roads of a pair take their share
        for pair, gap in zip(beside, gaps):
            pair.push(gap)
        missing = max((float(gap.max(initial=0.0)) for gap in gaps), default=0.0)
        for one, other in follow:  # what one does at their node the other does too
            end, begin = bands[one].aside[-1], bands[other].aside[0]
            bands[one].aside[-1] = bands[other].aside[0] = end if abs(end) >= abs(begin) else begin
        for band in bands.values():
            band.fade()
        if missing < 0.02:
            break
    lines = {}
    most = sum(bands[name].width for name in {name for pair in pairs for name in pair}) / 2 + 1.0
    for name, band in bands.items():
        if np.abs(band.aside).max() > 0.05:
            lines[name] = band.drawn()
            if missing > 0.5 or np.abs(band.aside).max() > min(most, _MOST_M) or _bend(lines[name]) > _bend(list(band.line.coords)) + _BEND_DEG:
                return None
    return lines


def _bend(line: list[Point]) -> float:
    """The sharpest turn of a line over ``_STEP_M`` metres, in degrees."""
    smooth = shapely.LineString(line)
    points = [smooth.interpolate(at).coords[0] for at in np.arange(0.0, smooth.length, _STEP_M)]
    return max((heading_change(points[index - 1:index + 1], points[index:index + 2]) for index in range(1, len(points) - 1)), default=0.0)


def _end_where_apart(roads: Roads, pairs: list[tuple[str, str]]) -> dict[str, list[Point]]:
    """New lines for the lesser road of each pair: it ends, or begins, where it is clear of the other.

    Between there and the node only the link of the junction runs on. This is how SUMO wants a ramp to join a road: a junction has
    links, no surface. It is no way for two roads that wait at a light beside each other, which would lose their room to queue.
    """
    lines: dict[str, list[Point]] = {}
    for first, second in pairs:
        shared = {roads.start(first), roads.end(first)} & {roads.start(second), roads.end(second)}
        lesser, other = sorted((first, second), key=lambda name: (
            int(roads.edges[name].get("priority") or 0), width_of(roads.edges[name]), roads.length(name)))
        if len(shared) != 1 or lesser in lines:
            continue
        one = _Band(roads, lesser)
        pair = _Neighbours(one, _Band(roads, other))
        on_it = np.flatnonzero(pair.use & (np.abs(pair.aside) < pair.need))
        if not len(on_it):
            continue
        length = float(one.at[-1])
        begin, end = (min(one.at[on_it[-1]] + _STEP_M, length), length) if shared == {roads.start(lesser)} \
            else (0.0, max(one.at[on_it[0]] - _STEP_M, 0.0))
        if end - begin >= CAR_M:
            lines[lesser] = list(substring(one.line, begin, end).coords)
    return lines


def _only_road_after(roads: Roads, name: str) -> str | None:
    onward = [other for other in roads.outgoing.get(roads.end(name), ()) if roads.end(other) != roads.start(name)]
    return onward[0] if len(onward) == 1 and roads.feeders[onward[0]] == {name} else None


def _only_road_before(roads: Roads, name: str) -> str | None:
    before = roads.feeders[name]
    one = next(iter(before)) if len(before) == 1 else None
    return one if one and _only_road_after(roads, one) == name else None


def _harmed(before: Roads, after: Roads, moved: set[str], ended: set[str]) -> set[str]:
    """Roads that a drawing spoils: one that was not touched and lost much of its length to a junction, one that is no road any
    more, one that lost the room in front of its light, and two in a row that now lie on each other. That a moved road begins
    later, where it is clear, is no harm."""
    corner = {row.pair: row.m2 for row in shared_ground(before, beside_only=False)}
    spoilt = {name for row in shared_ground(after, beside_only=False) for name in row.pair
              if not row.beside and row.m2 - corner.get(row.pair, 0.0) > _CORNER_M2}
    for name in before.edges.keys() - ended:
        was, now = before.length(name), after.length(name)
        if was - now <= max(_LOST_M, _LOST_SHARE * was):
            continue
        ends = [points_of(roads.edges[name].find("lane").get("shape", ""))[-1] for roads in (before, after)]
        at_light = before.end(name) in before.lights and shapely.Point(ends[0]).distance(shapely.Point(ends[1])) > _LOST_M
        if name not in moved or now < CAR_M or at_light:
            spoilt.add(name)
    return spoilt


def keep_roads_apart(net: Net) -> dict[str, Any]:
    """Draw roads that lie on each other beside each other. Lanes, links and lights stay as they are.

    Each pair is tried in two ways: moved aside together with the roads around it, then with the lesser road ended where it is clear.
    When a drawing spoils a road, the pair next to it goes on to its next way; after both it stays as the map has it.
    """
    left_hand = net.root.get("lefthand") == "true"
    roads = Roads(net.root)
    shared = shared_ground(roads)
    report: dict[str, Any] = {"pairs_before": len(shared), "m2_before": round(sum(row.m2 for row in shared), 1)}
    way: dict[tuple[str, str], int] = {}  # of a pair: 0 aside, 1 the lesser road ends, 2 left as it is
    where: dict[tuple[str, str], Any] = {}  # of a pair: the ground it shared
    done: dict[str, set[str]] = {"aside": set(), "ended": set()}
    taken_back: list[list[Any]] = []
    for _round in range(ROUNDS):
        for row in shared:
            short = min(map(roads.length, row.pair)) < CAR_M  # a piece of a junction, no road to move
            way.setdefault(row.pair, 2 if short else 0)
            where.setdefault(row.pair, row.ground)
        open_pairs = {row.pair for row in shared if way[row.pair] < 2}
        if not open_pairs:
            break
        aside: dict[str, list[Point]] = {}
        tried: set[tuple[str, str]] = set()
        for pairs, follow in _groups(roads, sorted(pair for pair, number in way.items() if number == 0)):
            if not {name for pair in pairs for name in pair} & {name for pair in open_pairs for name in pair}:
                continue
            lines = _side_by_side(roads, pairs, follow, left_hand)
            if lines is None:
                way.update(dict.fromkeys(pairs, 1))
            else:
                aside.update(lines)
                tried.update(pairs)
        last_way = sorted(pair for pair in open_pairs if way[pair] == 1 and not set(pair) & aside.keys())
        ended = _end_where_apart(roads, last_way)
        for pair in last_way:
            if set(pair) & ended.keys():
                tried.add(pair)
            else:
                way[pair] = 2
        if not aside and not ended:
            continue
        trial = net.copy()
        for edge in trial.root.findall("edge"):
            line = aside.get(edge.get("id", "")) or ended.get(edge.get("id", ""))
            if line:
                set_line(edge, line)
                edge.set("spreadType", "center")
        tree = trial.convert()
        if tree is None:
            return {"status": "blocked", "reason": "netconvert_could_not_draw_the_roads", "error": trial.error, **report}
        after = Roads(tree.getroot())
        if after.links != roads.links:
            return {"status": "blocked", "reason": "a_link_between_two_roads_changed", **report}
        guilty = set()
        for name in sorted(_harmed(roads, after, set(aside), set(ended))):
            road = shapely.LineString(line_of(roads, name))
            near = min(tried, key=lambda pair: (name not in pair, road.distance(where[pair]), pair), default=None)
            if near:
                guilty.add(near)
                taken_back.append([name, round(roads.length(name), 1), round(after.length(name), 1), *near])
        if guilty:
            way.update({pair: way[pair] + 1 for pair in guilty})
            continue
        net.take(tree)
        done["aside"] |= aside.keys()
        done["ended"] |= ended.keys()
        roads, shared = after, shared_ground(after)
        if not shared:
            break
    return {"status": "measured" if done["aside"] or done["ended"] else "no_effect", **report, "pairs_after": len(shared),
            "m2_after": round(sum(row.m2 for row in shared), 1), "roads_moved_aside": len(done["aside"]),
            "roads_ended_where_apart": len(done["ended"]), "taken_back_for": taken_back[:EXAMPLES],
            "left": [[row.m2, *row.pair] for row in shared[:EXAMPLES]]}
