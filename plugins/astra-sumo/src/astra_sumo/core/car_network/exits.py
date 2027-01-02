"""An exit begins with as many lanes as one approach leads into it.

Behind a junction the map often has the number of lanes that the street has further on. Two lanes of an approach then lead into the same
lane of the exit (``turns``: every lane leads on), and in SUMO the cars of both merge inside the junction, from standstill: a green lets
through half of what it does on the street. On the street nobody merges there. Hamburg's own lane table has 212 approaches with two or
more lanes into one exit, and at 209 they enter as many lanes of it. Where the map itself shows the narrowing behind a light (27 places in
Hamburg, Zurich and Ingolstadt, January 2027), it lies 36 m behind the junction at one place in four, 56 m in the middle and 110 m at three
in four. This step comes after ``turns``, when every lane leads where the map says, and before ``drivable``, which follows every way lane by
lane, and the steps that draw.

**Which lanes count** (``_lanes_for``). Those on which an arrow is painted that can mean the exit, also when it names another road as well: in
Hamburg's table such a lane has a lane of its own behind the junction at 73 of 74 approaches. A lane that is painted for something else, and
leads into the exit only because its own road is closed to cars or is not in the network, is no lane of the exit. Without arrows the lanes
count where the approach has no other way on; where it has, nobody knows how many of them are for this one, and the exit is named in the
report (``not_known``).

**What the exit gets.** The missing lanes lie beside its outermost car lane on the side of the kerb; a bus lane at the kerb stays outside. They
last for ``WIDE_M``, and there the road is cut: what follows keeps its name and its lanes, the first part is a new road (``begin_of``). A road
in two directions is cut in both, as everywhere where its lanes change. Where a shorter exit goes on in one road it gets the lanes up to
there: a narrow piece between two wide ones is rare on the map (18 places, one in four shorter than 42 m). No part is shorter than two cars.
An exit stays as it is where cars stand soon behind the end of the lanes, at a second light or because the road gets narrower there anyway
(``QUEUE_M``): their queue reaches back to where the lanes end, they start from there in one file, and fewer get through than before.

**Who enters where.** The lanes of an approach one by one in their order; a turn from the side of the kerb keeps to the kerb, all others keep the
lanes that go on. Where the added lanes end, the cars let each other in by turns (``zipper``), as at every lane drop (``lane_joins``).

**From where they see each other** (``seen_from``). In SUMO the cars on two lanes that meet in a zipper make room for each other from 100 m before it
on. Less than 100 m behind a light that is before its stop line: they start in one file, and the second lane is worth nothing. Drivers are
told to go on side by side and to let each other in where the lanes end: from as far before it as a car needs to stop there, 40 m at 50 km/h.
Cars through one green of 20 s (SUMO 1.27.1, two full lanes, 50 km/h): 8.0 into one lane, 8.8 with 50 m of two lanes and the sight of SUMO, 14.8
with 40 m, 19.9 with two lanes all along. This holds for the zippers that the map has behind a light as well (17 in the three cities), and they
get the same. A node is a zipper as a whole: where cars turn round at the end of the lanes, those they meet let them in, too (``let_in_as_well``).

**What it brings.** Eight exits of Hamburg and Zurich in the networks with their lights, the roads into them full: 8 % more cars an hour, and 21 %
more when only the crowded approach is full. The cars that merged inside the junctions ran into each other 150 times in this test, now once. (They
saw each other from 20 m on there. From 40 m on, two of the exits let through as many cars within 2 %; with the 100 m of SUMO 9 to 29 % fewer.)

Every exit is accepted by itself: the same ways between the roads for every class of vehicles, the same lights, no other road at the
junction shorter, and no other road on the ground of the new lanes that cannot be moved aside (``surface``). One that fails stays as it was
and is named with the reason.
"""
from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

import shapely
from shapely.ops import substring

