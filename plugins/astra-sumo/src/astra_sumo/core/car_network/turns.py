"""Every lane of an approach leads where the map says.

Which lane leads into which road is a guess of netconvert, and a joined junction keeps every way that a car could find between its
old parts. The map knows more (``street_map``): which turns there are, and at many junctions how every lane is painted. This step comes
late, when a junction is one place and its stop line is the end of one road. Without the OSM file of the build it does nothing.

**Turns that the map forbids are closed** (``turn_not_on_the_map``): by a restriction that names the turn or leaves no lawful way there, or
by the tags of the way there, as at a gate for buses. Every class of vehicles has its own answer: a turn that is forbidden except for
buses stays open to buses. Where the map only has no way there, and says nothing, the turn stays open and the report names it
(``ways_left_open``). A restriction for some hours closes nothing, for the network has no clock; the report names it.

**Painted lanes lead where they are painted** (``painted_lanes``). ``turn:lanes`` names the turns of every lane; the arrows are those
at the stop line, also where the joined junction has swallowed the last metres of the road. Arrows and roads are matched in their
order across the road, every arrow to the bends it can mean, and every road to no more lanes than it has if that can be; of two
answers the one that has all ways of the other counts, and if there is none the approach is left alone. A lane without an arrow among
painted ones goes straight on. Paint closes a road only if it states all ways of the approach: every car lane has an arrow, there are as
many arrows as lanes up to the stop line, and none of them can mean the road, not even one on a lane that is closed to cars. Else the road
stays with the outer lane that has it. A joined junction may hold further painted lines, as between two carriageways that are crossed: the
last one before the turn tells whether a road is closed. An arrow speaks for the first real turn on the way: at a crossing with an offset
one turns left and then right, and only the first is painted. Two arrows may mean one road: where the road ahead bends to the left,
``slight_left`` on the left lane and ``through`` on the others are both for it. A lane that is painted for it and for a turn keeps both.
Where the map contradicts itself, an arrow for the turn at the kerb against ``only_straight_on``, and no other road answers to the arrow, the
arrow is right, and the report names it among ``ways_left_open``.

**Without any arrow all lanes go straight on** (``no_arrows_straight_on``), if it is clear which road that is and it has as many lanes
as arrive, or more. The turns are for the outer lanes: to the left from the left lane, to the right from the right one.

**At a light nobody turns back** (``turning_back``) where another way goes on: out of one half of a street into the other half of the same
one. A sharp turn into another street is a turn. It stays where the arrow for it is painted, where the map has a link road for nothing
else, and where the other half is so far away that a car gets round in one go and no other road lies on that side. Away from the lights the
map says nothing about it, and it stays unless a restriction forbids it. A lane that is left with nothing else has lost its way, for turning
back is no way on, and goes where the lane beside it goes: a mapper paints a lane for a left turn that a restriction forbids, netconvert leaves
it the turning back, and the city's table has it go straight on (Hamburg, Glacischaussee). It stays where an arrow across the road is painted
on the lane and no other road answers to it, or where the other half goes off like any turn.

**Every car lane leads on** (``every_lane_leads_on``). A lane without any way takes that of the lane beside it. Two lanes may run into
one where the road itself goes on with fewer lanes, or at a light; else a lane that ends stays one that ends. And where its arrow points
to a road that the map closes to cars it is no lane for them, and stays as it is.

**Two lanes of one approach never cross** (``lanes_do_not_cross``): of two lanes the one further right leads to no road further left than
any road of the other. Cars of one road do not yield to each other. Which road is further left is told by its place round the junction,
not by its bend: at a fork two roads begin side by side in one direction.

**Nor do their ways where they are drawn** (``ways_do_not_cross``). The place on the map does not tell everything: a way back swings out over the
lanes beside it where the other half of the street begins ahead of the stop line, a lane with two links into one road reaches the far one
across its neighbour, and of two roads that go off side by side the one further right may begin further left. SUMO gives no right of way
between the lanes of one road, both have green together, and the cars hit each other. So the network is drawn with the new links, as the
later steps will leave it (``lanes_across``), and where two ways cross by 15 degrees or more the approach is corrected once more: the lane keeps
the link that does not cross; the way back is closed; or the two roads change places among the lanes, unless an arrow is against it. What
crosses all the same stays, and the report names it in ``ways_that_cross``.

**Every approach is a correction of its own.** It is taken only if it gives nobody a way that the map does not have for him, and if
afterwards every way that the map has from here is still there, no lane has lost its last way, and a road that is no longer a way on from
here can still be reached from here by another way, by every class that took this one; so no road is left without an entry. Otherwise the
approach stays as it was, and the report says why. A new link has the light of its road, or none if that has none.
"""
from __future__ import annotations

import itertools
import math
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import shapely

from ..lane_joins import CLEAR_MATCH_DEG, STRAIGHT_ON_DEG
from .drawing import _Drawn, _ways_inside, _ways_that_swing_out, draw_anew
from .model import EXAMPLES, TURN_BACK_DEG, Link, Net, Roads, points_of
from .places import LINK_LIMIT, _link_element
from .street_map import ALL, ARROWS, CAR, NO, NONE, Kinds, Paint, StreetMap

