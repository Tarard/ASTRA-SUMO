"""Lanes begin in time before a light, and right at the junction behind one.

The map cuts a road where its lanes change, and a mapper cuts it where the arrow is painted or where the next node happens to be. So a
turning lane begins 10 or 20 m before its light and holds one car or two. The city of Hamburg has the lines of its own lanes: at
271 pairs of lanes that wait at one light the second begins 51 m before the stop line in the middle, at three in four more than
35 m, and at 7 less than 15 m. A lane that begins just before the light is also taken for a part of the junction when short pieces are
joined (``places``), and the stop line loses it.

- **Before a light** a lane that begins less than ``POCKET_M`` before the stop line begins there, or as far back as half of the
  road before it allows: behind that lies the next place where roads meet. It begins on the same side and is reached from the same lanes.
- **A road that gets narrower just before a light** gets narrower as far before it, when its narrow part has room for less than two
  cars. A join would take such a piece for a part of the junction, and the stop line would get the lanes of the wide road. Whether the
  piece lies before the stop line or behind it says the map (``map_lights``): behind the stop line end the lanes that have turned off, and
  there the wide road is right. Without the map, or without a signal node on the narrow part, nothing is done. In Hamburg, Zurich and
  Ingolstadt (January 2027) 15 roads get narrower less than 35 m before a light, nine of them with so little room. At four the map has
  the stop line on the narrow part; three are changed, at the fourth the road behind is too short.
- **Behind a junction** the first ``EXIT_M`` of a road are like the road that follows: its number of lanes, its speed, its lane-change lines.
  On these metres a car can neither use another lane nor change into it. Where the first metres had a lane more, the cars of that
  lane drive into the lane beside it.

Only plain road is changed: nodes that one road enters and one road leaves, without a light. No road, no turn and no light is new or
gone. A place where that would not hold stays as it was and is named in the report.

The step stands before ``merge_roads``, while the roads are still in their pieces. Pieces that fall into the longer lane take its lanes,
and the node where the lane begins is moved along the road for the rest.
"""
from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any, NamedTuple

import shapely
from shapely.ops import substring

from .map_lights import MapLights
from .model import CAR_M, EXAMPLES, Net, Point, Roads, heading_change, line_of, set_line, take_out

# Three in four of the second lanes at Hamburg's lights begin further from the stop line than this (271 pairs, the city's lane lines).
POCKET_M = 35.0
# Two cars: what a road is over less than this behind a junction matters to no driver (Hamburg: 7 of 271 lanes are this short).
EXIT_M = 15.0
# A node is not moved for less, and no piece is left shorter than this.
LEAST_M = 2.0
MENDED_M = 5.0  # of a piece that gets room for two cars when its beginning is moved back (room.MOST_M for the other 10 m)
STRAIGHT_DEG = 45.0
TRIES = 4
_LOOK_M = 200.0


class Change(NamedTuple):
    """What is done at one place: ``pieces`` (in the order from ``model``) take the lanes of ``model``, then the node between the last
    of them and ``along`` moves ``metres`` along ``along``."""

    name: str  # the road at the light, or the first piece behind the junction
    kind: str  # "before a light" or "behind a junction"
    model: str
    pieces: tuple[str, ...]
    along: str
    metres: float
    was_m: float
    now_m: float


def _car_lanes(roads: Roads, name: str) -> int:
    return sum("passenger" in lane for lane in roads.lanes[name])


def _metres(roads: Roads, name: str) -> float:
    """Of a road on the map, from node to node: what the surface of a node cuts off comes back when its pieces are one road."""
    return shapely.LineString(line_of(roads, name)).length


def _only_road(roads: Roads, name: str, *, back: bool) -> str | None:
    """The one road that leads into ``name`` (``back``), or that it leads into, when nothing else happens there: no light, no track, no
    other road. The other direction of the same road does not count."""
    node = roads.start(name) if back else roads.end(name)
    if node in roads.lights or node in roads.tracks:
        return None
    into, out = roads.incoming.get(node, ()), roads.outgoing.get(node, ())
    if back:
        before = [other for other in into if roads.start(other) != roads.end(name)]
        on = [other for other in out if not before or roads.end(other) != roads.start(before[0])]
    else:
        on = [other for other in out if roads.end(other) != roads.start(name)]
        before = [other for other in into if not on or roads.start(other) != roads.end(on[0])]
    if len(before) != 1 or len(on) != 1 or on[0] not in roads.ways.get(before[0], {}):
        return None
    return before[0] if back else on[0]


