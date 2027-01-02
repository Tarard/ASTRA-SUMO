"""Fourth rule: a road is drawn where its cars drive. It lies on its line, and it begins where the lanes that lead into it end.

The map draws a road as one line without a width, and where a road parts the lines part in one point. netconvert lays the lanes on
both sides of these lines. Four things come out wrong in a network for cars alone, and here only the drawing is mended: no lane,
no link and no light changes.

- **A one-way road lies on its line** (``on_their_line``).
- **An exit begins where its lane ends, an entry ends where its lane begins** (``draw_anew``). The line of an exit begins in the middle
  of the road it leaves. The exit then begins on top of the main road, often on its far side, the way of the outer lane crosses the
  way of the lane beside it, and because both come from one road nobody yields: cars drive into each other. The branch is moved aside
  to its lane and goes back to its line over ``SLOPE`` metres of road for one metre aside. In Hamburg, Zurich and Ingolstadt (January
  2027) 24 forks were so, 13 of them exits and entries of one motorway.
- **A place where a road only runs on takes no ground** (``draw_anew``). netconvert takes 8 m from both directions of a road where the
  lanes of one direction change, and the width of a side street where it only leaves. The road that runs on is drawn on to ``GROUND_M``.
- **A way through a junction does not swing over the way beside it** (``draw_the_ways``). netconvert draws a turn over the point where
  the two roads would meet, and that may lie far out. Where the lanes lie in the order of the roads they lead to, the ways can, too.

Every place is accepted by itself: the same links, no more ground that two roads share, no road shorter, no corner sharper than before.
A place that fails keeps its drawing and is listed with the reason.
"""
from __future__ import annotations

import itertools
import math
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from typing import Any, NamedTuple

import numpy as np
import shapely
from shapely.ops import substring

from .model import (
    EXAMPLES, Link, Net, Point, Roads, attributes_of_links, ends_at, heading_change, line_of, other_direction, points_of, set_line, side_of,
    tell_ends, width_of,
)
from .surface import shared_ground

GROUND_M = 2.0  # between a road and the one it runs on in
SLOPE = 8.0  # metres of road for one metre aside, as in ``surface``
_BESIDE_DEG = 50.0  # a branch that turns off more than this is a turn; where it begins is the map's to say
_ASIDE_M = 0.3  # a branch nearer to its lane than this stays
_CLEAR_M = 0.1  # kept free between two roads
_LOOK_M = 5.0  # over which the direction of a road at its end is taken
_STEP_M = 2.0
_SHARED_M2 = 1.0  # less is the rounding of a corner
_LOST_M = 0.5
_CORNER_DEG = 5.0
_AT_MOST_DEG = 15.0  # a road that goes back over ``SLOPE`` bends by 7 degrees, a short one more; its way in and out bends less for it
_IN_LINE_M = 1.0  # lanes further beside each other than this do not run on one by one
_LEAST_M = 1.0  # less is not worth a new drawing
_BESIDE_ITS_LANE_M = 1.0  # as connection_mode_audit: a way that begins or ends further from its lane has a gap
_BEND_DEG = 30.0  # a road that bends more at a place needs the ground to do so


def on_their_line(root: ET.Element) -> int:
    """Lay the lanes of every one-way road in the middle of its line, where the map has them. Returns how many lay beside it.

    A road in two directions has its lanes on the right of the line (``spreadType``). So had a one-way road on which cycles ride against
    the cars, or with a pavement on its left. Without cycles and walkers it is a road in one direction, and its lanes would stay half
    their width beside the line: 1.6 m for one lane, 3.2 m for two. In Hamburg, Zurich and Ingolstadt (January 2027) this was so at all
    566 one-way roads with cycles against the traffic.
    """
    roads = Roads(root)
    beside = [name for name in roads.edges if roads.edges[name].get("spreadType", "right") != "center" and other_direction(roads, name) is None]
    for name in beside:
        roads.edges[name].set("spreadType", "center")
    return len(beside)


def _parts_inside(root: ET.Element) -> dict[Link, list[list[Point]]]:
    """The way of every link through its junction, as it is drawn: in two parts where cars wait inside the junction."""
    inside = {lane.get("id"): points_of(lane.get("shape", "")) for edge in root.findall("edge") if edge.get("function") == "internal"
              for lane in edge.findall("lane")}
    links = root.findall("connection")
    onward = {f"{link.get('from')}_{link.get('fromLane')}": link.get("via") for link in links if link.get("from", "").startswith(":")}
    ways: dict[Link, list[list[Point]]] = {}
    for link in links:
        via, parts = link.get("via"), []
        if link.get("from", "").startswith(":"):
            continue
        while via:
            parts.append(inside.get(via, []))
            via = onward.get(via)
        if parts := [part for part in parts if part]:
            ways[link.get("from", ""), int(link.get("fromLane", "0")), link.get("to", ""), int(link.get("toLane", "0"))] = parts
    return ways


