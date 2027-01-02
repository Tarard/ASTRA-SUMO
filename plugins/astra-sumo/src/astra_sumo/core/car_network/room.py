"""Room for two cars in front of every light.

After the joins a few roads are still too short for two cars between their stop line and the place behind it: a fork whose lanes part
just before the light, the mouth of a side street, or the end of the map. Cars that wait there stand in that place. A place without
a light is moved back along the road that leads into it, by the metres that are missing and at most ``MOST_M``; where a road only parts it
may be all of them, for nobody else drives there. The stop line and the light stay where they are, and no road gets a light or loses one. An
end of the network is moved outwards, where the road goes on in reality.

A place less than one car behind a stop line was joined with it before (``places``).
"""
from __future__ import annotations

import math
from typing import Any

import shapely
from shapely.ops import substring

from .model import CAR_M, EXAMPLES, LANE_WIDTH_M, Net, Point, Roads, heading_change, line_of, points_of, set_line, tell_ends
from .places import GAP_M, only_parts
from .surface import SHARED_M2, ground_of, on_one_level

ROOM_M = GAP_M + 0.1  # netconvert rounds
MOST_M = 10.0  # no place on a road is moved further
ROUNDS = 3
_LOOK_M = 300.0
_BEND = 3.0  # a road whose end is moved bends over this many times as many metres


def _reverse(roads: Roads, name: str) -> str | None:
    """The other direction of a two-way road."""
    return next((other for other in roads.outgoing.get(roads.end(name), ()) if roads.end(other) == roads.start(name) and roads.turns_back(name, other)), None)


def room_behind(roads: Roads, name: str) -> tuple[float, str]:
    """How many metres of road there are behind the end of a road until the next light or the next place where roads meet or part,
    and the piece that begins there."""
    metres = roads.length(name)
    while metres < _LOOK_M and roads.start(name) not in roads.lights:
        before = [other for other in roads.incoming.get(roads.start(name), ()) if roads.start(other) != roads.end(name)]
        onward = [other for other in roads.outgoing.get(roads.start(name), ()) if not before or roads.end(other) != roads.start(before[0])]
        if len(before) != 1 or len(onward) != 1:
            break
        name = before[0]
        metres += roads.length(name)
    return metres, name


def _ahead(line: list[Point], metres: float) -> Point:
    """The point this many metres in front of the beginning of a line, straight on."""
    (x, y), (u, v) = line[:2]
    part = metres / (math.dist((x, y), (u, v)) or 1.0)
    return x - part * (u - x), y - part * (v - y)


def _bent(line: list[Point], by: Point) -> list[Point]:
    """A line whose beginning is moved; it goes back to its old way over a few metres."""
    whole = shapely.LineString(line)
    over = min(_BEND * math.hypot(*by) + 1.0, whole.length / 2)
    return [(line[0][0] + by[0], line[0][1] + by[1]), *((x, y) for x, y in substring(whole, over, whole.length).coords)]


def _move_back(roads: Roads, piece: str, before: str | None, metres: float) -> None:
    """Move the place at the beginning of ``piece`` back along the road ``before`` that leads into it."""
    place = roads.start(piece)
    back, before_back = _reverse(roads, piece), _reverse(roads, before) if before else None
    line = line_of(roads, before)[::-1] if before else []
    to = _ahead(line_of(roads, piece), metres)
    by = (to[0] - line_of(roads, piece)[0][0], to[1] - line_of(roads, piece)[0][1])
    if before:  # along the road before, which may bend
        way = shapely.LineString(line)
        by = tuple(a - b for a, b in zip(way.interpolate(metres).coords[0], line[0]))  # type: ignore[assignment]
    for name, last in [*((name, True) for name in roads.incoming[place]), *((name, False) for name in roads.outgoing[place])]:
        old = line_of(roads, name)[::-1] if last else line_of(roads, name)
        if name in (before, before_back):
            whole = shapely.LineString(old)
            new = [(x, y) for x, y in substring(whole, metres, whole.length).coords]
        elif name in (piece, back):
            new = [(old[0][0] + by[0], old[0][1] + by[1]), *old] if before else [_ahead(old, metres), *old]
        else:
            new = _bent(old, by)
        set_line(roads.edges[name], new[::-1] if last else new)
    _shift(roads, place, by)


