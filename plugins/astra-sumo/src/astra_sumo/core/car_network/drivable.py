"""Last step: every way that the network offers to a car can be driven, lane by lane.

Two roads are linked, and a third one behind them, and still no car gets from the first to the third. No list of turns shows it and no
router sees it. In SUMO the car stands at the end of the second road for good, and so does everybody behind it. Two reasons:

- **A parted road.** A bus lane, or a line that may not be crossed, lies between its car lanes. A car that came in on one side never
  gets to an exit on the other side.
- **No room.** The car comes in on one lane and needs another, and the road is too short for it. Where two cars have to pass each other
  like this, each stands in the other's way. Measured with SUMO 1.27.1 (January 2027), two streams that change lanes against each
  other: on a piece of 6 to 20 m they stand for good in all of 64 runs, at 25 m in 5 of 16, from 30 m on in none of 64; with two lanes
  to cross up to 35 m in every run and at 50 m in half of them. ``ROOM_M`` for every lane to cross is that length. On a road that
  is only cut into pieces the metres add up, and it takes half as much again (``CUT``).

A way is looked at from the last road on which the lane does not matter yet: a car that could have taken its lane there is no fault
of the way. What is found is as short as it can be: that road, those on which the lane counts, and the road that is out of reach.

A third reason is SUMO's own. Near a ``zipper`` node a car on one of the two lanes that merge cannot change to the other: it takes itself
for the car that it has to let in. Who needs a lane on the far side, because the road behind is too short to change there, stands for good.

**What is done.** A driver chooses his lane where he enters a road. So the road before leads into the lane that the way needs as well.
The link starts on a lane that leads into this road already, keeps the lanes in their order and ends as little to the side as possible.
So no turn is opened that was not there, no lane gets a new direction, nothing is taken away, and no car gets onto a bus lane: it
crosses it inside the junction where the road begins, at a light slowly and behind the bus beside it. In the middle of a road (a node
that only this road passes) a bus lane or a line that goes on is not crossed; there only a part that no car could enter is opened, as
where a turning lane begins on the far side of a bus lane. Where lanes count over many roads the link lies in sight of the place where
they part. A zipper node in front of a road without room to change lanes becomes an ordinary merge, where one lane gives way.

**What is not done.** A way that the map forbids (a turn restriction that runs over the road in between) gets no link, and no way gets a
link that would open a forbidden one as well. A link that is there for buses only is not opened to cars. And no link lets a lane cut across
the way of the lane beside it where they are drawn (``turns.lanes_across``): cars of one road do not yield to each other. Such ways are named in
``not_offered``, with what could not be mended: a router does not know that no car can drive them. The map is followed from road to road
(``street_map``), also over the pieces that a joined junction has swallowed.
"""
from __future__ import annotations

import itertools
import math
import xml.etree.ElementTree as ET
from collections import defaultdict, deque
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Any, NamedTuple

from .model import CAR_M, EXAMPLES, Link, Net, Roads
from .places import LINK_LIMIT, SPAN_M
from .street_map import ALL, NONE, Ban, StreetMap
from .turns import lanes_across

# Metres of road for every lane to cross, so that two streams that change lanes against each other get through: two cars behind each other
# on both lanes. The runs are in the docstring above. In Hamburg, Zurich and Ingolstadt small groups of cars (40 tries a road) stood for
# good on 64 of 213 roads with less room, and on 2 of 323 with more.
ROOM_M = 4 * CAR_M
# What a road needs that is cut into two pieces, against one in one piece: with 34 m in all 22 of 60 such runs stood for good, with 39 m
# 4, with 44 m 3, with 49 and 59 m none of 120.
CUT = 1.5
ROUNDS = 6
# SUMO chooses a lane by the road a car is on and the eight behind it (``MSVehicle::updateBestLanes``, 1.27.1). A link further from the place
# where the lanes part is one of two that look the same to the car.
SIGHT = 8
_OVER = 4  # roads that a turn restriction runs over, at most
# At a light netconvert gives both the same green when a car crosses the bus lane beside it inside the junction, and SUMO lets them collide:
# 7 of 1,800 pairs that started side by side. When the car takes the link at 15 km/h the bus is ahead: none (at 20 km/h 4).
BEHIND_THE_BUS_MS = 4.17
CAR = "passenger"