def _ways_inside(root: ET.Element) -> dict[Link, list[Point]]:
    """The same ways, each as one line. Where two roads meet end to end it has no length."""
    ways = {}
    for link, parts in _parts_inside(root).items():
        points: list[Point] = []
        for point in itertools.chain.from_iterable(parts):
            if not points or math.dist(points[-1], point) > 0.01:
                points.append(point)
        ways[link] = points if len(points) > 1 else points * 2
    return ways


def _turn(roads: Roads, trunk: str, last: bool, branch: str) -> float:
    return heading_change(line_of(roads, trunk), line_of(roads, branch)) if last else heading_change(line_of(roads, branch), line_of(roads, trunk))


def _crossed(roads: Roads, ways: dict[Link, list[Point]]) -> dict[tuple[str, bool], Counter[frozenset[str]]]:
    """Forks with two branches whose ways cross: by trunk, and whether its branches leave at its end, how many ways of each two branches
    cross. Two ways out of one lane, or into one, do not cross but part or meet."""
    found: dict[tuple[str, bool], Counter[frozenset[str]]] = defaultdict(Counter)
    for last in (True, False):
        at: dict[str, list[Link]] = defaultdict(list)
        for link, classes in roads.links.items():
            if "passenger" in classes and link in ways:
                at[link[0] if last else link[2]].append(link)
        for trunk, links in at.items():
            for index, one in enumerate(links):
                for other in links[index + 1:]:
                    (a, b), (i, j) = ((one[2], other[2]), (one[1], other[1])) if last else ((one[0], other[0]), (one[3], other[3]))
                    if a != b and i != j and shapely.LineString(ways[one]).crosses(shapely.LineString(ways[other])):
                        found[trunk, last][frozenset((a, b))] += 1
    return found


def _ends_of_lanes(roads: Roads, name: str, last: bool) -> list[Point]:
    return [points_of(lane.get("shape", ""))[-1 if last else 0] for lane in roads.edges[name].findall("lane")]


def _middle(roads: Roads, name: str) -> list[Point]:
    """The middle of the lanes of a road, as they are drawn. Right and left of it are the same on both sides of the world."""
    lanes = [shapely.LineString(points_of(lane.get("shape", ""))) for lane in roads.edges[name].findall("lane")]
    first, last = lanes[0], lanes[-1]
    at = sorted({0.0, 1.0, *(round(first.project(shapely.Point(point), normalized=True), 6) for point in first.coords)})
    pairs = [(first.interpolate(part, normalized=True), last.interpolate(part, normalized=True)) for part in at]
    return [((a.x + b.x) / 2, (a.y + b.y) / 2) for a, b in pairs]


def _heading(line: list[Point], last: bool) -> Point:
    """The direction cars drive in at the end of a line, or at its beginning."""
    whole = shapely.LineString(line)
    begin, end = (max(whole.length - _LOOK_M, 0.0), whole.length) if last else (0.0, min(_LOOK_M, whole.length))
    (x, y), (u, v) = whole.interpolate(begin).coords[0], whole.interpolate(end).coords[0]
    return (u - x) / (math.dist((x, y), (u, v)) or 1.0), (v - y) / (math.dist((x, y), (u, v)) or 1.0)