from .model import EXAMPLES, LANE_WIDTH_M, Net, Roads, direction_of, line_of, moved_right, other_direction, points_of, set_line, take_out, tell_ends
from .pockets import EXIT_M, _Links, _only_road
from .street_map import CAR, StreetMap
from .surface import keep_roads_apart, shared_ground
from .turns import _can_mean, _is_fork

WIDE_M = 50.0  # the middle of the 27 places is 56 m; 20 m bring 11 cars through a green of 20 s, 35 m 13, 50 m 16 and 110 m 20
LEAST_M = EXIT_M  # of the wide part, and of what follows: two cars
# Of road before the place where cars stand. 9.9 cars get through a light with one lane and 20 s of green, behind one with two lanes and 30 s; 8.3
# when the two lanes end 30 m before it, 9.3 when 55 m, 9.9 when 80 m. At three exits of Hamburg with 19 m, 4 to 9 % fewer got through with the lanes.
QUEUE_M = 50.0
_GROUND_M = 8.0  # of road where lanes begin or end: as much as netconvert takes for it
_KERB_DEG = 30.0  # an approach that turns by more comes from the side of the kerb, or from the other side (turns)
# The way to stop for a car at the zipper: a second of thinking, braking as SUMO's cars do, and a car. The later they see each other the more cars get
# through a green, but below this way some have to brake harder. 50 km/h, seen from 20 / 30 / 40 / 45 / 100 m: 16.1 / 15.3 / 14.8 / 14.0 / 8.8 cars in
# 20 s of green; of 1,000 cars an hour in a steady flow 10 / 5 / 1 / 0.2 / 0 % brake harder than 4.5 m/s2, up to 8.6 / 6.8 / 6.2 / 5.4; and 1,675 /
# 1,678 / 1,716 / 1,728 / 1,598 cars an hour get through at most. 30 km/h: 15.1 / 14.1 / 12.8 / 12.1 cars in the green, 0.5 / 0 / 0 / 0 % brake harder.
_THINK_S, _BRAKE_MPS2, _CAR_M = 1.0, 4.5, 5.0
_FAR_M = 100.0  # where SUMO lets them see each other
_SHORTER_M = 1.0


class _Exit(NamedTuple):
    """A road behind a light that gets lanes. ``wide_m``: over how many metres, or 0.0: all of it, up to the road it goes on in."""

    name: str
    approach: str
    lanes: int  # for cars, as many as it gets
    more: int
    wide_m: float
    onward: str


def begin_of(name: str, begins: Mapping[str, str]) -> str:
    """The name of the first part of a road that is cut: what stands before the ``#`` stays the way of the map. ``begins``: the roads that were
    cut before; a road can be cut once for each direction."""
    new = f"{name}{'.' if '#' in name else '#'}begin"
    return new if name not in begins else f"{new}.{sum(part.startswith(new) for part in begins.values()) + 1}"


def seen_from(speed: float, metres: float) -> float:
    """From how far before a zipper the cars on its lanes see each other, at this speed in m/s and so many metres behind a light: never from before the
    junction, where they would start in one file. On an exit of 23 m that is 12.2 cars in 20 s of green instead of 9.5, and 9 % brake harder."""
    return min(_THINK_S * speed + speed ** 2 / (2 * _BRAKE_MPS2) + _CAR_M, metres - _CAR_M)


def _cars(roads: Roads, name: str) -> list[int]:
    return [lane for lane, kinds in enumerate(roads.lanes[name]) if CAR in kinds]


def _leading(roads: Roads, approach: str) -> dict[str, set[int]]:
    """The roads that cars go on in from an approach, with its lanes that lead there. Turning back does not count."""
    found = {other: {lane for lane, to in pairs if CAR in roads.links[approach, lane, other, to]} for other, pairs in roads.ways.get(approach, {}).items()}
    return {other: lanes for other, lanes in found.items() if lanes}