def _plain_road(roads: Roads, name: str, *, back: bool, metres: float) -> list[str]:
    """``name`` and the pieces of the same road before it (``back``) or after it, up to the next place or light, or for some metres."""
    pieces, length = [name], _metres(roads, name)
    while length < metres and (other := _only_road(roads, pieces[-1], back=back)) and other not in pieces:
        pieces.append(other)
        length += _metres(roads, other)
    return pieces


def has_lanes_of_its_own(roads: Roads, name: str) -> bool:
    """Whether a short road in front of a light has more lanes than every road that leads into it, for cars too: its lanes begin there.
    Taken into the junction it would leave the stop line with a lane less. For ``places``, which asks it before it joins a short piece:
    the place where the lanes begin is moved back instead (``room``), along the road that runs straight on to it. Where that cannot
    give the cars room, because the piece is too short or no road runs on, the join is the lesser evil."""
    before = roads.feeders.get(name, set())
    return roads.end(name) in roads.lights and roads.length(name) >= MENDED_M and any(
        heading_change(line_of(roads, other), line_of(roads, name)) < STRAIGHT_DEG for other in before) and all(
        len(roads.lanes[name]) > len(roads.lanes[other]) and _car_lanes(roads, name) > _car_lanes(roads, other) for other in before)


def _lanes_begin(roads: Roads, before: str, piece: str) -> bool:
    """Whether a piece of a road has more lanes than the one before it, for cars too."""
    return len(roads.lanes[piece]) > len(roads.lanes[before]) and _car_lanes(roads, piece) > _car_lanes(roads, before)


def _pockets(roads: Roads, map_lights: MapLights | None) -> tuple[list[Change], list[list[Any]]]:
    """Lanes that begin too late before a light, and roads that get narrower too late before it, and how each last part is lengthened."""
    found, left = [], []
    for name in sorted(roads.edges):
        if roads.end(name) not in roads.lights or not _car_lanes(roads, name):
            continue
        pieces = _plain_road(roads, name, back=True, metres=_LOOK_M)
        begins = next((number for number, (piece, before) in enumerate(zip(pieces, pieces[1:])) if _lanes_begin(roads, before, piece)), None)
        narrows = next((number for number, (piece, before) in enumerate(zip(pieces, pieces[1:])) if _lanes_begin(roads, piece, before)), None)
        if narrows is not None and (begins is None or narrows < begins) and sum(roads.length(piece) for piece in pieces[:narrows + 1]) < EXIT_M:
            if map_lights and map_lights.own_stop_line(roads, name) is not None:
                begins = narrows
        if begins is None:
            continue
        was = sum(_metres(roads, piece) for piece in pieces[:begins + 1])
        behind = sum(_metres(roads, piece) for piece in pieces[begins + 1:])
        if was >= POCKET_M - LEAST_M or behind < EXIT_M:  # so close behind a junction the lane begins at the junction (_exits)
            continue
        more = min(POCKET_M - was, behind / 2)
        rest, taken = more, []
        for piece in pieces[begins + 1:]:
            if _metres(roads, piece) > rest + LEAST_M:
                break
            taken.append(piece)
            rest -= _metres(roads, piece)
        along = pieces[begins + 1 + len(taken)] if begins + 1 + len(taken) < len(pieces) else ""
        if rest < LEAST_M or not along or not _drawn_alike(roads, along, taken[-1] if taken else pieces[begins]):
            rest = 0.0
        # Another lane that begins within a car of the new place begins together with this one.
        further = pieces[begins + 2 + len(taken)] if along and begins + 2 + len(taken) < len(pieces) else ""
        if further and len(roads.lanes[along]) > len(roads.lanes[further]) and _metres(roads, along) - rest < CAR_M:
            taken.append(along)
            along, rest = further, 0.0
        if not taken and not rest:
            left.append([name, round(was, 1), "the road before it is drawn in another way"])
            continue
        now = was + sum(_metres(roads, piece) for piece in taken) + rest
        found.append(Change(name, "before a light", pieces[begins], tuple(taken), along, rest, was, now))
    return found, left