def _drawn_aside(line: list[Point], last: bool, aside: float, slope: float, beside: tuple[list[Point], float] | None) -> list[Point]:
    """A line whose beginning, or end, is moved ``aside`` metres to the right of the way cars drive, and goes back to its old way.

    ``slope``: the metres of road for one metre back. ``beside``: the line of the road it parts from and how far the two have to be apart.
    The line stays clear of it until its old way is clear.
    """
    whole = shapely.LineString(line[::-1] if last else line)  # from the moved end on
    corners = np.cumsum([0.0, *(math.dist(a, b) for a, b in zip(whole.coords, whole.coords[1:]))])
    at = np.unique(np.round([*np.arange(0.0, whole.length, _STEP_M), *corners[:-1], whole.length], 3))
    points = np.column_stack([shapely.get_x(found := shapely.line_interpolate_point(whole, at)), shapely.get_y(found)])
    ahead = np.gradient(points, axis=0) * (-1.0 if last else 1.0)
    ahead /= np.maximum(np.hypot(*ahead.T), 1e-9)[:, None]
    side = math.copysign(1.0, aside)
    need = np.zeros(len(at))
    need[0] = abs(aside)
    if beside:
        lacks = np.array([beside[1] - side * side_of(beside[0], (x, y)) for x, y in points])
        clear = np.flatnonzero(lacks <= 0.0)
        if len(clear):  # else it runs beside the other road to its end
            need[:clear[0]] = np.maximum(need[:clear[0]], lacks[:clear[0]])
    fade = np.diff(at) / slope
    for index in range(1, len(at)):
        need[index] = max(need[index], need[index - 1] - fade[index - 1])
    for index in range(len(at) - 2, -1, -1):
        need[index] = max(need[index], need[index + 1] - fade[index])
    moved = points + (side * need)[:, None] * np.column_stack([ahead[:, 1], -ahead[:, 0]])
    back = min(int(np.flatnonzero(need > 0.01)[-1]) + 1, len(at) - 1)  # from here on it is the old line, point by point
    drawn = [*shapely.LineString(moved[:back + 1]).simplify(0.03).coords, *list(substring(whole, at[back], whole.length).coords)[1:]]
    return drawn[::-1] if last else drawn


class _Branch(NamedTuple):
    """A road of a fork. ``outer`` and ``inner``: how far its outer and its inner lane lie from the lanes of the trunk that lead there, in
    metres to the right."""

    name: str
    lanes: frozenset[int]  # of the trunk
    outer: float
    inner: float
    turn: float


def _links(roads: Roads, name: str, following: str) -> set[tuple[int, int]]:
    """The lanes of a road and those they lead into in another, when cars turn round for it, too."""
    return roads.ways.get(name, {}).get(following) or roads.turn_arounds[name][following]


def _branch(roads: Roads, trunk: str, last: bool, name: str) -> _Branch:
    links = sorted(_links(roads, trunk, name) if last else {(j, i) for i, j in _links(roads, name, trunk)})
    lanes, own = _ends_of_lanes(roads, trunk, last), _ends_of_lanes(roads, name, not last)
    x, y = _heading(_middle(roads, trunk), last)
    far = [(lanes[a][0] - own[b][0]) * y - (lanes[a][1] - own[b][1]) * x for a, b in (links[0], links[-1])]
    return _Branch(name, frozenset(a for a, _ in links), *far, _turn(roads, trunk, last, name))


class _Move(NamedTuple):
    """How a branch is moved: metres to the right, metres of road for one metre back, and the road it has to stay clear of."""

    aside: float
    slope: float
    clear_of: str
    later: float = 0.0  # metres of it that are left out where lanes begin: cars need them to go over
    runs_on: bool = False  # the road itself, not the one that leaves it


Forks = dict[tuple[str, bool], dict[str, _Move]]  # by the trunk, and whether its branches leave at its end: how each branch moves


def _exits_and_entries(roads: Roads, ways: dict[Link, list[Point]], left_hand: bool) -> Forks:
    """The forks where a branch begins on the wrong side of the other.

    Of two branches the one whose lanes of the trunk lie further out has to lie further out. Only a branch that runs on beside the trunk
    is moved, one that no other road feeds and that has the trunk's outermost (innermost) lane, and only outwards. An exit with more
    lanes than lead into it begins with the lane next to the other branch at its lane: the others begin beside it. Roads that enter at a
    light keep their stop lines.
    """
    outwards = -1.0 if left_hand else 1.0  # lane 0 is the outer lane
    found: Forks = {}
    for (trunk, last), pairs in _crossed(roads, ways).items():
        if not last and roads.start(trunk) in roads.lights:
            continue
        moves: dict[str, _Move] = {}
        for pair in sorted(map(sorted, pairs)):
            middle = {branch: sum(branch.lanes) / len(branch.lanes) for branch in (_branch(roads, trunk, last, name) for name in pair)}
            outer, inner = sorted(middle, key=lambda branch: (middle[branch], branch.name))
            if middle[outer] == middle[inner]:
                continue
            runs_on = min(outer, inner, key=lambda branch: (branch.turn, -width_of(roads.edges[branch.name]), branch.name))
            for branch, other, side in ((outer, inner, outwards), (inner, outer, -outwards)):
                alone = roads.feeders[branch.name] == {trunk} if last else set(roads.ways.get(branch.name, ())) == {trunk}
                at_the_edge = (0 if branch is outer else len(roads.lanes[trunk]) - 1) in branch.lanes
                aside = (min if branch is runs_on else max)(side * branch.outer, side * branch.inner)
                if not alone or not at_the_edge or branch.turn > _BESIDE_DEG or aside < _ASIDE_M:
                    continue
                apart = branch is not runs_on and not outer.lanes & inner.lanes and other.turn <= _BESIDE_DEG
                if branch.name not in moves or aside > abs(moves[branch.name].aside):
                    # Back over half the angle at which the branch turns off: it bends no more than it did.
                    slope = min(SLOPE, 1.0 / math.tan(math.radians(max(branch.turn, 1.0) / 2)))
                    widens = last and branch.outer != branch.inner and len(roads.lanes[branch.name]) > len(branch.lanes)
                    moves[branch.name] = _Move(side * aside, slope, other.name if apart else "", GROUND_M if widens else 0.0, branch is runs_on)
        if moves:
            found[trunk, last] = moves
    return found