_ORDER = tuple(ARROWS)
# Matching arrows and roads: what an arrow without a road costs, a road without an arrow, and a lane more than the road has, in degrees of
# bend. From 30 to 70 degrees for the last the answers are the same (Hamburg, Zurich, Ingolstadt, January 2027).
_NO_ROAD, _NO_ARROW, _NO_LANE = 100.0, STRAIGHT_ON_DEG, 50.0
_FORK_DEG = 35.0  # where all roads bend by less the order says which is the left one, not the angle
_LATER_DEG = 40.0  # a way that runs on behind a junction bends by less
_MOST_WAYS = 5
_NEW_WAY = 3.0  # sorting lanes that cross: to give a lane a new road costs more than to take one off it, which is 2 at most
_TRIES = 6
# Two ways out of one road cross when they meet at more than this. Cars that go together on both hit each other there, for SUMO gives no right
# of way between the lanes of one road.
ACROSS_DEG = 15.0
# A car turns back in one go where the lanes it leaves and enters are this far apart across the road: the turning circle between kerbs.
# Of 35 turnings back at lights that Hamburg's own table can judge 34 do not exist, among them all into a lane less than 10 m away
# (January 2027).
_TURNING_CIRCLE_M = 11.0
# Another road on the side to which a road leads back bends by more than this. Of the ways at lights that lead back past such a road, and that
# the map allows, one of 40 is in Hamburg's own table; of those without another road on that side 2 of 16 are (January 2027).
_ASIDE_DEG = 30.0


def _is_fork(bends: Sequence[float]) -> bool:
    return len(bends) > 1 and max(map(abs, bends)) <= _FORK_DEG


def _can_mean(arrow: str, bend: float, beside_straight: bool, fork: bool) -> bool:
    """Whether an arrow can mean a road that bends by so many degrees. Beside a lane painted straight on a left or right arrow means a
    real turn; without one, and at a fork, both roads may bend a little."""
    if arrow == "through":
        return abs(bend) <= STRAIGHT_ON_DEG
    bend = -bend if "left" in arrow else bend
    if arrow.startswith("slight"):
        return -_FORK_DEG <= bend <= 130.0
    if arrow.startswith("sharp"):
        return bend >= 70.0
    return bend >= (20.0 if beside_straight else -10.0) or fork


def _without_crossing(leads: Sequence[set[int]], price: Sequence[float]) -> list[set[int]]:
    """The roads of every lane so that no two lanes cross, with the least change. Lanes and roads are numbered from the left; every road
    keeps a lane and every lane a road. ``price``: what it costs to take a road off a lane."""
    best: dict[int, tuple[float, list[set[int]]]] = {-1: (0.0, [])}  # by the last road that the lanes so far lead to
    for now in leads:
        found: dict[int, tuple[float, list[set[int]]]] = {}
        for last, (cost, lanes) in best.items():  # the next lane begins with the same road or the one after it
            for first, stop in itertools.combinations_with_replacement(range(max(last, 0), len(price)), 2):
                roads = set(range(first, stop + 1))
                changed = cost + sum(price[road] for road in now - roads) + _NEW_WAY * len(roads - now)
                if first <= last + 1 and changed < found.get(stop, (math.inf,))[0]:
                    found[stop] = changed, [*lanes, roads]
        best = found
    return best[len(price) - 1][1]


def _matches(bends: Sequence[float], painted: Collection[Sequence[str]]) -> list[tuple[float, tuple[str, ...]]]:
    """Which arrow means which road, for every way to give them out in the same order across the road, with what it costs. "": a road that
    no lane is painted for."""
    present, fork = [arrow for arrow in _ORDER if any(arrow in lane for lane in painted)], _is_fork(bends)
    found = []
    for arrows in itertools.product([*present, ""], repeat=len(bends)):
        pairs = [(arrow, bend) for arrow, bend in zip(arrows, bends) if arrow]
        used = [arrow for arrow, _roads in itertools.groupby(arrows) if arrow]
        if used == sorted(set(used), key=_ORDER.index) and all(_can_mean(arrow, bend, "through" in present, fork) for arrow, bend in pairs):
            cost = _NO_ROAD * (len(present) - len(used)) + _NO_ARROW * arrows.count("") + sum(abs(bend - ARROWS[arrow]) for arrow, bend in pairs)
            found.append((cost, arrows))
    return found


class _Ways(_Drawn):
    """The ways of a network through its junctions, without the shared ground that the drawing step measures as well."""

    def __init__(self, root: ET.Element) -> None:
        self.roads, self.ways = Roads(root), _ways_inside(root)


def lanes_across(net: Net, known: Collection[frozenset[Link]] = (), links: Collection[Link] | None = None) -> tuple[set[frozenset[Link]], set[frozenset[Link]]]:
    """Ways of cars out of two lanes of one road into two roads that cross inside the junction: those that will in the finished network, and
    those that will not, because a later step moves the exits to their lanes and bends what swings out. Without those that are ``known``, and
    where there are ``links`` only the ways that cross one of these."""
    now = {pair for pair in _across_as_it_is(net.root) if pair not in known and (links is None or not pair.isdisjoint(links))}
    if not now:
        return now, now
    later = net.copy()
    draw_anew(later)
    for_good = now & _across_as_it_is(later.root)
    return for_good, now - for_good


def _across_as_it_is(root: ET.Element) -> set[frozenset[Link]]:
    drawn = _Ways(root)
    lines = {link: shapely.LineString(points) for link, points in (drawn.ways | _ways_that_swing_out(drawn)[0]).items() if CAR in drawn.roads.links.get(link, ())}
    by_road: dict[str, list[Link]] = defaultdict(list)
    for link in sorted(lines):
        by_road[link[0]].append(link)
    return {frozenset((one, other)) for links in by_road.values() for one, other in itertools.combinations(links, 2)
            if one[1] != other[1] and one[2] != other[2] and _meet_at(lines[one], lines[other]) >= ACROSS_DEG}


def _meet_at(one: shapely.LineString, other: shapely.LineString) -> float:
    """Degrees between two lines where they cross first, 0 if they do not."""
    if not one.crosses(other):
        return 0.0
    at = shapely.Point(shapely.get_coordinates(one.intersection(other))[0])
    headings = []
    for line in (one, other):
        here = line.project(at)
        (x, y), (u, v) = (line.interpolate(metres).coords[0] for metres in (max(here - 1.0, 0.0), min(here + 1.0, line.length)))
        headings.append(math.degrees(math.atan2(v - y, u - x)))
    return abs((headings[0] - headings[1] + 180.0) % 360.0 - 180.0)