def _lanes_for(roads: Roads, streets: StreetMap | None, approach: str, name: str) -> set[int] | None:
    """The lanes of an approach that are meant for an exit. None: nobody knows."""
    ways, cars = _leading(roads, approach), _cars(roads, approach)
    arrows = streets.arrows(approach, len(cars)) if streets else []
    if not any(arrows):
        return ways[name] if len(ways) == 1 else None
    from_the_left = sorted(cars, reverse=not roads.left_hand)
    fork, straight = _is_fork([streets.bend(approach, other) for other in ways]), any("through" in its for its in arrows)
    return {lane for lane, its in zip(from_the_left, arrows) if lane in ways[name] and any(
        _can_mean(arrow, streets.bend(approach, name), straight, fork) for arrow in its or ["through"])}


def _stand_at_the_end(roads: Roads, name: str) -> bool:
    """Whether cars stand at the end of a road: a light, or its lanes lead into fewer."""
    lanes = set(_cars(roads, name))
    into = {link[2:] for link, kinds in roads.links.items() if link[0] == name and CAR in kinds and not roads.turns_back(name, link[2])}
    return roads.end(name) in roads.lights or 0 < len(into) < len(lanes)


def _form(roads: Roads, name: str, lanes: int) -> tuple[float, str, str]:
    """Over how many metres an exit gets ``lanes`` for cars, or 0.0 and the road up to which it gets them; or why neither can be."""
    metres, onward, room = roads.length(name), _only_road(roads, name, back=False), LEAST_M + _GROUND_M / 2
    onward = onward if onward in _leading(roads, name) else ""
    wide, narrow = min(WIDE_M, metres - room), name
    if wide < WIDE_M and onward and metres >= LEAST_M:
        wide, narrow = 0.0, onward
    elif wide < room:
        return 0.0, "", f"only {metres:.0f} m long"
    elif (back := other_direction(roads, name)) is not None:
        line, its = (shapely.LineString(points_of(roads.edges[road].findall("lane")[0].get("shape", ""))) for road in (name, back))
        if not room <= its.project(line.interpolate(wide)) <= its.length - room:
            return 0.0, "", "the other direction would get a part that is too short"
    rest = metres - wide if wide else roads.length(narrow)
    if rest < QUEUE_M and len(_cars(roads, narrow)) < lanes and _stand_at_the_end(roads, narrow):
        return 0.0, "", f"cars stand at the end of it, {rest:.0f} m behind the place where the lanes would end"
    return wide, "" if wide else onward, ""


def _plan(roads: Roads, streets: StreetMap | None) -> tuple[list[_Exit], list[list[Any]], list[list[Any]]]:
    """The exits with too few lanes; those that stay as they are, with the reason; and those where nobody knows which lanes are for them."""
    found, left, unknown = [], [], []
    for name in sorted(name for name in roads.edges if roads.start(name) in roads.lights):
        have = len(_cars(roads, name))
        crowded = {approach: lanes for approach in roads.feeders.get(name, ()) if len(lanes := _leading(roads, approach).get(name, set())) > have > 0}
        meant = {approach: _lanes_for(roads, streets, approach, name) for approach in sorted(crowded)}
        unknown += [[approach, name, len(crowded[approach]), have] for approach, lanes in meant.items() if lanes is None]
        need, approach = max(((len(lanes or ()), approach) for approach, lanes in meant.items()), default=(0, ""))
        if need <= have:
            continue
        if any({roads.start(name), roads.end(name)} <= ring for ring in roads.rings):
            left.append([approach, name, need, have, "a roundabout"])
        else:
            wide_m, onward, reason = _form(roads, name, need)
            if reason:
                left.append([approach, name, need, have, reason])
            else:
                found.append(_Exit(name, approach, need, need - have, wide_m, onward))
    return found, left, unknown


def _to_the_right(roads: Roads, approach: str, name: str) -> float:
    """Degrees from the end of one road to the beginning of another, to the right."""
    return (direction_of(line_of(roads, approach), True) + 180.0 - direction_of(line_of(roads, name), False) + 180.0) % 360.0 - 180.0