def _new_lines(roads: Roads, forks: Forks) -> dict[str, list[Point]]:
    """The lines of the branches that move. ``roads`` has its ends told already: a line ends where the lanes end."""
    often = Counter(name for moves in forks.values() for name in moves)
    lines: dict[str, list[Point]] = {}
    for (_trunk, last), moves in sorted(forks.items()):
        for name, move in sorted(moves.items(), key=lambda known: (known[1].clear_of != "", known)):  # the road that runs on first
            line = lines.get(name) or _middle(roads, name)
            beside = None
            if move.clear_of:
                apart = (width_of(roads.edges[name]) + width_of(roads.edges[move.clear_of])) / 2 + _CLEAR_M
                beside = lines.get(move.clear_of) or _middle(roads, move.clear_of), apart
            room = max(shapely.LineString(line).length / often[name] - _LOOK_M, _STEP_M)  # the other end stays as it is
            slope = min(move.slope, room / abs(move.aside))
            new = shapely.LineString(_drawn_aside(line, not last, move.aside, slope, beside))
            lines[name] = list((substring(new, move.later, new.length) if last else substring(new, 0.0, new.length - move.later)).coords)
    return lines


def _sharpest_corner(way: list[Point]) -> float:
    """The sharpest turn on a way over twice ``_STEP_M``, in degrees: what a car has to steer, not what one point of the line does."""
    whole = shapely.LineString(way)
    if whole.length < 2 * _STEP_M:
        return 0.0
    at = np.arange(_STEP_M, whole.length - _STEP_M + 0.5, 0.5)
    (ax, ay), (bx, by), (cx, cy) = ((shapely.get_x(p), shapely.get_y(p)) for p in (
        shapely.line_interpolate_point(whole, np.clip(at + by_m, 0.0, whole.length)) for by_m in (-_STEP_M, 0.0, _STEP_M)))
    turns = np.degrees(np.arctan2(cy - by, cx - bx) - np.arctan2(by - ay, bx - ax))
    return float(np.abs((turns + 180.0) % 360.0 - 180.0).max())


class _Drawn:
    """What is looked at when a drawing is accepted: shared ground, lengths, and the corners on the ways through junctions."""

    def __init__(self, root: ET.Element) -> None:
        self.roads = Roads(root)
        self.ways = _ways_inside(root)
        self.shared = {frozenset(row.pair): row.m2 for row in shared_ground(self.roads, beside_only=False)}
        self.crossed = _crossed(self.roads, self.ways)
        self.at: dict[str, list[Link]] = defaultdict(list)
        for link in self.ways:
            if link[0] in self.roads.edges:
                self.at[self.roads.end(link[0])].append(link)

    def corner(self, link: Link, inside: list[Point] | None = None) -> float:
        """The sharpest corner on the way of a link, with the metres before and after it; with another way ``inside`` when one is given."""
        lanes = [points_of(self.roads.edges[name].findall("lane")[lane].get("shape", "")) for name, lane in (link[:2], link[2:])]
        before, after = (shapely.LineString(lane) for lane in lanes)
        way = [*substring(before, max(before.length - 2 * _LOOK_M, 0.0), before.length).coords, *(inside or self.ways.get(link, [])),
               *substring(after, 0.0, min(2 * _LOOK_M, after.length)).coords]
        return _sharpest_corner([point for index, point in enumerate(way) if not index or math.dist(point, way[index - 1]) > 0.01])

    def bend(self, name: str) -> float:
        return _sharpest_corner(points_of(self.roads.edges[name].findall("lane")[0].get("shape", "")))