def _drawn_alike(roads: Roads, name: str, other: str) -> bool:
    """Whether the lanes of two pieces lie in the same way beside their lines on the map."""
    return roads.edges[name].get("spreadType", "right") == roads.edges[other].get("spreadType", "right")


def _look(edge: ET.Element) -> list[tuple[str | None, ...]]:
    return [tuple(lane.get(key) for key in ("speed", "changeLeft", "changeRight")) for lane in edge.findall("lane")]


def _exits(roads: Roads) -> tuple[list[Change], list[list[Any]]]:
    """Roads whose first metres behind a junction are not like the rest."""
    found, left = [], []
    for name in sorted(roads.edges):
        node = roads.start(name)
        if not _car_lanes(roads, name) or not roads.incoming.get(node) or _only_road(roads, name, back=True):
            continue
        pieces = _plain_road(roads, name, back=False, metres=EXIT_M)
        number = next((number for number in range(len(pieces) - 1, 0, -1) if len(roads.lanes[pieces[number]]) != len(
            roads.lanes[pieces[number - 1]]) or _look(roads.edges[pieces[number]]) != _look(roads.edges[pieces[number - 1]])), 0)
        if not number:
            continue
        was = sum(_metres(roads, piece) for piece in pieces[:number])
        model = pieces[number]
        if _car_lanes(roads, model) < len(roads.lanes[model]) and _car_lanes(roads, model) < _car_lanes(roads, name):
            left.append([name, round(was, 1), "a lane for others begins there"])
            continue
        found.append(Change(name, "behind a junction", model, tuple(pieces[:number][::-1]), "", 0.0, was, 0.0))
    return found, left


def _onward(roads: Roads, piece: str, other: str) -> dict[int, list[int]]:
    """Which lanes of the next piece every lane leads into. A lane that ends runs into the lane beside it."""
    ways = roads.ways[piece][other]
    leads = {lane: sorted(to for a, to in ways if a == lane) for lane in range(len(roads.lanes[piece]))}
    going = [lane for lane, to in leads.items() if to]
    for lane, to in leads.items():
        if not to:
            beside = min(going, key=lambda known: (abs(known - lane), known))
            leads[lane] = [leads[beside][-1] if lane > beside else leads[beside][0]]
    return leads


def _side_by_side(roads: Roads, name: str, lane: int) -> range:
    """The car lanes around ``lane`` that a car can change between: a bus lane parts them."""
    low = high = lane
    while low > 0 and "passenger" in roads.lanes[name][low - 1]:
        low -= 1
    while high + 1 < len(roads.lanes[name]) and "passenger" in roads.lanes[name][high + 1]:
        high += 1
    return range(low, high + 1)


def _beyond_a_bus_lane(roads: Roads, piece: str, model: str, led: dict[int, list[int]], entering: list[tuple[str, int, int]]) -> list[tuple[str, int, int]]:
    """Links into the first piece behind a junction that are missing when it has the lanes of the road after it: road, lane, to lane.

    On the piece a car could change to a lane that leads on beyond a bus lane. Nobody changes across a bus lane, so such a group of
    lanes needs a link of its own, the one with the fewest lane changes.
    """
    def groups(start: str, lane: int, to: int) -> tuple[str, int, int]:
        return start, _side_by_side(roads, start, lane)[0], _side_by_side(roads, model, to)[0]

    def cars(name: str, lane: int) -> bool:
        return "passenger" in roads.lanes[name][lane]

    reached = {groups(start, lane, to) for start, lane, at in entering for to in led[at] if cars(start, lane) and cars(model, to)}
    missing: dict[tuple[str, int, int], list[tuple[int, str, int, int]]] = defaultdict(list)
    for start, lane, at in entering:
        for beside in _side_by_side(roads, piece, at) if cars(start, lane) and cars(piece, at) else ():
            for to in led[beside]:
                if cars(model, to) and groups(start, lane, to) not in reached:
                    missing[groups(start, lane, to)].append((abs(beside - at), start, lane, to))
    return [min(rows)[1:] for rows in missing.values()]


def _one_lane_each(pairs: set[tuple[int, int]]) -> set[tuple[int, int]]:
    """The lanes of one road that lead into another, without the links that nobody needs: a lane and the lane it leads to that both have
    another link. First go those that lie furthest from straight on. What is left has no two links that cross."""
    left = set(pairs)
    low = min(lane for lane, _to in pairs) - min(to for _lane, to in pairs)
    for lane, to in sorted(pairs, key=lambda pair: (-abs(pair[0] - pair[1] - low), pair)):
        if sum(a == lane for a, _b in left) > 1 and sum(b == to for _a, b in left) > 1:
            left.discard((lane, to))
    return left