def _lanes_entered(roads: Roads, exit: _Exit, first: int) -> dict[tuple[str, int, int], int]:
    """For every link into an exit (road, lane, lane entered) the lane it enters when there are more, added outside lane ``first``."""
    cars = [*range(first, first + exit.more), *(lane + exit.more for lane in _cars(roads, exit.name))]  # from the kerb
    entered: dict[tuple[str, int, int], int] = {}
    pairs: dict[str, set[tuple[int, int]]] = defaultdict(set)
    for (start, lane, end, to), kinds in roads.links.items():
        if end == exit.name:
            entered[start, lane, to] = to + exit.more * (to >= first)
            if CAR in kinds and not roads.turns_back(start, end):
                pairs[start].add((lane, to))
    for start, its in pairs.items():
        lanes, before = sorted({lane for lane, _to in its}), {to for _lane, to in its}
        turn = _to_the_right(roads, start, exit.name) * (-1.0 if roads.left_hand else 1.0)  # to the side of the kerb
        if len(before) > len(lanes) or (len(before) == len(lanes) and turn <= _KERB_DEG):
            continue  # each has a lane of its own, and it goes on
        inwards = max(0, len(cars) - len(lanes)) if turn < -_KERB_DEG else 0  # who comes from the other side keeps to the inner lanes
        for lane, to in its:
            entered[start, lane, to] = cars[min(inwards + lanes.index(lane), len(cars) - 1)]
    return entered


def _links_onward(roads: Roads, exit: _Exit, first: int, following: str, pairs: Iterable[tuple[int, int]]) -> set[tuple[int, int]]:
    """The links of an exit with its new lanes into the road it goes on in. ``pairs``: those it had, lane and lane entered. One by one where that
    road has lanes enough; else the added lanes end and lead where the outermost car lane leads."""
    mine = [*range(first, first + exit.more), *(lane + exit.more for lane in _cars(roads, exit.name))]
    there, for_cars = _cars(roads, following), {(lane, to) for lane, to in pairs if CAR in roads.lanes[exit.name][lane] & roads.lanes[following][to]}
    links = {(lane + exit.more * (lane >= first), to) for lane, to in pairs}
    spare = len(there) - len(mine)
    if spare < 0:
        beside = min((lane, to) for lane, to in for_cars)[1]
        return links | {(lane, beside) for lane in mine[:exit.more]}
    links -= {(lane + exit.more, to) for lane, to in for_cars}
    inside = spare and sum(lane == mine[-1] - exit.more for lane, _to in for_cars) > 1  # further lanes begin on the inner side
    links |= {(lane, there[number if inside else number + spare]) for number, lane in enumerate(mine)}
    return links | ({(mine[-1], to) for to in there[len(mine):]} if inside else {(mine[0], to) for to in there[:spare]})


def _add_lanes(edge: ET.Element, first: int, more: int) -> None:
    """Put ``more`` lanes like lane ``first`` outside it."""
    lane = edge.findall("lane")[first]
    at = list(edge).index(lane)
    for _number in range(more):
        edge.insert(at, copy.deepcopy(lane))
    for number, lane in enumerate(edge.findall("lane")):
        lane.set("index", str(number))
        lane.set("id", f"{edge.get('id')}_{number}")


def _cut(net: Net, roads: Roads, links: _Links, name: str, metres: float, node: str) -> ET.Element:
    """Cut a road at a new node, ``metres`` behind its beginning. What lies before it is a new road, and the links into the road lead into that
    one; what lies behind keeps the name."""
    edge, line, new = roads.edges[name], shapely.LineString(line_of(roads, name)), begin_of(name, net.begins)
    first = copy.deepcopy(edge)
    first.set("id", new)
    first.set("to", node)
    edge.set("from", node)
    for number, lane in enumerate(first.findall("lane")):
        lane.set("id", f"{new}_{number}")
    set_line(first, [(x, y) for x, y in substring(line, 0.0, metres - _GROUND_M / 2).coords])
    set_line(edge, [(x, y) for x, y in substring(line, metres + _GROUND_M / 2, line.length).coords])
    net.root.insert(list(net.root).index(edge), first)
    for link in links.of(name):
        if link.get("to") == name:
            link.set("to", new)
            links.at[new].append(link)
    if name in net.begins:
        net.begins[new] = net.begins[name]
    net.begins[name] = new
    return first