def _refused(before: _Drawn, after: _Drawn, node: str, moved: dict[str, float], roads: set[str] | None = None) -> str:
    """Why a place cannot keep its new drawing, or nothing. ``moved``: the roads that were drawn anew there, and how far aside. ``roads``:
    those that are looked at, all of the place when not given."""
    roads = roads or {*before.roads.incoming.get(node, ()), *before.roads.outgoing.get(node, ()), *moved}
    changed = {link for link in before.roads.links.keys() | after.roads.links.keys()
               if before.roads.links.get(link) != after.roads.links.get(link) or (link in before.roads.lit) != (link in after.roads.lit)}
    if any(name in roads for link in changed for name in (link[0], link[2])):
        return "a link changed"
    for pair, m2 in after.shared.items():
        if pair & moved.keys() and m2 - before.shared.get(pair, 0.0) > _SHARED_M2:
            return " and ".join(sorted(pair)) + " would share ground"
    for name in sorted(roads):  # a road that is moved aside is as much longer or shorter by its bend
        if after.roads.length(name) < before.roads.length(name) - max(_LOST_M, abs(moved.get(name, 0.0))):
            return f"{name} would be shorter"
    ways: dict[tuple[str, str], list[Link]] = defaultdict(list)
    for link in before.at[node]:
        if {link[0], link[2]} & roads:
            ways[link[0], link[2]].append(link)
    for (name, following), links in sorted(ways.items()):
        if max(map(after.corner, links)) > max(map(before.corner, links)) + _CORNER_DEG:
            return f"the way from {name} to {following} would have a sharper corner"
    for name in sorted(moved):
        if after.bend(name) > max(before.bend(name) + _CORNER_DEG, _AT_MOST_DEG):
            return f"{name} would bend more"
    return ""


def _softer(moves: dict[str, _Move]) -> dict[str, _Move]:
    """What is tried next when a fork is refused: first the road that runs on stays, then a branch only begins at its lanes and no longer
    keeps clear of the other, because a third road lies there. Nothing when that was tried."""
    branches = {name: move for name, move in moves.items() if not move.runs_on}
    if branches and len(branches) < len(moves):
        return branches
    return {name: move._replace(clear_of="") for name, move in moves.items()} if any(move.clear_of for move in moves.values()) else {}


def _exits_begin_at_their_lanes(net: Net, before: _Drawn) -> tuple[_Drawn, dict[str, Any]]:
    """Move the branches of every fork that begin on the wrong side; the network is changed by those that are accepted."""
    forks = _exits_and_entries(before.roads, before.ways, net.root.get("lefthand") == "true")
    done: list[list[Any]] = []
    refused: list[list[Any]] = []
    while forks:
        trial = net.copy()
        roads = Roads(trial.root)
        tell_ends(roads, sorted({node for moves in forks.values() for name in moves for node in (roads.start(name), roads.end(name))}))
        for name, line in _new_lines(roads, forks).items():
            set_line(roads.edges[name], line)
            roads.edges[name].set("spreadType", "center")
        trial.keep_ends()
        tree = trial.convert()
        if tree is None:
            return before, {"status": "blocked", "reason": "netconvert_could_not_draw_the_exits", "error": trial.error}
        after = _Drawn(tree.getroot())
        good: Forks = {}
        for (trunk, last), moves in sorted(forks.items()):
            node = before.roads.end(trunk) if last else before.roads.start(trunk)
            reason = _refused(before, after, node, {name: move.aside for name, move in moves.items()})
            crosses = [drawn.crossed[trunk, last].total() for drawn in (before, after)]
            shares = [sum(m2 for pair, m2 in drawn.shared.items() if pair & moves.keys()) for drawn in (before, after)]
            if not reason and (crosses[1] > crosses[0] or (crosses[1] == crosses[0] and shares[1] > shares[0] - _SHARED_M2)):
                reason = "the ways would cross all the same"
            if not reason and any(after.crossed[name, end].total() > before.crossed[name, end].total() for name in moves for end in (True, False)):
                reason = "ways at the other end would cross"
            if reason and (softer := _softer(moves)):
                good[trunk, last] = softer
            elif reason:
                refused.append(["exits of" if last else "entries to", trunk, *sorted(moves), reason])
            else:
                good[trunk, last] = moves
        if good == forks:
            net.take(tree)
            before = after
            done = [["exits of" if last else "entries to", trunk, *([name, round(move.aside, 1)] for name, move in sorted(moves.items()))]
                    for (trunk, last), moves in sorted(forks.items())]
            break
        forks = good
    return before, {"status": "measured" if done else "no_effect", "forks": len(done), "refused": len(refused),
                    "examples": done[:EXAMPLES], "left": refused[:EXAMPLES]}


