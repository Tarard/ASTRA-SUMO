"""Roads that leave the box: the next piece of a road beyond the box, and roads whose next piece is missing.

An extract for a box holds the ways that touch the box, each of them whole. A way that crosses the border therefore
ends at a node outside the box, and the way that goes on from there is not in the extract. Where a side street at
that node comes back into the box it is, and netconvert then connects every lane of the road to that side street,
the only way left: on a five-lane street in Madrid all five lanes turned right into one residential lane.
``roads_beyond`` finds the ways that go straight on from such an end, as far as BEYOND_M, so that the road leaves the
network there, and the roads that an extract cuts off this way.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Collection, Iterable, Iterator, Mapping, Sequence

from .osm_lanes import (_CAR_ACCESS, _CLOSED_TO_CARS, STRAIGHT_ON_DEG, _bearing, _lanes_towards, _turn, is_one_way,
                        is_reversed)

# The road classes that go on beyond the box, as a pattern Overpass and Python both read.
BEYOND_M = 100.0
METRES_PER_DEGREE = 111_320.0
CONTINUING_ROADS = "^((motorway|trunk|primary|secondary|tertiary)(_link)?|unclassified|residential|living_street)$"


@dataclass(frozen=True)
class WayEnds:
    """What the search needs of a way: its nodes and the lanes for each direction (0: no cars that way)."""

    way_id: str
    refs: tuple[str, ...]
    forward: int
    backward: int


def way_ends(way_id: str, tags: Mapping[str, str], refs: Sequence[str]) -> WayEnds:
    """A way for the search. A road closed to cars has no lane either way: it neither goes on for them nor is it cut off."""
    lanes = [_lanes_towards(tags, backward) or 1 for backward in (False, True)]
    if is_reversed(tags):
        lanes[0] = 0
    elif is_one_way(tags):
        lanes[1] = 0
    if next((tags[key] for key in _CAR_ACCESS if tags.get(key)), "") in _CLOSED_TO_CARS | {"agricultural", "forestry"}:
        lanes = [0, 0]
    return WayEnds(way_id, tuple(refs), *lanes)


def _at(way: WayEnds, nodes: Collection[str]) -> Iterator[tuple[str, str, int, int]]:
    """The pieces of a way at the given nodes, two at a node inside the way: the node, the one next to it, the lanes that
    arrive at the node on this piece and those that leave on it."""
    for at, node in enumerate(way.refs):
        if node in nodes:
            if at + 1 < len(way.refs):
                yield node, way.refs[at + 1], way.backward, way.forward
            if at:
                yield node, way.refs[at - 1], way.forward, way.backward


def continuing_ways(kept: Iterable[WayEnds], others: Iterable[WayEnds], positions: Mapping[str, tuple[float, ...] | None],
                    inside: Collection[str]) -> tuple[list[str], list[str]]:
    """The ways of ``others`` that go straight on from an end of a ``kept`` way outside the box, and the kept ways that
    are cut off there.

    A way goes on when it bends by ``STRAIGHT_ON_DEG`` or less and cars can drive from one way into the other; the end
    may be a node inside it, for a way need not begin where another ends. A kept
    way is cut off when nothing goes on from an end where its cars arrive while other kept ways leave from there with
    fewer lanes: all its lanes would turn into those. A road that really ends at a cross street has room for its lanes
    there, and an end where nothing leaves is an ordinary exit of the network.
    """
    kept = list(kept)
    ends: dict[str, list[tuple[WayEnds, str, int, int, bool]]] = {
        node: [] for way in kept for node in (way.refs[0], way.refs[-1]) if node not in inside}
    for is_kept, ways in ((True, kept), (False, others)):
        for way in ways:
            for node, beside, arrives, leaves in _at(way, ends):
                ends[node].append((way, beside, arrives, leaves, is_kept))
    continued: set[str] = set()
    cut: set[str] = set()
    for node, rows in ends.items():
        for way, beside, arrives, leaves, is_kept in rows:
            if not is_kept or node not in (way.refs[0], way.refs[-1]):
                continue
            onward = [row for row in rows if row[0] is not way and _straight(positions, beside, node, row[1])]
            continued.update(row[0].way_id for row in onward if not row[4] and (arrives and row[3] or leaves and row[2]))
            room = sum(row[3] for row in rows if row[4] and row[0] is not way)
            if 0 < room < arrives and not any(row[3] for row in onward):
                cut.add(way.way_id)
    return sorted(continued), sorted(cut)


def roads_beyond(kept: Iterable[WayEnds], others: Iterable[WayEnds], positions: Mapping[str, tuple[float, ...] | None],
                 inside: Collection[str]) -> tuple[list[str], list[str]]:
    """``continuing_ways``, and what goes on from there until a road has BEYOND_M of its own outside the box.

    One way can be short: Fruchtallee in Hamburg came in on a way of 38 m that begins where another main road joins. The road
    itself, 23,000 vehicles a day, was one way further out and could not enter the network.
    """
    others = list(others)
    by_id = {way.way_id: way for way in others}
    first, cut = continuing_ways(kept, others, positions, inside)
    reach = {way_id: _length_m(by_id[way_id], positions) for way_id in first}
    ahead = list(first)
    while ahead:
        way_id = ahead.pop()
        if reach[way_id] >= BEYOND_M:
            continue
        onward, _ = continuing_ways([by_id[way_id]], [way for way in others if way.way_id != way_id], positions, inside)
        for further in onward:
            if further not in reach:
                reach[further] = reach[way_id] + _length_m(by_id[further], positions)
                ahead.append(further)
    return sorted(reach), cut


def _length_m(way: WayEnds, positions: Mapping[str, tuple[float, ...] | None]) -> float:
    """The length of a way between the nodes whose place is known."""
    points = [point for node in way.refs if (point := positions.get(node)) is not None]
    return sum(math.hypot((x2 - x1) * math.cos(math.radians(y1)), y2 - y1) * METRES_PER_DEGREE
               for (x1, y1, *_), (x2, y2, *_) in zip(points, points[1:]))


def road_ends_outside(roads: Iterable[WayEnds], inside: Collection[str]) -> list[str]:
    """The nodes outside the box where roads leave or enter the network: a single road ends there and no other passes, or
    cars can only drive away from the node, or only arrive at it."""
    roads = list(roads)
    ends = {node for way in roads for node in (way.refs[0], way.refs[-1]) if node not in inside}
    pieces: dict[str, list[tuple[int, int]]] = {node: [] for node in ends}
    for way in roads:
        for node, _, arrives, leaves in _at(way, pieces):
            pieces[node].append((arrives, leaves))
    return sorted(node for node, rows in pieces.items()
                  if len(rows) == 1 or any(map(any, rows)) and not (any(row[0] for row in rows) and any(row[1] for row in rows)))


def _straight(positions: Mapping[str, tuple[float, ...] | None], before: str, node: str, after: str) -> bool:
    points = [positions.get(name) for name in (before, node, after)]
    if any(point is None for point in points):
        return False
    first, middle, last = points
    return _turn(_bearing(first, middle), _bearing(middle, last)) <= STRAIGHT_ON_DEG  # type: ignore[arg-type]