def _open(net: Net, roads: Roads, links: _Links, exit: _Exit) -> None:
    """Give an exit its lanes. ``roads`` belongs to the network that is changed; its ends are told."""
    name, first, back = exit.name, _cars(roads, exit.name)[0], other_direction(roads, exit.name)
    entered, edge, node, following = _lanes_entered(roads, exit, first), roads.edges[name], roads.end(name), exit.onward
    pairs = {(lane, lane) for lane in range(len(roads.lanes[name]))} if exit.wide_m else set(roads.ways[name][following])
    if exit.wide_m:
        node, following = begin_of(name, net.begins), name
        place = shapely.LineString(line_of(roads, name)).interpolate(exit.wide_m)
        junction = ET.Element("junction", {"id": node, "type": "priority", "x": f"{place.x:.2f}", "y": f"{place.y:.2f}", "incLanes": "", "intLanes": "", "shape": ""})
        net.root.insert(list(net.root).index(roads.junctions[0]), junction)
        roads.junctions.append(junction)
        edge = _cut(net, roads, links, name, exit.wide_m, node)
        if back is not None:  # a road in two directions is cut in both
            before = _cut(net, roads, links, back, shapely.LineString(line_of(roads, back)).project(place), node).get("id", "")
            for lane in range(len(roads.lanes[back])):
                links.add(_link(before, lane, back, lane))
    onward = _links_onward(roads, exit, first, following, pairs)
    for link in links.of(edge.get("id", "")):
        start, lane, to = link.get("from", ""), int(link.get("fromLane", "0")), int(link.get("toLane", "0"))
        if start.startswith(":") or (start == edge.get("id") and link.get("to") == following):
            links.out.add(link)  # netconvert works it out, or it is written below
        elif start == edge.get("id"):  # a turning back at the end
            link.set("fromLane", str(lane + exit.more * (lane >= first)))
        else:
            link.set("toLane", str(entered[start, lane, to]))
            link.attrib.pop("shape", None)
    for lane, to in sorted(onward):
        links.add(_link(edge.get("id", ""), lane, following, to))
    if roads.edges[name].get("spreadType", "right") == "center":  # the line runs in the middle of the lanes: those that go on stay where they are
        aside = exit.more * float(edge.findall("lane")[first].get("width") or LANE_WIDTH_M) / 2
        set_line(edge, moved_right(points_of(edge.get("shape", "")), -aside if roads.left_hand else aside))
    _add_lanes(edge, first, exit.more)
    if len({to for _lane, to in onward}) < len(onward):  # nobody else comes to this node
        next(junction for junction in roads.junctions if junction.get("id") == node).set("type", "zipper")


def _link(start: str, lane: int, end: str, to: int) -> ET.Element:
    return ET.Element("connection", {"from": start, "to": end, "fromLane": str(lane), "toLane": str(to)})


def _see_each_other_late(net: Net) -> list[str]:
    """Let the cars on two lanes that meet in a zipper behind a light see each other late, at the new ones and at those of the map. Returns the
    roads that end in such a zipper."""
    roads, found = Roads(net.root), []
    zippers = {junction.get("id") for junction in roads.junctions if junction.get("type") == "zipper"}
    links: dict[str, list[ET.Element]] = defaultdict(list)
    for link in net.root.findall("connection"):
        if link.get("from") in roads.edges and roads.end(link.get("from", "")) in zippers:
            links[link.get("from", "")].append(link)
    for name, its in sorted(links.items()):
        ends = [(link.get("to"), link.get("toLane")) for link in its]
        before, metres = name, roads.length(name)
        while metres < _FAR_M and roads.start(before) not in roads.lights and (other := _only_road(roads, before, back=True)):
            before, metres = other, metres + roads.length(other)
        if metres < _FAR_M and roads.start(before) in roads.lights and len(set(ends)) < len(ends):
            for link, end in zip(its, ends):
                if ends.count(end) > 1 and "visibility" not in link.attrib:
                    link.set("visibility", f"{seen_from(float(roads.edges[name].findall('lane')[-1].get('speed', '13.89')), metres):.2f}")
                    found.append(name)
    return list(dict.fromkeys(found))