def _gap(drawn: _Drawn, name: str, following: str) -> tuple[float, float, float]:
    """Metres from the end of a road to the beginning of the one it runs on in, those of them before the node, and the metres the place
    needs: ``GROUND_M``, more where a lane jumps to the side, so that the way to it has no sharper corner than now. Infinite where a lane
    begins or ends: there cars go over to the lane beside, and netconvert's 8 m are what that takes."""
    roads = drawn.roads
    ends, begins = _ends_of_lanes(roads, name, True), _ends_of_lanes(roads, following, False)
    x, y = _heading(_middle(roads, name), True)
    gaps, needs = [], [GROUND_M]
    for a, b in roads.ways[name][following]:
        u, v = begins[b][0] - ends[a][0], begins[b][1] - ends[a][1]
        gaps.append(u * x + v * y)
        jump = abs(u * y - v * x)
        corner = min(drawn.corner((name, a, following, b)) + _CORNER_DEG, 60.0)
        # The way is an S, at its middle half as steep again as the straight line.
        needs.append(1.5 * jump / math.tan(math.radians(corner)) if jump <= _IN_LINE_M else math.inf)
    (px, py), place = ends[0], roads.place[roads.end(name)]
    return min(gaps), (place[0] - px) * x + (place[1] - py) * y, max(needs)


Ends = dict[tuple[str, bool], float]  # of a road, its end or its beginning: how far it is to lie from the end of its line


def _roads_that_only_run_on(drawn: _Drawn) -> dict[tuple[str, str], Ends]:
    """The pairs of roads that run on in one another at a place where no ways cross and no light stands, with the ends that close the gap."""
    roads = drawn.roads
    found: dict[tuple[str, str], Ends] = {}
    for node in sorted(roads.incoming.keys() & roads.outgoing.keys() - roads.lights - roads.tracks):
        lines = {link: shapely.LineString(drawn.ways[link]) for link in drawn.at[node] if not roads.turns_back(link[0], link[2])}
        if any(one[0] != other[0] and one[2] != other[2] and lines[one].crosses(lines[other]) for one, other in itertools.combinations(lines, 2)):
            continue
        cuts = {(end.road, end.last): end.cut_m for end in ends_at(roads, node)}
        for name in roads.incoming[node]:
            following = min(roads.ways.get(name, ()), key=lambda other: _turn(roads, name, True, other), default="")
            if not following or _turn(roads, name, True, following) > _BEND_DEG:
                continue
            parts, meets = len(roads.ways[name]) > 1, len(roads.feeders[following]) > 1
            # Cars of a side street turn in over the ground before it: a road that stood there would be in their way.
            if (parts and meets) or any(_turn(roads, other, True, following) > _BESIDE_DEG for other in roads.feeders[following]):
                continue
            gap, before, need = _gap(drawn, name, following)
            more = gap - need
            if more < _LEAST_M:
                continue
            # Where another road leaves the end stays, where one joins the beginning; else the two meet at the node.
            on = 0.0 if parts else more if meets else min(max(before - need / 2, 0.0), more)
            new = {(name, True): cuts[name, True] - on, (following, False): cuts[following, False] - (more - on)}
            found[name, following] = {end: cut for end, cut in new.items() if cut < cuts[end]}
    return found


def _roads_run_on(net: Net, before: _Drawn) -> tuple[_Drawn, dict[str, Any]]:
    """Draw the roads that run on through a place on to each other; the network is changed by those that are accepted."""
    pairs = _roads_that_only_run_on(before)
    refused: list[list[Any]] = []
    metres = 0.0
    while pairs:
        trial = net.copy()
        nodes = {before.roads.end(name) for name, _following in pairs}
        tell_ends(Roads(trial.root), sorted(nodes), {end: cut for ends in pairs.values() for end, cut in ends.items()})
        trial.keep_ends()
        tree = trial.convert()
        if tree is None:
            return before, {"status": "blocked", "reason": "netconvert_could_not_draw_the_roads_on", "error": trial.error}
        after = _Drawn(tree.getroot())
        bad = {pair: reason for pair in pairs if (reason := _refused(before, after, before.roads.end(pair[0]), dict.fromkeys(pair, 0.0), set(pair)))}
        if not bad:
            net.take(tree)
            metres = sum(_gap(before, *pair)[0] - _gap(after, *pair)[0] for pair in pairs)
            before = after
            break
        refused += [[*pair, reason] for pair, reason in sorted(bad.items())]
        pairs = {pair: ends for pair, ends in pairs.items() if pair not in bad}
    return before, {"status": "measured" if pairs else "no_effect", "roads": len(pairs), "metres": round(metres),
                    "refused": len(refused), "left": refused[:EXAMPLES]}


