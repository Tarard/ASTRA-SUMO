"""Roads that leave the box: the next piece of a road beyond the box, and roads whose next piece is missing.

An extract for a box holds the ways that touch the box, each of them whole. A way that crosses the border therefore
ends at a node outside the box, and the way that goes on from there is not in the extract. Where a side street at
that node comes back into the box it is, and netconvert then connects every lane of the road to that side street,
the only way left: on a five-lane street in Madrid all five lanes turned right into one residential lane.
``continuing_ways`` finds the ways that go straight on from such an end, so that the road leaves the network there,
and the roads that an extract cuts off this way.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Collection, Iterable, Iterator, Mapping, Sequence

from .osm_lanes import (_CAR_ACCESS, _CLOSED_TO_CARS, STRAIGHT_ON_DEG, _bearing, _lanes_towards, _turn, is_one_way,
                        is_reversed)

# The road classes that go on beyond the box, as a pattern Overpass and Python both read.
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


def road_ends_outside(roads: Iterable[WayEnds], inside: Collection[str]) -> list[str]:
    """The nodes outside the box where the network ends: a single road ends there and no other passes, or several one-way
    roads begin there and none leads to them (or all end there and none leads on)."""
    pieces: dict[str, list[tuple[int, int]]] = {}
    ends: set[str] = set()
    for way in roads:
        for node, _beside, arrive, leave in _at(way, set(way.refs)):
            pieces.setdefault(node, []).append((arrive, leave))
        ends.update((way.refs[0], way.refs[-1]))

    def no_way_through(node: str) -> bool:
        arrive, leave = (any(piece[side] for piece in pieces[node]) for side in (0, 1))
        return len(pieces[node]) == 1 or arrive != leave

    return sorted(node for node in ends if node not in inside and no_way_through(node))


def _straight(positions: Mapping[str, tuple[float, ...] | None], before: str, node: str, after: str) -> bool:
    points = [positions.get(name) for name in (before, node, after)]
    if any(point is None for point in points):
        return False
    first, middle, last = points
    return _turn(_bearing(first, middle), _bearing(middle, last)) <= STRAIGHT_ON_DEG  # type: ignore[arg-type]