class _Links:
    """The links of a net by the roads they join."""

    def __init__(self, root: ET.Element) -> None:
        self.root = root
        self.out: set[ET.Element] = set()
        self.at: dict[str, list[ET.Element]] = defaultdict(list)
        for link in root.findall("connection"):
            self._note(link)

    def _note(self, link: ET.Element) -> None:
        for name in {link.get("from", ""), link.get("to", "")}:
            self.at[name].append(link)

    def of(self, name: str) -> list[ET.Element]:
        return [link for link in self.at[name] if link not in self.out]

    def add(self, link: ET.Element) -> None:
        self.root.append(link)
        self._note(link)


def _take_lanes(roads: Roads, links: _Links, change: Change) -> None:
    """Give the pieces the lanes of the model. Every link into a piece goes on into all lanes that its lane led to further on."""
    model, next_piece = roads.edges[change.model], change.model
    back = change.kind == "before a light"  # the pieces lie before the model in both cases; behind a junction their speed changes too
    led: dict[int, list[int]] = {}
    for piece in change.pieces:
        step = _onward(roads, piece, next_piece)
        led = {lane: sorted({at for to in onward for at in led.get(to, [to])}) for lane, onward in step.items()} if led else step
        edge = roads.edges[piece]
        old = edge.findall("lane")
        for lane in old:
            edge.remove(lane)
        for number, lane in enumerate(model.findall("lane")):
            new = copy.deepcopy(lane)
            new.set("index", str(number))
            new.set("id", f"{piece}_{number}")
            new.set("length", old[0].get("length", "0"))
            if back:
                new.set("speed", old[min(number, len(old) - 1)].get("speed", "0"))
            edge.append(new)
        entering = [(link[0], link[1], link[3]) for link in roads.links if link[2] == piece and link[0] != next_piece]
        first = piece == change.name and not back  # the piece at the junction
        more = _beyond_a_bus_lane(roads, piece, change.model, led, entering) if first else []
        wanted: dict[str, set[tuple[int, int]]] = defaultdict(set)
        for start, lane, at in entering:
            wanted[start] |= {(lane, to) for to in led[at]}
        if first:
            wanted = {start: _one_lane_each(pairs) for start, pairs in wanted.items()}
        for start, lane, to in more:
            wanted[start].add((lane, to))
        kept: set[tuple[str, str, str, str]] = set()
        for link in links.of(piece):
            a, b = link.get("from", ""), link.get("to", "")
            if a == piece and b == next_piece or a.startswith(":"):
                targets: list[tuple[str, str]] = []
            elif b == piece:
                targets = [(str(lane), str(to)) for lane, to in sorted(wanted[a]) if str(lane) == link.get("fromLane")]
            else:  # a turning round at the end of the piece
                targets = [(str(led[int(link.get("fromLane", "0"))][0]), link.get("toLane", "0"))]
            links.out.add(link)
            for start, to in targets:
                if (a, start, b, to) not in kept:
                    kept.add((a, start, b, to))
                    new = copy.deepcopy(link)
                    new.set("fromLane", start)
                    new.set("toLane", to)
                    links.add(new)
        for number in range(len(model.findall("lane"))):
            links.add(ET.Element("connection", {"from": piece, "to": next_piece, "fromLane": str(number), "toLane": str(number)}))
        next_piece = piece


def _move_node(roads: Roads, junctions: dict[str, ET.Element], along: str, metres: float) -> None:
    """Move the node at the end of a piece of a plain road back along it."""
    node = roads.end(along)
    way = shapely.LineString(line_of(roads, along)[::-1])
    part: list[Point] = [(x, y) for x, y in substring(way, 0.0, metres).coords]  # from the node back to its new place
    for name, last in [*((name, True) for name in roads.incoming[node]), *((name, False) for name in roads.outgoing[node])]:
        line = line_of(roads, name)[::-1] if last else line_of(roads, name)
        if name == along or (roads.start(name) == node and roads.end(name) == roads.start(along)):
            whole = shapely.LineString(line)
            line = [(x, y) for x, y in substring(whole, metres, whole.length).coords]
        else:
            line = [*part[:0:-1], *line]
        set_line(roads.edges[name], line[::-1] if last else line)
    junctions[node].set("x", f"{part[-1][0]:.2f}")
    junctions[node].set("y", f"{part[-1][1]:.2f}")