def draw_anew(net: Net) -> dict[str, Any]:
    """Let exits begin and entries end at their lanes, and roads run on where nothing crosses. Lanes, links and lights stay as they are."""
    drawn, exits = _exits_begin_at_their_lanes(net, _Drawn(net.root))
    report: dict[str, Any] = {"exits_and_entries": exits}
    if exits["status"] != "blocked":
        _drawn, report["roads_that_run_on"] = _roads_run_on(net, drawn)
    for step in report.values():
        if step["status"] == "blocked":
            return {"status": "blocked", "reason": step["reason"], **report}
    return {"status": "measured" if any(step["status"] == "measured" for step in report.values()) else "no_effect", **report}


def _curve(begin: Point, along: Point, end: Point, onward: Point, arm: float) -> list[Point]:
    """A curve from one lane to the next that leaves and enters in their directions; ``arm``: how far it goes on straight, as part of the
    way from lane to lane. netconvert takes the point where the two directions meet, and that may lie far out."""
    far = math.dist(begin, end) * arm
    corners = np.array([begin, (begin[0] + far * along[0], begin[1] + far * along[1]), (end[0] - far * onward[0], end[1] - far * onward[1]), end])
    part = np.linspace(0.0, 1.0, 13)[:, None]
    weights = np.hstack([(1 - part) ** 3, 3 * (1 - part) ** 2 * part, 3 * (1 - part) * part ** 2, part ** 3])
    return [(float(x), float(y)) for x, y in weights @ corners]


def _ways_that_swing_out(drawn: _Drawn) -> tuple[dict[Link, list[Point]], list[list[Any]]]:
    """New curves for ways out of one road that cross only because one swings out, and the crossings that no curve ends."""
    roads = drawn.roads
    by_road: dict[str, list[Link]] = defaultdict(list)
    for link in drawn.ways:
        if link[0] in roads.edges and "passenger" in roads.links.get(link, ()):
            by_road[link[0]].append(link)
    new: dict[Link, list[Point]] = {}
    left: list[list[Any]] = []

    def crossings(road: str, ways: dict[Link, list[Point]]) -> list[tuple[Link, Link]]:
        lines = {link: shapely.LineString(ways.get(link) or drawn.ways[link]) for link in by_road[road]}
        return [(one, other) for one, other in itertools.combinations(sorted(lines), 2)
                if one[1] != other[1] and one[2:] != other[2:] and lines[one].crosses(lines[other])]

    for road in sorted(by_road):
        ends = {link: (_ends_of_lanes(roads, link[0], True)[link[1]], _ends_of_lanes(roads, link[2], False)[link[3]]) for link in by_road[road]}
        mine: dict[Link, list[Point]] = {}
        for one, other in crossings(road, mine):
            if shapely.LineString(ends[one]).crosses(shapely.LineString(ends[other])):
                continue  # the lanes do not lie in the order of the roads they lead to
            now = len(crossings(road, mine))
            tries = []
            for links in ((one,), (other,), (one, other)):
                for arm in (0.5, 0.4, 0.3):
                    curves = {link: _curve(ends[link][0], _heading(_middle(roads, link[0]), True), ends[link][1], _heading(_middle(roads, link[2]), False), arm)
                              for link in links}
                    sharper = max(drawn.corner(link, curve) - drawn.corner(link) for link, curve in curves.items())
                    if sharper <= 3 * _CORNER_DEG and len(crossings(road, {**mine, **curves})) < now:
                        tries.append((sharper, len(links), -arm, curves))
            if tries:
                mine |= min(tries, key=lambda found: found[:3])[3]
            else:
                left.append([road, one[2], other[2], "no curve keeps the two apart"])
        new |= mine
    return new, left