def _let_in_as_well(roads: Roads, exits: list[_Exit]) -> list[list[str]]:
    """Exits whose lanes end at a node where others meet too, and the roads these come from: cars that turn round there and those they meet. For
    netconvert a node is a zipper as a whole, so they let each other in by turns as well, where those that turn round gave way before."""
    found = []
    for exit in exits:
        node, into = roads.end(exit.name), defaultdict(set)
        for start, _lane, end, to in roads.links:
            if roads.end(start) == node:
                into[end, to].add(start)
        if exit.onward and len(_cars(roads, exit.onward)) < exit.lanes:
            found += [[exit.name, other] for other in sorted(set().union(*(roads_in for roads_in in into.values() if len(roads_in) > 1)) - {exit.name})]
    return found


def _whole(net: Net, name: str) -> str:
    """The road that a part was cut from."""
    return next((_whole(net, road) for road, begin in net.begins.items() if begin == name), name)


def _ways(roads: Roads, net: Net) -> tuple[set[tuple[str, str, str]], set[tuple[str, int, str]]]:
    """Who goes on from which road into which, and the lanes that a light stops. The parts of a road count as one."""
    of = {name: _whole(net, name) for name in roads.edges}
    pairs = {link: (of[link[0]], of[link[2]]) for link in roads.links}
    return ({(*pair, kind) for link, pair in pairs.items() if pair[0] != pair[1] for kind in roads.links[link]},
            {(link[0], link[1], pairs[link][1]) for link in roads.lit})


def _wrong(before: Net, after: Net, exits: list[_Exit]) -> dict[str, str]:
    """Exits that came out otherwise than they should, with the reason."""
    was, now = Roads(before.root), Roads(after.root)
    old, new = _ways(was, before), _ways(now, after)
    at: dict[str, set[str]] = defaultdict(set)  # the exits a road has to do with
    for exit in exits:
        for node in (was.start(exit.name), was.end(exit.name)):
            for name in (*was.incoming.get(node, ()), *was.outgoing.get(node, ())):
                at[name].add(exit.name)
    wrong: dict[str, str] = {}
    for start, end, *_kind in (old[0] ^ new[0]) | {(start, end) for start, _lane, end in old[1] ^ new[1]}:
        reason = "a way between two roads changed" if _kind else "a light changed"
        wrong |= dict.fromkeys((at[start] & at[end]) or at[start] | at[end], reason)
    for exit in exits:
        parts = [name for name in (after.begins.get(exit.name), exit.name) if name]
        if len(_cars(now, parts[0])) != exit.lanes:
            wrong[exit.name] = "netconvert gave it other lanes"
        elif min(map(now.length, parts)) < LEAST_M - _SHORTER_M:
            wrong[exit.name] = "a part of it would be too short"
        for name in {name for node in (was.start(exit.name), was.end(exit.name)) for name in (*was.incoming.get(node, ()), *was.outgoing.get(node, ()))}:
            if name not in after.begins and name != exit.name and now.length(name) < was.length(name) - _SHORTER_M:
                wrong.setdefault(exit.name, f"{name} would be shorter")
    return wrong