class _Free:
    """Whether an end of the network can be moved out without coming to lie on another road."""

    def __init__(self, roads: Roads) -> None:
        self.roads, self.names = roads, list(roads.edges)
        self.grounds = [ground_of(edge) for edge in roads.edges.values()]
        self.tree = shapely.STRtree(self.grounds)

    def __call__(self, place: str, metres: float) -> bool:
        into = self.roads.incoming.get(place, ())
        own = {*into, *self.roads.outgoing.get(place, ())}
        for name in own:
            for lane in self.roads.edges[name].findall("lane"):
                line = points_of(lane.get("shape", ""))[::-1 if name in into else 1]
                strip = shapely.LineString([line[0], _ahead(line, metres)]).buffer(float(lane.get("width") or LANE_WIDTH_M) / 2, cap_style="flat")
                for number in self.tree.query(strip, predicate="intersects"):
                    other, both = self.names[number], strip.intersection(self.grounds[number])
                    if other not in own and both.area > SHARED_M2 and on_one_level(self.roads, name, other, both):
                        return False
        return True


def _ends_to_move(roads: Roads) -> dict[str, float]:
    """Ends of the map and of streets where the road is too short for two cars, with the metres that are missing. Cars come in, go out or
    turn round there, and there is no other road on the ground in front of it."""
    found = {}
    for place in sorted(roads.incoming.keys() | roads.outgoing.keys()):
        names = [*roads.incoming.get(place, ()), *roads.outgoing.get(place, ())]
        missing = ROOM_M - min(roads.length(name) for name in names)
        if missing > 0.1 and len(roads.neighbours(place)) == 1 and place not in roads.lights | roads.tracks and not any(
                roads.ways.get(name) for name in roads.incoming.get(place, ())):
            found[place] = missing
    free = _Free(roads) if found else None
    return {place: metres for place, metres in found.items() if free and free(place, metres)}


def _move_out(roads: Roads, place: str, metres: float) -> None:
    """Move an end of the map or of a street straight on, away from its road."""
    by = None
    for name, last in [*((name, True) for name in roads.incoming.get(place, ())), *((name, False) for name in roads.outgoing.get(place, ()))]:
        line = line_of(roads, name)[::-1] if last else line_of(roads, name)
        to = _ahead(line, metres)
        by = by or (to[0] - line[0][0], to[1] - line[0][1])
        set_line(roads.edges[name], [to, *line][::-1] if last else [to, *line])
    _shift(roads, place, by or (0.0, 0.0))


def _shift(roads: Roads, place: str, by: Point) -> None:
    for junction in roads.junctions:
        if junction.get("id") == place:
            x, y = roads.place[place]
            junction.set("x", f"{x + by[0]:.2f}")
            junction.set("y", f"{y + by[1]:.2f}")


def _plan(roads: Roads) -> tuple[dict[str, tuple[float, str, str | None]], list[list[Any]]]:
    """Which places have to move: metres, the piece that begins there, the road before it. And the roads that stay short, with the reason."""
    moves: dict[str, tuple[float, str, str | None]] = {}
    left: list[list[Any]] = []
    free: _Free | None = None
    for name in sorted(roads.edges):
        if roads.end(name) not in roads.lights or not any("passenger" in lane for lane in roads.lanes[name]):
            continue
        room, piece = room_behind(roads, name)
        missing, place = ROOM_M - room, roads.start(piece)
        if missing <= 0.1:
            continue
        found: dict[str, tuple[float, str, str | None]] = {}
        reason = ""
        while not reason:
            into = [other for other in roads.incoming.get(place, ()) if other != _reverse(roads, piece)]
            before = min(into, key=lambda other: heading_change(line_of(roads, other), line_of(roads, piece)), default=None)
            if before is None:  # an end of the network
                free = free or _Free(roads)
                if not free(place, missing):
                    reason = "another road lies in front of the end of the network"
                    continue
                found[place] = missing, piece, None
                break
            if place in roads.lights:
                reason = "another light"
            elif place in roads.tracks or any(place in ring for ring in roads.rings):
                reason = "a roundabout or a railway crossing"
            elif piece not in roads.ways.get(before, {}) or heading_change(line_of(roads, before), line_of(roads, piece)) > 45.0:
                reason = "no road runs straight on to it"
            elif missing > (ROOM_M if only_parts(roads, place) else MOST_M):
                reason = "too much is missing"
            elif _in_need(roads, before, missing):
                reason = "the other direction of the road before would be short"
            else:
                found[place] = missing, piece, before
                if roads.length(before) - missing >= CAR_M:
                    break
                if room_behind(roads, before)[1] == before:
                    reason = "the road before is too short"
                piece, place = before, roads.start(before)  # a lane begins there: that place moves, too
        if reason:
            left.append([name, round(room, 1), reason])
        else:
            for at, move in reversed(found.items()):  # the place further back first
                moves[at] = max(move, moves.get(at, (0.0, "", None)), key=lambda known: known[0])
    return moves, left