def _not_as_asked(after: ET.Element, curves: dict[Link, list[Point]]) -> dict[Link, str]:
    """The new ways that netconvert did not draw as they were asked for, with the reason.

    A way on which cars wait inside the junction is cut in two there, and netconvert lays the second part beside that of the other lanes of
    the same turn. That is wrong where one lane leads into two lanes that are not beside each other: the way then ends beside its lane.
    What is wrong with one way of a road is put down to all new ways of that road.
    """
    roads = Roads(after)
    wrong: dict[str, str] = {}
    for link, parts in _parts_inside(after).items():
        if link[0] not in {road for road, *_ in curves}:
            continue
        stops = [[_ends_of_lanes(roads, link[0], True)[link[1]]], *parts, [_ends_of_lanes(roads, link[2], False)[link[3]]]]
        gap = max(math.dist(before[-1], following[0]) for before, following in zip(stops, stops[1:]))
        drawn = shapely.LineString([point for part in stops for point in part])
        if gap > _BESIDE_ITS_LANE_M:
            wrong[link[0]] = f"the way to lane {link[3]} of {link[2]} would have a gap of {gap:.1f} m"
        elif link in curves and drawn.hausdorff_distance(shapely.LineString(curves[link])) > _BESIDE_ITS_LANE_M:
            wrong[link[0]] = f"the way to lane {link[3]} of {link[2]} would not be the one that was asked for"
    return {link: wrong[link[0]] for link in curves if link[0] in wrong}


def write_ways(net: Net, curves: dict[Link, list[Point]]) -> tuple[dict[Link, list[Point]], list[list[Any]], str]:
    """Have netconvert draw these ways; the network is changed by those that it draws as they were asked for. Returns these, the others with
    the reason, and why nothing could be written at all."""
    before, own, left = Roads(net.root), attributes_of_links(net.root), []
    while curves:
        patch = ET.Element("connections")
        for link, curve in sorted(curves.items()):
            ET.SubElement(patch, "connection", {**own[link], "shape": " ".join(f"{x:.2f},{y:.2f}" for x, y in curve)})
        trial = net.copy()
        tree = trial.convert(patch=patch, patch_option="--connection-files")
        if tree is None:
            net.error = trial.error
            return {}, left, "netconvert_could_not_draw_the_ways"
        after = Roads(tree.getroot())
        if after.links != before.links or after.lit != before.lit:
            return {}, left, "a_link_between_two_roads_changed"
        wrong = _not_as_asked(tree.getroot(), curves)
        if not wrong:
            net.take(tree)
            break
        left += [[*link, reason] for link, reason in sorted(wrong.items())]
        curves = {link: curve for link, curve in curves.items() if link not in wrong}
    return curves, left, ""


def draw_the_ways(net: Net) -> dict[str, Any]:
    """Draw the ways of one road through a junction so that they do not cross when their lanes lie in the order of the roads they lead to.

    To be called when no stop line moves any more: a way is drawn from lane to lane, and a stop line that moves later would leave it
    behind. Every way has to begin and end at its lanes, without a gap. Where one does not, the ways of that road keep the drawing of
    netconvert and are listed.
    """
    curves, left = _ways_that_swing_out(_Drawn(net.root))
    curves, not_drawn, reason = write_ways(net, curves)
    if reason:
        return {"status": "blocked", "reason": reason, "error": net.error}
    return {"status": "measured" if curves else "no_effect", "ways": len(curves), "examples": [[*link] for link in sorted(curves)][:EXAMPLES],
            "left": (left + not_drawn)[:EXAMPLES]}


def curve_between(roads: Roads, link: Link, arm: float, aside: float = 0.0) -> list[Point]:
    """The way of a link from its lane to the next, straighter the smaller ``arm`` is; 0: a straight line. ``aside``: how many metres its middle is led
    round to the right, or to the left where it is less than nothing; the way leaves and enters the lanes as before."""
    start, a, end, b = link
    curve = _curve(_ends_of_lanes(roads, start, True)[a], _heading(_middle(roads, start), True),
                   _ends_of_lanes(roads, end, False)[b], _heading(_middle(roads, end), False), arm)
    if not aside:
        return curve
    points = np.array(curve)
    along = np.gradient(points, axis=0)
    right = np.stack([along[:, 1], -along[:, 0]], axis=1) / np.maximum(np.hypot(*along.T), 1e-6)[:, None]
    return [(float(x), float(y)) for x, y in points + aside * (np.sin(np.linspace(0.0, np.pi, len(points))) ** 2)[:, None] * right]