def _apply(net: Net, changes: list[Change]) -> None:
    roads = Roads(net.root)
    links = _Links(net.root)
    junctions = {junction.get("id", ""): junction for junction in net.root.findall("junction")}
    for change in changes:
        _take_lanes(roads, links, change)
        if change.metres:
            _move_node(roads, junctions, change.along, change.metres)
    take_out(net.root, links.out)


def _ways(roads: Roads) -> set[tuple[str, str]]:
    return {(name, other) for name, others in roads.ways.items() for other in others}


def _lanes_cut_off(roads: Roads) -> set[tuple[str, int, str]]:
    """Lanes, by class, that lead nowhere."""
    leads = {(link[0], link[1], name) for link, classes in roads.links.items() for name in classes}
    return {(name, lane, kind) for name, lanes in roads.lanes.items() for lane, classes in enumerate(lanes) for kind in classes
            if kind == "passenger" and (name, lane, kind) not in leads}


def _wrong(before: Roads, after: Roads, changes: list[Change]) -> dict[str, str]:
    """Places whose change did more than it should, with the reason."""
    wrong: dict[str, str] = {}
    of: dict[str, set[str]] = defaultdict(set)
    for change in changes:
        for name in (change.name, change.model, *change.pieces, change.along):
            of[name].add(change.name)
        for name in {other for piece in (change.model, *change.pieces) for node in (before.start(piece), before.end(piece))
                     for other in (*before.incoming.get(node, ()), *before.outgoing.get(node, ()))}:
            of[name].add(change.name)
    for pair in _ways(before) ^ _ways(after):
        wrong |= dict.fromkeys(of[pair[0]] | of[pair[1]], "a way between two roads changed")
    for name, _lane, _kind in _lanes_cut_off(after) - _lanes_cut_off(before):
        wrong = dict.fromkeys(of[name], "a lane would lead nowhere") | wrong
    for change in changes:
        if len(after.lanes.get(change.name, ())) < len(before.lanes[change.name]) and change.kind == "before a light":
            wrong.setdefault(change.name, "the stop line would lose a lane")
    return wrong


def settle_lanes(net: Net, osm_file: Path | None = None) -> dict[str, Any]:
    """Let lanes begin, and roads get narrower, in time before a light, and right at a junction behind it. Status as of every step of
    ``car_network``."""
    roads = Roads(net.root)
    pockets, short = _pockets(roads, MapLights(osm_file, net.root) if osm_file else None)
    exits, others = _exits(roads)
    busy = {name for change in pockets for name in (change.model, *change.pieces, change.along) if name}
    exits = [change for change in exits if not busy & {change.model, *change.pieces}]
    changes, refused = [*pockets, *exits], [*short, *others]
    for _try in range(TRIES):
        if not changes:
            return {"status": "no_effect", "lanes_lengthened": 0, "exits_evened_out": 0, "refused": refused[:EXAMPLES]}
        trial = net.copy()
        _apply(trial, changes)
        tree = trial.convert()
        if tree is None:
            return {"status": "blocked", "reason": "netconvert_could_not_set_the_lanes", "error": trial.error}
        wrong = _wrong(roads, Roads(tree.getroot()), changes)
        if not wrong:
            net.take(tree)
            break
        refused += [[change.name, round(change.was_m, 1), wrong[change.name]] for change in changes if change.name in wrong]
        changes = [change for change in changes if change.name not in wrong]
    else:
        return {"status": "blocked", "reason": "the_places_could_not_be_settled", "refused": refused[:EXAMPLES]}
    done = [change for change in changes if change.kind == "before a light"]
    return {"status": "measured", "lanes_lengthened": len(done), "exits_evened_out": len(changes) - len(done),
            "metres_longer": round(sum(change.now_m - change.was_m for change in done), 1),
            "lanes": [[change.name, round(change.was_m, 1), round(change.now_m, 1)] for change in done][:EXAMPLES],
            "exits": [[change.name, round(change.was_m, 1)] for change in changes if change.kind != "before a light"][:EXAMPLES],
            "refused_places": len(refused), "refused": refused[:EXAMPLES]}