Way = tuple[str, ...]


class Place(NamedTuple):
    """Where a car can be as it comes into a road."""

    lanes: frozenset[int]
    began: frozenset[int]  # the lanes it came in on where the road began, when this is a later piece of it
    behind_m: float = 0.0  # and how much of the road lies behind

    @classmethod
    def on(cls, lanes: Iterable[int]) -> Place:
        return cls(frozenset(lanes), frozenset(lanes))


class Lanes:
    """The roads of a net as a car sees them: where it can change to on a road, and which lanes lead on where."""

    def __init__(self, roads: Roads) -> None:
        self.roads = roads
        self.length = {name: roads.length(name) for name in roads.edges}
        self.side: dict[str, dict[int, dict[int, int]]] = {}  # road: lane: lane a car can change to: lanes it crosses
        for name, edge in roads.edges.items():
            is_open = [CAR in classes for classes in roads.lanes[name]]
            lines = [[_may_change(lane, key) for lane in edge.findall("lane")] for key in ("changeLeft", "changeRight")]
            self.side[name] = {}
            for lane in (lane for lane, mine in enumerate(is_open) if mine):
                self.side[name][lane] = {lane: 0}
                for step, allowed in zip((1, -1), lines):
                    at = lane
                    while allowed[at] and 0 <= at + step < len(is_open) and is_open[at + step]:
                        at += step
                        self.side[name][lane][at] = abs(at - lane)
        self.onward: dict[str, dict[str, set[tuple[int, int]]]] = defaultdict(dict)
        for name, following in roads.ways.items():
            for other, pairs in following.items():
                mine = {(a, b) for a, b in pairs if CAR in roads.links[name, a, other, b]}
                if mine:
                    self.onward[name][other] = mine
        # The next piece of a road that is only cut: every lane goes on in the same lane with the same lines, nobody joins, no light.
        self.next_piece = {name: other for name in roads.edges if (other := roads.next_road(name)) and self.side[other] == self.side[name]
                           and roads.end(name) not in roads.lights}

    def anywhere(self, name: str) -> Place:
        return Place.on(self.side[name])

    def reached(self, name: str, here: Place, room_m: float) -> set[int]:
        """The lanes of a road that a car can get to."""
        room = [(here.lanes, self.length[name])]
        if here.behind_m:
            room.append((here.began, (here.behind_m + self.length[name]) / CUT))
        return {lane for lanes, metres in room for start in lanes for lane, crossed in self.side[name][start].items()
                if crossed * room_m <= metres}

    def enter(self, name: str, other: str, here: Place, room_m: float) -> Place:
        """Where it can be as it comes into the next road."""
        leaving = self.reached(name, here, room_m)
        lanes = frozenset(end for start, end in self.onward[name].get(other, ()) if start in leaving)
        if self.next_piece.get(name) == other:
            return Place(lanes, here.began, here.behind_m + self.length[name])
        return Place.on(lanes)

    def follow(self, way: Way, here: Place, room_m: float) -> list[Place]:
        """Where a car can be on every road of a way when it comes into the first one like this."""
        places = [here]
        for name, other in zip(way, way[1:]):
            places.append(self.enter(name, other, places[-1], room_m))
        return places

    def drives(self, way: Way, room_m: float) -> bool:
        return bool(self.follow(way, self.anywhere(way[0]), room_m)[-1].lanes)

    def failing(self, room_m: float) -> list[Way]:
        """The ways that no lane of their first road can drive with this much room for a change; 0.0: cannot drive at all.

        Of several ways that bring a car to the same lanes of the same road only the shortest is followed: what comes after is the same."""
        found: set[Way] = set()
        for first, lanes in self.side.items():
            todo: deque[tuple[Way, Place]] = deque([((first,), self.anywhere(first))] if lanes else [])
            seen: set[tuple[str, Place]] = set()
            while todo:
                way, here = todo.popleft()
                last = way[-1]
                if len(way) > 1 and self.reached(last, here, room_m) == set(self.side[last]):
                    continue  # any lane is within reach: what comes after does not depend on what came before
                for other in self.onward.get(last, ()):
                    if other in way:
                        continue
                    there = self.enter(last, other, here, room_m)
                    if not there.lanes:
                        found.add((*way, other))
                    elif (other, there) not in seen:
                        seen.add((other, there))
                        todo.append(((*way, other), there))
        return sorted(way for way in found if not any(way[at:] in found for at in range(1, len(way) - 1)))