def _on_another_road(before: Net, after: Net, exits: list[_Exit]) -> dict[str, str]:
    """Exits that would lie on another road with their new lanes also when the roads have been moved aside for them (``surface``)."""
    was, apart = Roads(before.root), after.copy()
    keep_roads_apart(apart)
    now = Roads(apart.root)
    part_of = {part: exit.name for exit in exits for part in (after.begins.get(exit.name), exit.name) if part}
    known = {frozenset(_whole(before, name) for name in row.pair) for row in shared_ground(was)}
    wrong = {}
    for row in shared_ground(now):
        if (mine := [name for name in row.pair if name in part_of]) and frozenset(_whole(after, name) for name in row.pair) not in known:
            wrong |= {part_of[name]: f"{next((name for name in row.pair if name not in part_of), row.pair[0])} lies there" for name in mine}
    return wrong


def _widened(net: Net, exits: list[_Exit]) -> Net | None:
    """The network with these exits opened, or None when netconvert fails."""
    trial = net.copy()
    roads, links = Roads(trial.root), _Links(trial.root)
    tell_ends(roads, sorted({node for exit in exits for node in (roads.start(exit.name), roads.end(exit.name))}))
    trial.keep_ends()
    for exit in exits:
        _open(trial, roads, links, exit)
    take_out(trial.root, links.out)
    tree = trial.convert()
    if tree is None:
        net.error = trial.error
        return None
    trial.take(tree)
    return trial


def widen_exits(net: Net, osm_file: Path | None = None) -> dict[str, Any]:
    """Let every exit behind a light begin with as many lanes as one approach leads into it. Status as of every step of ``car_network``.

    ``examples``: the approach, the exit, its lanes for cars before and now, and over how many metres, or up to which road. ``left``: the same
    with the reason why an exit stayed as it was. ``not_known``: approach, exit, the lanes that lead there and those the exit has.
    ``let_in_as_well``: exits whose lanes end at a node where cars turn round, and the road whose cars let these in by turns now, too."""
    done: list[_Exit] = []
    refused: dict[str, list[Any]] = {}
    while True:
        roads = Roads(net.root)
        wanted, left, unknown = _plan(roads, StreetMap(Path(osm_file), net.root, roads) if osm_file and _on_the_map(net.root) else None)
        refused |= {row[1]: row for row in left}
        wanted = {exit.name: exit for exit in wanted if exit.name not in refused}
        # of the two directions of a road one waits for the next round: it finds the road cut already
        exits = [exit for name, exit in wanted.items() if name <= (other_direction(roads, name) or name) or other_direction(roads, name) not in wanted]
        waiting = len(exits) < len(wanted)
        while exits:
            trial = _widened(net, exits)
            if trial is None:
                return {"status": "blocked", "reason": "netconvert_could_not_open_the_exits", "error": net.error}
            wrong = _wrong(net, trial, exits) or _on_another_road(net, trial, exits)
            if not wrong:
                net.take(trial.tree)
                net.begins = trial.begins
                done += exits
                break
            refused |= {exit.name: [exit.approach, exit.name, exit.lanes, exit.lanes - exit.more, wrong[exit.name]] for exit in exits if exit.name in wrong}
            exits = [exit for exit in exits if exit.name not in wrong]
        if not waiting:
            break
    seen_late = _see_each_other_late(net)
    return {"status": "measured" if done or seen_late else "no_effect", "exits": len(done), "lanes_added": sum(exit.more for exit in done),
            "cut": sum(exit.wide_m > 0.0 for exit in done),
            "examples": [[_whole(net, exit.approach), _whole(net, exit.name), exit.lanes - exit.more, exit.lanes, round(exit.wide_m, 1) or exit.onward]
                         for exit in done][:EXAMPLES],
            "refused": len(refused), "left": list(refused.values())[:EXAMPLES], "not_known": unknown[:EXAMPLES],
            "zippers_seen_late": len(seen_late), "zippers": seen_late[:EXAMPLES],
            "let_in_as_well": _let_in_as_well(Roads(net.root), done)[:EXAMPLES]}


def _on_the_map(root: ET.Element) -> bool:
    location = root.find("location")
    return location is not None and location.get("projParameter", "").startswith("+")