def _shorter_before_a_light(before: Roads, after: Roads) -> set[str]:
    """The places behind stop lines that had room for two cars, or less, and have half a metre less of it now."""
    places = set()
    for name in before.edges:
        if before.end(name) in before.lights and name in after.edges and any("passenger" in lane for lane in before.lanes[name]):
            was, piece = room_behind(before, name)
            if room_behind(after, name)[0] < min(was, ROOM_M) - 0.5:
                places |= {before.start(name), before.end(name), before.start(piece)}
    return places


def _move_places(net: Net, refused: set[str]) -> dict[str, Any]:
    """Move all places that have to move but those that are ``refused``."""
    moved: dict[str, float] = {}
    ends: set[str] = set()
    left: list[list[Any]] = []
    for _round in range(ROUNDS):  # along a bend a place has to go a little further
        roads = Roads(net.root)
        moves, left = _plan(roads)
        outward = {place: metres for place, metres in _ends_to_move(roads).items() if place not in moves.keys() | refused}
        moves = {place: move for place, move in moves.items() if place not in refused}
        if not moves and not outward:
            break
        trial = net.copy()
        told = Roads(trial.root)
        tell_ends(told, sorted(moves.keys() | outward.keys()))
        trial.keep_ends()
        for metres, piece, before in moves.values():
            _move_back(told, piece, before, metres)
        for place, metres in outward.items():
            _move_out(told, place, metres)
        tree = trial.convert()
        if tree is None:
            return {"status": "blocked", "reason": "netconvert_could_not_move_the_places", "error": trial.error}
        now = Roads(tree.getroot()).links
        if now != roads.links:
            return {"status": "blocked", "reason": "a_link_between_two_roads_changed", "examples": sorted(now.keys() ^ roads.links.keys())[:EXAMPLES]}
        net.take(tree)
        ends |= {place for place, move in moves.items() if move[2] is None} | outward.keys()
        for place, metres in [*((place, move[0]) for place, move in moves.items()), *outward.items()]:
            moved[place] = moved.get(place, 0.0) + metres
    return {"status": "measured" if moved else "no_effect", "moved": moved, "ends": ends, "left": left}


def give_room(net: Net) -> dict[str, Any]:
    """Move places without a light back until two cars have room between them and the next stop line. A place stays where it is when a
    light, this one or another, would have less room in the end."""
    before, refused = Roads(net.root), set()
    while True:
        trial = net.copy()
        result = _move_places(trial, refused)
        if result["status"] == "blocked":
            return result
        wrong = _shorter_before_a_light(before, Roads(trial.root)) & result["moved"].keys()
        if not wrong:
            break
        refused |= wrong
    if result["moved"]:
        net.take(trial.tree)
    moved, ends = result["moved"], result["ends"]
    left = [*result["left"], *([place, "a light would have less room"] for place in sorted(refused))]
    return {"status": result["status"], "places_moved": len(moved.keys() - ends), "ends_of_the_network_moved": len(ends),
            "furthest_m": round(max((metres for place, metres in moved.items() if place not in ends), default=0.0), 1), "left": left[:EXAMPLES]}


def _in_need(roads: Roads, before: str, metres: float) -> bool:
    """Whether the other direction of the road before would be left without room in front of a light of its own."""
    other = _reverse(roads, before)
    return bool(other and roads.end(other) in roads.lights and room_behind(roads, other)[0] - metres < ROOM_M)