class Forbidden:
    """Ways over several roads that only a turn restriction of the map closes to cars."""

    def __init__(self, streets: StreetMap | None) -> None:
        self.streets = streets
        self.known: dict[Way, str | None] = {}

    def by(self, way: Way) -> str | None:
        """The restriction that forbids a way, as the ways of the map it names, or None: also when the map has no such way at all."""
        if self.streets is None:
            return None
        if way not in self.known:
            driven = None if self._driven(way, ALL) else self._driven(way, NONE)
            self.known[way] = self._broken(driven) if driven else None
        return self.known[way]

    def _driven(self, way: Way, level: int) -> list[str] | None:
        """The ways of the map, in a row, that a car drives for these roads and through the junctions between them. A restriction that the
        network has set aside at one of these junctions (``turns``: an arrow on the road names the turn) does not count there."""
        streets = self.streets
        levels = [level if len(way) == 2 or self.by(pair) is None else NONE for pair in itertools.pairwise(way)]
        todo: deque[tuple[int, Any, Any]] = deque()
        came: dict[tuple[int, Any, Any], tuple[int, Any, Any] | None] = {}
        for at, _metres in streets.arrivals(way[0]):
            came[0, at, _already_under(streets, way[0], at[0], levels[0])] = None
        todo.extend(came)
        while todo:
            state = number, at, under = todo.popleft()
            if number == len(way) - 1:
                row: list[str] = []
                while state:
                    row.append(state[1][0])
                    state = came[state]
                before = streets.ways_of[way[0]]
                head = before[:before.index(row[-1])] if row[-1] in before else []
                return [*head, *(name for place, name in enumerate(row[::-1]) if not place or name != row[::-1][place - 1])]
            end = streets._line[way[number]][-1]
            for there, _bend, _kinds, then in streets.onward(at, frozenset({CAR}), under, levels[number], 180.0):
                on = streets._edges_to(there) | streets._edges_to(there, streets._starts_on)
                if way[number + 1] in on:
                    following = number + 1, there, then
                elif way[number] in on or (not on and math.dist(streets.place[streets.node(there)], end) <= SPAN_M):
                    following = number, there, then
                else:
                    continue
                if following not in came:
                    came[following] = state
                    todo.append(following)
        return None

    def _broken(self, driven: list[str]) -> str:
        for at, start in enumerate(driven):
            for ban in self.streets.bans.get(start, ()):
                if tuple(driven[at:at + len(ban.ways)]) == ban.ways and at + len(ban.ways) < len(driven) and (
                        driven[at + len(ban.ways)] == ban.to) != ban.only:
                    return ("only " if ban.only else "not ") + " > ".join((*ban.ways, ban.to))
        return "a turn restriction"