class _Approaches:
    """The links of the network while one approach after the other is corrected."""

    def __init__(self, roads: Roads, street_map: StreetMap, leave: Collection[str] = (), across: Iterable[frozenset[Link]] = ()) -> None:
        self.roads, self.map, self.leave = roads, street_map, leave
        self.across: dict[str, list[frozenset[Link]]] = defaultdict(list)  # the ways of an approach that cross as they are drawn
        for pair in across:
            self.across[next(iter(pair))[0]].append(pair)
        self.links: dict[str, dict[Link, Kinds]] = defaultdict(dict)
        for link, kinds in roads.links.items():
            self.links[link[0]][link] = kinds
        self._had = dict(self.links)
        self.changed: dict[str, None] = {}
        self.rows: list[dict[str, Any]] = []
        self.closed: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}  # ways of cars that are no more, why, and what says so
        self._next: dict[str, dict[Kinds, set[str]]] = defaultdict(dict)
        self._against_only: dict[str, set[str]] = {}

    # What an approach looks like

    def lanes(self, name: str) -> list[int]:
        """The lanes cars may use, from the left."""
        return sorted((lane for lane, kinds in enumerate(self.roads.lanes[name]) if CAR in kinds), reverse=not self.map.left_hand)

    def leads_to(self, name: str) -> list[set[str]]:
        """The roads a car reaches from every car lane, from the left."""
        return [{link[2] for link, kinds in self.links[name].items() if link[1] == lane and CAR in kinds} for lane in self.lanes(name)]

    def ways_on(self, name: str) -> list[str]:
        """The roads a car may take, from the left, without turning back: those the map has, and those it takes now that the map does not
        close."""
        by_map = {other for other, kinds in self.map.exits(name).items() if CAR in kinds}
        now = {other for other in set().union(*self.leads_to(name)) if CAR not in self.map.barred(name, other)[0]}
        return self._from_the_left(name, by_map | now | self.painted_against_only(name))

    def _from_the_left(self, name: str, roads: Iterable[str]) -> list[str]:
        return sorted((other for other in roads if not self.map.turns_back(name, other)), key=lambda other: (self.map.clockwise(name, other), other))

    def _cross(self, name: str, roads: Sequence[Collection[str]]) -> bool:
        """Whether two lanes of an approach cross; ``roads``: those of every lane, from the left."""
        places = [[self.map.clockwise(name, other) for other in its] for its in roads if its]
        return any(max(left) > min(right) for left, right in itertools.combinations(places, 2))

    def painted_against_only(self, name: str) -> set[str]:
        """Roads on the side of the kerb that an arrow names although a restriction allows only another one, where no other road answers to
        that arrow. Who draws ``only_straight_on`` to forbid the way across the oncoming traffic forgets the turn at the kerb: Hamburg's own
        table has six of seven such turns, and not the one across (January 2027)."""
        if name not in self._against_only:
            by_map, by_arrows = (self._from_the_left(name, (other for other, kinds in self.map.exits(name, *level).items() if CAR in kinds)) for level in ((), (NO,)))
            shut, found = [other for other in by_arrows if other not in by_map], set()
            kerb = "left" if self.map.left_hand else "right"
            for arrow in {arrow for lane in self.map.arrows(name, len(self.lanes(name))) for arrow in lane if kerb in arrow} if shut else ():
                if not any(_can_mean(arrow, self.map.bend(name, other), True, False) for other in by_map):
                    found |= {other for other in shut if _can_mean(arrow, self.map.bend(name, other), True, False)}
            self._against_only[name] = found
        return self._against_only[name]

    def _map_has(self, name: str, other: str) -> Kinds:
        """Who may be given a new way from one road to another: whom the map lets go there. An arrow at the kerb stands against a restriction
        that allows only another way, and against nothing else."""
        return self.map.exits(name, NO if other in self.painted_against_only(name) else ALL).get(other, frozenset())

    def _room_to_turn(self, link: Link) -> float:
        """Metres across the road between the lane a link leaves and the lane it enters."""
        name, lane, other, to = link
        (x, y), (u, v) = (points_of(self.roads.edges[road].findall("lane")[number].get("shape", ""))[at] for road, number, at in ((name, lane, -1), (other, to, 0)))
        heading = math.radians(self.map.ends[name])
        return abs((u - x) * math.cos(heading) - (v - y) * math.sin(heading))

    # When a correction is taken

    def _still_leads_to(self, name: str, other: str, kinds: Kinds) -> bool:
        """Whether vehicles of these classes still come from one road to another: all by one way, or each class by its own."""
        seen, todo = {name}, [name]
        for at in todo:
            if kinds not in self._next[at]:
                self._next[at][kinds] = {link[2] for link, may in self.links[at].items() if kinds <= may}
            new = self._next[at][kinds] - seen
            if other in new:
                return True
            seen |= new
            todo += sorted(new)
        return len(kinds) > 1 and all(self._still_leads_to(name, other, frozenset({kind})) for kind in kinds)

    def _reason_against(self, name: str, old: Mapping[Link, Kinds], new: Mapping[Link, Kinds], denied: Collection[str]) -> str:
        """Why the new links of an approach, which are in ``links`` already, cannot be taken, or "". ``denied``: roads that the arrows say are
        no way on from here."""
        ways, lanes = ([{(link[at], kind) for link, kinds in links.items() for kind in kinds} for links in (old, new)] for at in (2, 1))
        if any(kind not in self._map_has(name, other) for other, kind in ways[1] - ways[0]):
            return "the_map_has_no_such_way"
        lost = sorted(ways[0] - ways[1])
        if any(other not in denied and kind not in self.map.barred(name, other)[0] and not self.map.turns_back(name, other) for other, kind in lost):
            return "a_way_of_the_map_would_be_closed"
        if lanes[0] - lanes[1]:
            return "a_lane_would_lose_its_last_way"
        had = {(link[2], kind) for link, kinds in self._had.get(name, {}).items() for kind in kinds}  # what a rule before this one opened is no loss
        if not all(self._still_leads_to(name, other, frozenset(kind for _other, kind in rows))
                   for other, rows in itertools.groupby((way for way in lost if way in had), key=lambda way: way[0])):
            return "no_other_way_to_the_road"
        return ""

    def _put(self, name: str, links: dict[Link, Kinds]) -> None:
        self.links[name] = links
        self._next.pop(name, None)

    def correct(self, name: str, rule: str, new: Mapping[Link, Kinds], denied: Collection[str] = ()) -> bool:
        """Take the new links of one approach if nothing is lost by it, else leave it as it was. Either is written down."""
        old, new = self.links[name], {link: kinds for link, kinds in new.items() if kinds}
        if new == old:
            return False
        self._put(name, new)
        reason = "netconvert_does_not_take_it" if name in self.leave else self._reason_against(name, old, new, denied)
        if reason:
            self._put(name, old)
        else:
            self.changed[name] = None
        self.rows.append({"place": self.roads.end(name), "approach": name, "rule": rule, "before": self.told(name, old),
                          "after": self.told(name, new), **({"left_as_it_was": reason} if reason else {})})
        if not reason:
            roads = [{link[2] for link, kinds in links.items() if CAR in kinds} for links in (old, new)]
            self.closed.update(((name, other), self._why_closed(name, other, rule, old)) for other in sorted(roads[0] - roads[1]))
        return not reason

    def _why_closed(self, name: str, other: str, rule: str, old: Mapping[Link, Kinds]) -> tuple[str, dict[str, Any]]:
        """Why a road is no way on any more, and what says so; ``old``: the links that led there."""
        if rule == "turning_back":
            metres = max(self._room_to_turn(link) for link, kinds in old.items() if link[2] == other and CAR in kinds)
            if metres < _TURNING_CIRCLE_M:
                return "nobody turns back at a light into a lane so near", {"metres": round(metres, 1)}
            return "nobody turns back at a light past another road on that side", {"metres": round(metres, 1), "other_road": self._beside(name, other)}
        if rule == "turn_not_on_the_map":
            return self.map.barred(name, other)[1:]
        if rule == "ways_do_not_cross":
            return "the way back cuts across the lane beside it", {"way_of_that_lane": next((
                there for pair in self.across[name] for _name, _lane, there, _to in sorted(pair) if there != other and other in {link[2] for link in pair}), "")}
        paint = self.map.paint(name, len(self.lanes(name)))
        line = self._closed_by(name, other, paint, False) or paint
        return "no arrow names it", {"way": line.way, "turn_lanes": line.text}

    def doubt(self, name: str, other: str) -> tuple[str, dict[str, Any]] | None:
        """What speaks against a way for cars that is there, if anything does."""
        doubt = self.map.doubt(name, other)
        if doubt is None or other not in self.painted_against_only(name):
            return doubt
        paint = self.map.paint(name, len(self.lanes(name)))
        return "an arrow names it, against a restriction that allows only another way", {**doubt[1], "way": paint.way, "turn_lanes": paint.text}

    def told(self, name: str, links: Mapping[Link, Kinds]) -> dict[str, list[str]]:
        """For every lane the roads it leads to, with the classes if they are not all that may use both lanes."""
        told: dict[str, dict[str, None]] = {str(lane): {} for lane in range(len(self.roads.lanes[name]))}
        for (_name, lane, other, to), kinds in sorted(links.items()):
            whole = kinds == self.roads.lanes[name][lane] & self.roads.lanes[other][to]
            told[str(lane)][other if whole else f"{other} ({' '.join(sorted(kinds))})"] = None
        return {lane: list(roads) for lane, roads in told.items()}

    # The rules

    def not_on_the_map(self, name: str) -> None:
        """Close the turns that the map forbids, for the classes it forbids them to: by a restriction, or by the tags of the way there.

        A way that the map does not have at all stays open, and the report names it: the map may be drawn otherwise there than the
        search reads it. Where the map forbids every way on, something must be wrong with it, and the report says so."""
        links, excused = self.links[name], self.painted_against_only(name)
        shut = {other: self.map.barred(name, other)[0] for other in {link[2] for link in links} - excused}
        if len(shut | dict.fromkeys(excused)) > 1 and any(kinds & shut.get(link[2], frozenset()) for link, kinds in links.items()):
            if self.map.exits(name):
                self._go_on_instead(name, "turn_not_on_the_map", lambda link, kinds: CAR in shut.get(link[2], frozenset()))
                self._close(name, "turn_not_on_the_map", lambda link, kinds: kinds - shut.get(link[2], frozenset()))
            else:
                self.correct(name, "turn_not_on_the_map", {link: kinds - shut.get(link[2], frozenset()) for link, kinds in links.items()})

    def turning_back(self, name: str) -> None:
        """Close the turning back at a light where another way goes on.

        The map states it by an arrow: that for turning back, or one to that side where the two halves of the street meet at less than 150
        degrees, so that it is a turn like any other there. Or by a link road that leads from one half into the other and nowhere else. Where
        it states nothing nobody turns back into a lane so near that the car would have to stop and reverse, nor past another road on the same
        side, however wide the street is: an arrow to that side means the other road. Buses may where the map leaves the turn to them alone."""
        roads = {link[2] for link in self.links[name]}
        back = {other for other in roads if self.map.turns_back(name, other)}
        if back and roads - back and self.roads.end(name) in self.roads.lights:
            lanes = self.lanes(name)
            arrows = dict(zip(lanes, self.map.arrows(name, len(lanes))))
            past = {other for other in back if self._beside(name, other)}
            free = {other for other in back if self.map.made_for_turning(name, other)}
            only = {lane for lane, its in zip(lanes, self.leads_to(name)) if its <= back}

            def stays(link: Link, kinds: Kinds) -> bool:
                at_the_node = self.map.turned(name, link[2])[0]
                named = [arrow for arrow in arrows.get(link[1], ()) if arrow == "reverse" or (arrow in ARROWS and arrow != "through" and abs(
                    at_the_node) <= TURN_BACK_DEG and _can_mean(arrow, at_the_node, True, False))]
                return link[2] not in back or link[2] in free or CAR not in kinds or bool(named) or (
                    link[2] not in past and self._room_to_turn(link) >= _TURNING_CIRCLE_M) or (
                    link[1] in only and self._is_meant(name, link[2], arrows.get(link[1], ())))

            self._go_on_instead(name, "turning_back", lambda link, kinds: not stays(link, kinds))
            self._close(name, "turning_back", lambda link, kinds: kinds if stays(link, kinds) else frozenset())

    def _is_meant(self, name: str, back: str, arrows: Iterable[str]) -> bool:
        """Whether turning back is what a lane without any other way is there for: the other half goes off like any turn, or an arrow across the
        road is painted on the lane and no other road lies on that side, not even one that it may not enter. Never where the map forbids it."""
        if CAR in self.map.barred(name, back)[0]:
            return False
        beside = [self.map.bend(name, other) for other in self.map.exits(name, NONE) if not self.map.turns_back(name, other)]
        return abs(self.map.turned(name, back)[0]) <= TURN_BACK_DEG or any(
            self._across(arrow) and not any(_can_mean(arrow, bend, True, False) for bend in beside) for arrow in arrows)

    def _beside(self, name: str, back: str) -> str:
        """Another road on the side to which a road leads back, or "": one that cars take now, or that the map lets them take."""
        roads = set().union(*self.leads_to(name)) | {other for other, kinds in self.map.exits(name).items() if CAR in kinds}
        bends = {other: self.map.bend(name, other) for other in sorted(roads - {back}) if not self.map.turns_back(name, other)}
        beside = [other for other, bend in bends.items() if abs(bend) > _ASIDE_DEG and (bend < 0.0) == (self.map.bend(name, back) < 0.0)]
        return min(beside, key=lambda other: abs(bends[other]), default="")

    def _close(self, name: str, rule: str, rest: Callable[[Link, Kinds], Kinds]) -> None:
        """Take classes off links, road by road; ``rest`` are those that stay. A lane that has no other way keeps the one it has."""
        for other in sorted({link[2] for link, kinds in self.links[name].items() if rest(link, kinds) != kinds}):
            links = self.links[name]
            new = {link: rest(link, kinds) if link[2] == other else kinds for link, kinds in links.items()}
            lead_on = {link[1] for link, kinds in new.items() if kinds}
            kept = {link: kinds if link[1] in lead_on else links[link] for link, kinds in new.items()}
            self.correct(name, rule, kept)
            if new != kept:
                self.correct(name, rule, new)  # for the report: it is refused

    def painted(self, name: str) -> None:
        """Let every lane lead to the roads its arrows name.

        The map states the arrows of all car lanes at the stop line. Where it has none, or another number, nothing is done here; where
        the same way of the map runs on behind the junction they speak of a later one."""
        lanes, ways, now = self.lanes(name), self.ways_on(name), self.leads_to(name)
        paint = self.map.paint(name, len(lanes))
        if not any(paint.arrows) or not 0 < len(ways) <= _MOST_WAYS or (len(set(ways).union(*now)) == 1 and all(now)):
            return
        way = self.map.stop_line(name)[-1][0]
        if any(way in self.map.ways_of[other] and abs(self.map.bend(name, other)) < _LATER_DEG for other in ways):
            return
        arrows, bends = [lane or ["through"] for lane in paint.arrows], [self.map.bend(name, other) for other in ways]
        closed = {other for other in ways if self._closed_by(name, other, paint, _is_fork(bends))}
        answers = []
        for cost, names in _matches(bends, arrows):
            want = self._by_arrows(name, ways, names, arrows, now, paint.complete)
            if want is not None:
                too_many = sum(max(0, sum(other in roads for roads in want) - len(self.lanes(other))) for other in ways)
                answers.append((cost + _NO_LANE * too_many, want))
        near = [want for cost, want in answers if cost < min(cost for cost, _want in answers) + CLEAR_MATCH_DEG]
        for want in near:
            if all(roads >= less for other in near for roads, less in zip(want, other)):  # it has every way of the others
                for other in set(ways).difference(closed, *want):  # an arrow may mean it as well: it stays with the outer lane that has it
                    holders = [number for number, has in enumerate(now) if other in has]
                    if holders:
                        want[holders[0] if ways.index(other) < len(ways) / 2 else holders[-1]].add(other)
                self._deal_out(name, "painted_lanes", want, closed.difference(*want))
                break

    def _across(self, arrow: str) -> bool:
        """Whether an arrow points to the side of the oncoming traffic."""
        return arrow == "reverse" or (arrow in ARROWS and ("right" if self.map.left_hand else "left") in arrow)

    def _closed_by(self, name: str, other: str, paint: Paint, fork: bool) -> Paint | None:
        """The painted line that closes a road: it states all ways, and none of its arrows can mean the turn that a car makes between it and the
        next line, or the road. Straight on to a further line is no turn: the arrows speak of what comes there. Nothing is closed where the
        line of the approach itself does not state all ways."""
        lines = self.map.lines(name, other, paint) if paint.complete else []
        for number, (line, *turns) in enumerate(lines, 1):
            on_to_the_next = number < len(lines) and abs(turns[0]) <= STRAIGHT_ON_DEG
            arrows = line.every.intersection(ARROWS)
            if line.complete and not on_to_the_next and not any(_can_mean(arrow, turn, line is paint, fork) for arrow in arrows for turn in turns):
                return line
        return None

    def _by_arrows(self, name: str, ways: Sequence[str], names: Sequence[str], arrows: Sequence[Sequence[str]], now: Sequence[set[str]],
                   complete: bool) -> list[set[str]] | None:
        """The roads of every lane when ``names`` are the arrows that mean ``ways``, or None if two lanes would cross then. ``complete``:
        every lane has an arrow, and roads without one are left out."""
        want: list[set[str]] = [set() for _lane in arrows]
        for arrow in dict.fromkeys(names):
            if complete and not arrow:
                continue
            roads = [other for other, its in zip(ways, names) if its == arrow]
            painted = [number for number, lane in enumerate(arrows) if arrow in lane]
            if len(roads) > 1 and all(now[number] & set(roads) for number in painted):  # several roads: every lane keeps those it has
                for number in painted:
                    want[number] |= now[number] & set(roads)
            elif painted:  # else lanes and roads are dealt out in their order
                most = max(len(roads), len(painted))
                for at in range(most):
                    want[painted[at * len(painted) // most]].add(roads[at * len(roads) // most])
            for other in roads:
                if not any(other in want[number] for number in painted):  # no lane is painted for it, or none of those has it
                    holders = painted or [number for number, has in enumerate(now) if other in has]
                    if holders:
                        want[holders[0] if ways.index(other) < len(ways) / 2 else holders[-1]].add(other)
        # straight on and bearing off may mean one road, and only one of the two is given out: a lane painted for it and for a turn keeps it
        fork = _is_fork([self.map.bend(name, other) for other in ways])
        kept = [roads | {other for other, its in zip(ways, names) if other in now[number] for arrow in arrows[number] if arrow not in names
                         and "through" in (arrow, its) and "slight" in arrow + its and _can_mean(arrow, self.map.bend(name, other), True, fork)}
                if roads else roads for number, roads in enumerate(want)]
        if not self._cross(name, kept):
            want = kept
        if self._cross(name, want):
            return None
        back = {other for other, kinds in self.map.exits(name).items() if CAR in kinds and self.map.turns_back(name, other)
                and (self.map.clockwise(name, other) > 180.0) == self.map.left_hand}
        for number, roads in enumerate(want):
            if not roads:  # no road of the network answers to its arrow: an arrow across the road may mean the other carriageway
                want[number] = back if back and any(map(self._across, arrows[number])) else now[number] & set(ways)
        return want

    def straight_on(self, name: str) -> None:
        """Let all lanes go straight on where the road ahead is wide enough, and the outer ones turn as well.

        For approaches where the map paints nothing: their lanes are only counted, and a lane that may only turn would be painted."""
        lanes, ways, now = self.lanes(name), self.ways_on(name), self.leads_to(name)
        if len(lanes) < 2 or len(ways) < 2 or self.map.has_arrows(name):
            return
        bend = {other: self.map.bend(name, other) for other in ways}
        ahead, second = sorted(ways, key=lambda other: abs(bend[other]))[:2]
        if (abs(bend[ahead]) > STRAIGHT_ON_DEG / 2 or abs(bend[second]) - abs(bend[ahead]) < CLEAR_MATCH_DEG
                or len(self.lanes(ahead)) < len(lanes)):
            return
        want = [{ahead} for _lane in lanes]
        for other in ways:
            if other != ahead and any(other in roads for roads in now):
                want[0 if ways.index(other) < ways.index(ahead) else -1].add(other)
        self._deal_out(name, "no_arrows_straight_on", want)

    def leading_on(self, name: str) -> None:
        """Give a car lane that leads nowhere the way of the lane beside it, on its own side.

        For a lane that the map does not speak of, or whose arrow finds no road here."""
        self._deal_out(name, "every_lane_leads_on", self._led_on(name, self.leads_to(name)))

    def _led_on(self, name: str, now: Sequence[set[str]]) -> list[set[str]]:
        """The roads of every lane when one that leads nowhere goes where the lane beside it goes.

        An arrow to a road that is closed to cars says that the lane is not theirs either: nothing is done then. Nor where two lanes would turn
        into one across a junction without a light: the cars would wait for the others side by side in one place, and SUMO lets them collide
        there (Zurich, January 2027)."""
        want = [set(roads) for roads in now]
        if all(now) or not any(now):
            return want
        arrows = self.map.arrows(name, len(now)) or [[]] * len(now)
        for number, roads in enumerate(now):
            closed = any(arrow in ARROWS and arrow != "through" and _can_mean(arrow, bend, True, False) for arrow in arrows[number] for bend in self.map.closed_roads(name))
            if not roads and not closed:
                beside = min((other for other, has in enumerate(now) if has), key=lambda other: abs(other - number))
                ways = sorted(now[beside], key=lambda other: self.map.clockwise(name, other))
                want[number] = {ways[0] if number < beside else ways[-1]}
        if self.roads.end(name) not in self.roads.lights and len(set().union(*now)) > 1:
            want = [roads if has or all(sum(other in ways for ways in want) <= len(self.lanes(other)) for other in roads) else set()
                    for roads, has in zip(want, now)]
        return want

    def _go_on_instead(self, name: str, rule: str, ends: Callable[[Link, Kinds], bool]) -> None:
        """A lane that has nothing but a turning back that ``ends`` has lost its way: it goes where the lane beside it goes."""
        now = self.leads_to(name)
        rest = [{link[2] for link, kinds in self.links[name].items() if link[1] == lane and CAR in kinds and not (
            self.map.turns_back(name, link[2]) and ends(link, kinds))} for lane in self.lanes(name)]
        want = [instead if roads and not left and instead else roads for roads, left, instead in zip(now, rest, self._led_on(name, rest))]
        self._deal_out(name, rule, want, all_roads=True)

    def not_crossing(self, name: str) -> None:
        """Let no two lanes of an approach cross.

        Where the map does not tell, a join may have given a lane a road further left than one of the lane on its left. The turns are for the
        outer lanes: of two ways that cross, the sharper turn is taken off its lane."""
        now = self.leads_to(name)
        if self._cross(name, now):
            order = sorted(set().union(*now), key=lambda other: self.map.clockwise(name, other))
            rows = iter(_without_crossing([{order.index(other) for other in roads} for roads in now if roads],
                                          [2.0 - abs(self.map.bend(name, other)) / 180.0 for other in order]))
            self._deal_out(name, "lanes_do_not_cross", [{order[at] for at in next(rows)} if roads else roads for roads in now], all_roads=True)

    def as_drawn(self, name: str) -> None:
        """Let no way of an approach cross that of the lane beside it where they are drawn (``lanes_across``).

        The order of the roads on the map does not tell it: of two roads that go off side by side the one further right may begin further
        left, and a way that turns back may swing out over the lanes beside it. So the links are drawn, and what crosses is mended by the
        first of these that helps and that the map allows: the lane leads into the same road by its other link; nobody turns back there; the
        two roads change places in the order, unless an arrow is against it. Else it stays, and the report names it."""
        while across := self._across_in(name, self.links[name]):
            if not any(len(self._across_in(name, new)) < len(across) and self.correct(name, "ways_do_not_cross", new)
                       for pair in across for new in self._apart(name, pair)):
                return

    def _across_in(self, name: str, links: Mapping[Link, Kinds]) -> list[frozenset[Link]]:
        return sorted((pair for pair in self.across[name] if pair <= {link for link in links if CAR in links[link]}), key=sorted)

    def _apart(self, name: str, across: frozenset[Link]) -> Iterator[dict[Link, Kinds]]:
        """Other links for an approach of which two ways cross, the least change first."""
        links, now, pair = self.links[name], self.leads_to(name), sorted(across, key=lambda link: self.lanes(name).index(link[1]))
        for link in pair:
            if any(other != link and other[:3] == link[:3] and CAR in kinds for other, kinds in links.items()):
                yield {other: kinds for other, kinds in links.items() if other != link}
        ways_back = [link[2] for link in pair if self.map.turns_back(name, link[2])]
        for back in ways_back:
            yield self._dealt(name, self._led_on(name, [roads - {back} for roads in now]))
        if ways_back:
            return  # no other lane would do it better
        first, second = (link[2] for link in pair)
        order = [other for other in sorted(set().union(*now), key=lambda other: self.map.clockwise(name, other)) if other != second]
        order.insert(order.index(first), second)
        row = iter(sorted(itertools.chain(*now), key=order.index))
        want = [set(itertools.islice(row, len(roads))) for roads in now]
        fork, paint = _is_fork([self.map.bend(name, other) for other in order]), self.map.paint(name, len(now)).arrows or [[]] * len(now)
        if all(not arrows or any(arrow in ARROWS and _can_mean(arrow, self.map.bend(name, other), True, fork) for arrow in arrows)
               for arrows, roads, had in zip(paint, want, now) for other in roads - had):
            yield self._dealt(name, want)

    def _deal_out(self, name: str, rule: str, want: Sequence[set[str]], denied: Collection[str] = (), all_roads: bool = False) -> None:
        """Links for the wanted roads of every lane. Where the same lanes lead into a road as before, its links stay. Else they go one
        beside the other into its lanes, from the inner side for a turn across the middle of the road and from the kerb otherwise."""
        now, ways = self.leads_to(name), {*self.ways_on(name), *denied}
        if not all_roads:
            want = [roads | (before - ways) for roads, before in zip(want, now)]  # with what the map does not speak of
        if want != now:
            self.correct(name, rule, self._dealt(name, want), denied)

    def _dealt(self, name: str, want: Sequence[set[str]]) -> dict[Link, Kinds]:
        """The links of an approach whose lanes lead to the wanted roads."""
        lanes = self.lanes(name)
        new = {link: kinds for link, kinds in self.links[name].items() if CAR not in kinds}
        for other in sorted(set().union(*want)):
            old = {link: kinds for link, kinds in self.links[name].items() if link[2] == other and CAR in kinds}
            wanted = [lane for lane, roads in zip(lanes, want) if other in roads]
            if {link[1] for link in old} == set(wanted):
                new.update(old)
                continue
            there, bend = self.lanes(other), self.map.bend(name, other)
            from_the_left = bend <= 30.0 if self.map.left_hand else bend < -30.0
            may = frozenset().union(*old.values()) if old else self._map_has(name, other)
            for number, lane in enumerate(wanted):
                to = there[min(max(number if from_the_left else len(there) - len(wanted) + number, 0), len(there) - 1)]
                new[name, lane, other, to] = self.roads.lanes[name][lane] & self.roads.lanes[other][to] & may
        return new


def apply_the_maps_turns(net: Net, osm_file: Path | None) -> dict[str, Any]:
    """Let the lanes of every approach lead where the map says; ``net`` has the new links then.

    ``osm_file``: the file the network was built from; without it nothing is done. The report counts what was done and what was refused,
    and names the first of both: the place, the approach, the rule, and the roads of every lane before and after.

    ``ways_closed`` has every turn of cars that is no more: the two roads, the reason, and what says so. That is the number of the
    restriction (``relation``) and the ways it is carried on over to the road (``over``); the way that is closed to cars, with its ``tags``; the
    way with the arrows (``way``, ``turn_lanes``); or the ``metres`` across to the lane behind a turning back, and the ``other_road`` that lies
    on the same side. ``ways_left_open`` has in the same form every turn that stays although something on the map speaks against it, and
    ``ways_that_cross`` every two ways out of one road that cross and could not be mended, each as road, lane, road and lane.
    """
    location = net.root.find("location")
    if osm_file is None or location is None or not location.get("projParameter", "").startswith("+"):
        return {"status": "no_effect", "reason": "no_osm_file" if osm_file is None else "the_network_has_no_place_on_the_map", "turns": []}
    roads = Roads(net.root)
    street_map = StreetMap(Path(osm_file), net.root, roads)
    leave: set[str] = set()
    across: set[frozenset[Link]] = set()
    for_now: set[frozenset[Link]] = set()
    for left in range(_TRIES)[::-1]:
        work = _Approaches(roads, street_map, leave, across)
        for rule in (work.not_on_the_map, work.painted, work.straight_on, work.turning_back, work.leading_on, work.not_crossing, work.as_drawn):
            for name in sorted(roads.edges):
                if street_map.front(name) is not None:
                    rule(name)
        trial = net.copy() if work.changed else net
        wrong = _take(trial, work) if work.changed else set()
        if wrong is None:
            net.error = trial.error
            return {"status": "blocked", "reason": "netconvert_could_not_set_the_links", "error": net.error, **_report(work)}
        new, more = (set(), set()) if wrong else lanes_across(trial, across | for_now)
        if not wrong and (not new or not left):  # what crosses now was known, and could not be mended
            if trial is net:
                return {"status": "no_effect", "reason": "the_lanes_lead_where_the_map_says", **_report(work, new)}
            net.take(trial.tree)
            return {"status": "measured", **_report(work, new)}
        leave |= wrong
        across |= new
        for_now |= more
    return {"status": "blocked", "reason": "a_link_between_two_roads_changed", "wrong": sorted(wrong), **_report(work)}


def _take(net: Net, work: _Approaches) -> set[str] | None:
    """Write the new links into the network. Returns the approaches that came out otherwise, in which case nothing is taken, or None
    when netconvert failed."""
    roads, patch = work.roads, ET.Element("connections")
    wanted = {link: kinds for links in work.links.values() for link, kinds in links.items()}
    with_light = {link[0] for link in roads.lit}
    lit = {link for link in wanted if (link in roads.lit if link in roads.links else link[0] in with_light)}
    for name in work.changed:
        old, new = {link: kinds for link, kinds in roads.links.items() if link[0] == name}, work.links[name]
        for link in sorted(link for link in old if new.get(link) != old[link]):
            patch.append(_link_element("delete", link))
        for link in sorted(link for link in new if new[link] != old.get(link)):
            whole = new[link] == roads.lanes[link[0]][link[1]] & roads.lanes[link[2]][link[3]]
            patch.append(_link_element("connection", link, uncontrolled=str(link not in lit).lower(),
                                       **({} if whole else {"allow": " ".join(sorted(new[link]))})))
    tree = net.convert(patch=patch, patch_option="--connection-files")
    if tree is None:
        return None
    have = Roads(tree.getroot())
    large = {junction.get("id") for junction in have.junctions if len(junction.findall("request")) > LINK_LIMIT}
    wrong = ({link[0] for link in wanted.keys() | have.links.keys() if wanted.get(link) != have.links.get(link) or (link in lit) != (link in have.lit)}
             | {name for name in work.changed if roads.end(name) in large})
    if not wrong:
        net.take(tree)
    return wrong


def _report(work: _Approaches, new: Collection[frozenset[Link]] = ()) -> dict[str, Any]:
    done, refused = [row for row in work.rows if "left_as_it_was" not in row], [row for row in work.rows if "left_as_it_was" in row]
    lost = sorted(name for name in work.roads.edges if work.map.front(name) is None)
    closed = {way: why for way, why in work.closed.items() if way[1] not in set().union(*work.leads_to(way[0]))
              and any(link[2] == way[1] and CAR in kinds for link, kinds in work._had.get(way[0], {}).items())}  # and not what a rule opened itself
    doubts = [[name, other, *doubt] for name in sorted(work.roads.edges) if work.map.front(name) is not None
              for other in sorted(set().union(*work.leads_to(name))) if (doubt := work.doubt(name, other))]
    missing = [[name, other] for name in sorted(work.roads.edges) if work.lanes(name) for other, kinds in sorted(work.map.exits(name).items())
               if CAR in kinds and not work.map.turns_back(name, other) and (name, other) not in closed
               and other not in set().union(*work.leads_to(name))]
    crossing = [list(map(list, sorted(pair))) for pair in sorted({*new, *(pair for name in work.across for pair in work._across_in(name, work.links[name]))}, key=sorted)]
    return {"approaches_changed": len(work.changed), "changed_by": dict(Counter(row["rule"] for row in done)), "turns": done[:EXAMPLES],
            "refused": len(refused), "refused_because": dict(Counter(f"{row['rule']}: {row['left_as_it_was']}" for row in refused)),
            "approaches_left_as_they_were": refused[:EXAMPLES], "approaches_not_found_on_the_map": len(lost), "not_found": lost[:EXAMPLES],
            "ways_that_cross": crossing[:EXAMPLES], "ways_closed": [[*way, *why] for way, why in sorted(closed.items())], "ways_left_open": doubts,
            "ways_of_the_map_without_a_lane": len(missing), "without_a_lane": missing[:EXAMPLES], "restrictions_by_the_hour": work.map.by_the_hour}