def _already_under(streets: StreetMap, name: str, last: str, level: int) -> frozenset[tuple[Ban, int]]:
    """The restrictions over several ways that a car is under at the end of a road, from the ways the road itself lies on."""
    row, under = streets.ways_of[name], frozenset()
    for way, following in itertools.pairwise(row[:row.index(last) + 1] if last in row else ()):
        under = frozenset((ban, driven + 1) for ban, driven in itertools.chain(under, ((ban, 1) for ban in streets.bans.get(way, ()) if ban.counts(level)))
                          if driven < len(ban.ways) and ban.ways[driven] == following)
    return under


def _may_change(lane: ET.Element, key: str) -> bool:
    return key not in lane.attrib or bool({CAR, "all"} & set(lane.attrib[key].split()))


def _mends(lanes: Lanes, way: Way, room_m: float, refused: Collection[Link]) -> list[Link]:
    """The links that would make a way drivable, the best first. Each starts on a lane that leads into the same road already. Best is a
    link in sight of the place where the lanes part, that does not change sides with a lane beside it inside the junction, that goes as
    little to the side as possible, and that lies where the lane begins to count."""
    ahead = lanes.follow(way[:-1], lanes.anywhere(way[0]), room_m)
    found: list[tuple[int, int, int, int, int, int]] = []
    for at in range(1, len(way) - 1):
        before, road = way[at - 1], way[at]
        good = [lane for lane in lanes.side[road] if lanes.follow(way[at:], Place.on([lane]), room_m)[-1].lanes]
        pairs = lanes.onward[before][road]
        beside = lanes.roads.ways[before][road] | pairs  # with the lanes of buses
        for lane in lanes.reached(before, ahead[at - 1], room_m) & {start for start, _end in pairs}:
            for wanted in good:
                if (lane, wanted) not in beside and (before, lane, road, wanted) not in refused and _may_cross(lanes, before, road, lane, wanted):
                    found.append((max(0, len(way) - at - SIGHT), sum((start - lane) * (end - wanted) < 0 for start, end in beside),
                                  min(abs(wanted - end) for start, end in pairs if start == lane), at, lane, wanted))
    return [(way[at - 1], lane, way[at], wanted) for *_cost, at, lane, wanted in sorted(found)]


def _opened(lanes: Lanes, link: Link, forbidden: Forbidden) -> str | None:
    """The restriction that a link would make void: a forbidden way over its two roads, or one that comes to them from the road before, that
    no car could drive without the link and can with it."""
    if forbidden.streets is None:
        return None
    before, lane, road, end = link
    shut: list[Way] = []
    todo: list[Way] = [(before, road), *((name, before, road) for name in lanes.roads.feeders[before] - {road})]
    while todo:
        way = todo.pop()
        for longer in ((*way, other) for other in lanes.onward.get(way[-1], ()) if other not in way):
            if not lanes.drives(longer, 0.0):
                shut.append(longer)
            if len(longer) <= _OVER:
                todo.append(longer)
    lanes.onward[before][road].add((lane, end))
    opened = [way for way in shut if lanes.drives(way, 0.0)]
    lanes.onward[before][road].discard((lane, end))
    return next((ban for way in opened if (ban := forbidden.by(way))), None)


def _may_cross(lanes: Lanes, before: str, road: str, lane: int, wanted: int) -> bool:
    """Whether a car may cross over to ``wanted`` where ``road`` begins: at a junction always, in the middle of a road only into a
    part that no lane of the road before leads into, or that it could also get to by changing lanes there."""
    if len(lanes.roads.neighbours(lanes.roads.end(before))) > 2:
        return True
    part = lanes.side[road][wanted]
    feeding = {start for start, end in lanes.onward[before][road] if end in part}
    return not feeding or bool(feeding & lanes.side[before][lane].keys())


def zippers_without_room(net: Net, lanes: Lanes, room_m: float) -> list[str]:
    """Nodes where two lanes merge by turns and the road behind is too short to get from there to all its exits."""
    found = []
    for node in (junction.get("id", "") for junction in net.root.findall("junction") if junction.get("type") == "zipper"):
        for before, road in ((before, road) for road in lanes.roads.outgoing[node] for before in lanes.roads.feeders[road]):
            ends = [end for _start, end in lanes.onward[before].get(road, ())]
            merged = {end for end in ends if ends.count(end) > 1}
            if any(not lanes.enter(road, other, Place.on([end]), room_m).lanes for end in merged for other in lanes.onward[road]):
                found.append(node)
                break
    return sorted(found)


def _links_of(roads: Roads) -> dict[Link, frozenset[str]]:
    """The links of a net without those that turn round: netconvert adds these or leaves them out."""
    return {link: classes for link, classes in roads.links.items() if not roads.turns_back(link[0], link[2])}


def _write(net: Net, links: set[Link]) -> set[Link]:
    """Write the links into the network and return those that cannot be had: their junction then lost or got another link, or has more
    links than SUMO loads. Every junction stands for itself: where one does not work, the others get their links without it."""
    roads = Roads(net.root)
    node = {link: roads.end(link[0]) for link in links}
    with_light = {link[0] for link in roads.lit}
    patch = ET.Element("connections")
    for road, lane, other, end in sorted(links):  # a road that the light of its junction does not stop is not stopped by it on the new link
        row = ET.SubElement(patch, "connection", {"from": road, "to": other, "fromLane": str(lane), "toLane": str(end),
                                                  "uncontrolled": str(roads.end(road) in roads.lights and road not in with_light).lower()})
        if road in with_light and any((start - lane) * (to - end) < 0 and CAR not in roads.links[road, start, other, to]
                                      for start, to in roads.ways[road][other]):
            row.set("speed", str(BEHIND_THE_BUS_MS))
    tree = net.convert(patch=patch, patch_option="--connection-files")
    if tree is None:  # netconvert does not say which junction it could not do: try one half of them, then the other
        half = set(sorted(set(node.values()))[::2])
        first = {link for link in links if node[link] in half}
        return links if first == links else _write(net, first) | _write(net, links - first)
    before, after = _links_of(roads), _links_of(Roads(tree.getroot()))
    size = {junction.get("id"): len(junction.findall("request")) for junction in tree.getroot().findall("junction")}
    changed = {link for link in before.keys() | after.keys() if link not in links and before.get(link) != after.get(link)}
    wrong = {roads.end(link[0]) for link in changed | (links - after.keys())} | {name for name in node.values() if size.get(name, 0) > LINK_LIMIT}
    if wrong:
        left_out = {link for link in links if node[link] in wrong} or links
    else:
        trial = net.copy()
        trial.take(tree)
        left_out = links & set().union(*lanes_across(trial, links=links)[0])
    if not left_out:
        net.take(tree)
        return set()
    return left_out | (_write(net, links - left_out) if links - left_out else set())


def _links_needed(lanes: Lanes, room_m: float, forbidden: Forbidden, refused: Collection[Link], shut: dict[Way, str]) -> dict[Link, Way]:
    """A link for every way that fails, each with its way. They are entered in ``lanes``, so that one link serves every way it can.
    ``shut`` gets the ways that a restriction keeps from a link, with that restriction."""
    mends: dict[Link, Way] = {}
    for limit in (0.0, room_m):  # first what cannot be driven at all: its link may give the room as well
        for _round in range(ROUNDS):
            known = len(mends)
            for way in lanes.failing(limit):
                if lanes.drives(way, limit) or way in shut:
                    continue
                ban = forbidden.by(way)
                for link in () if ban else (*_mends(lanes, way, room_m, refused), *_mends(lanes, way, limit, refused)):
                    opens = _opened(lanes, link, forbidden)
                    if not opens:
                        lanes.onward[link[0]][link[2]].add((link[1], link[3]))
                        mends[link] = way
                        break
                    ban = ban or opens
                else:
                    if ban:
                        shut[way] = ban
            if len(mends) == known:
                break
    return mends


def _give_way_at_zippers(net: Net, room_m: float) -> list[str]:
    """Make the zipper nodes that hold cars for good (``zippers_without_room``) ordinary merges; returns them."""
    lanes = Lanes(Roads(net.root))
    zippers = zippers_without_room(net, lanes, room_m)
    if zippers:
        patch = ET.Element("nodes")
        for node in zippers:
            ET.SubElement(patch, "node", id=node, type="priority")
        tree = net.convert(patch=patch, patch_option="--node-files")
        if tree is None or _links_of(Roads(tree.getroot())) != _links_of(lanes.roads):
            return []
        net.take(tree)
    return zippers


def _map_of(net: Net, osm_file: Path) -> StreetMap | None:
    """The map, if it has a restriction that runs over a road; without one nothing here asks it."""
    streets = StreetMap(Path(osm_file), net.root, Roads(net.root))
    return streets if any(len(ban.ways) > 1 for bans in streets.bans.values() for ban in bans) else None


def make_drivable(net: Net, osm_file: Path | None = None, *, room_m: float = ROOM_M) -> dict[str, Any]:
    """Add the links that the ways of the network need. ``no_effect``: nothing to mend, or nothing that can be. ``blocked``: the map could
    not be read, and nothing is done. Without a map no way is known to be forbidden.

    ``impossible`` counts the ways that no lane could drive at all, ``no_room`` those that need a lane change on a road too short for
    it. ``links`` are new ones, each with the way it is for; ``not_offered`` names the ways that are left, ``forbidden_by`` the restriction
    that keeps one from a link, and ``links_refused`` the links that netconvert did not make as they were asked for.
    """
    def count() -> tuple[Lanes, list[Way], list[Way]]:
        lanes = Lanes(Roads(net.root))
        impossible = lanes.failing(0.0)
        return lanes, impossible, sorted(set(lanes.failing(room_m)) - set(impossible))

    lanes, impossible, no_room = count()
    report: dict[str, Any] = {"impossible": {"before": len(impossible)}, "no_room": {"before": len(no_room)}}
    try:
        forbidden = Forbidden(_map_of(net, osm_file) if osm_file and (impossible or no_room) else None)
    except (OSError, EOFError, ET.ParseError) as error:
        return {"status": "blocked", "reason": "the_map_could_not_be_read", "error": str(error)[-800:], "room_m": room_m, **report}
    refused: set[Link] = set()
    shut: dict[Way, str] = {}
    mends: dict[Link, Way] = {}
    for _try in range(ROUNDS):
        new = _links_needed(lanes, room_m, forbidden, refused, shut)
        if not new:
            break
        left_out = _write(net, set(new))
        refused |= left_out
        mends.update((link, way) for link, way in new.items() if link not in left_out)
        lanes = Lanes(Roads(net.root))
    zippers = _give_way_at_zippers(net, room_m)
    lanes, impossible, no_room = count()
    report["impossible"]["after"], report["no_room"]["after"] = len(impossible), len(no_room)
    left = [{"way": list(way), "fault": fault, "forbidden_by": shut.get(way) or forbidden.by(way)}
            for fault, ways in (("no lane leads there", impossible), ("no room for the lane change", no_room)) for way in ways]
    links = [{"from": a, "from_lane": i, "to": b, "to_lane": j, "way": list(way)} for (a, i, b, j), way in sorted(mends.items())]
    return {"status": "measured" if mends or zippers else "no_effect", "room_m": room_m, "map_read": bool(osm_file), **report,
            "links_new": len(links), "links": links[:EXAMPLES], "links_refused_count": len(refused),
            "links_refused": sorted(map(list, refused))[:EXAMPLES], "zippers_to_merges": zippers[:EXAMPLES],
            "not_offered_count": len(left), "not_offered": left[:EXAMPLES]}
