"""Lane counts for one-way main roads that OSM gives none, taken from the roads they continue.

netconvert gives a way without ``lanes`` the lane count of its road class: one lane for a one-way secondary road.
Where such a way continues a two-lane road, two lanes run into one and the junction passes half the traffic: on
the Hamburg network compared with a hand-made one, 24 ways were narrower for this reason, one of them at the end
of a 780 m queue. The mapper left the tag out; the road did not lose a lane.

A one-way main-road way without a lane count takes the count of the one-way ways it continues: the widest way
that ends where it starts and the widest that starts where it ends, each within ``STRAIGHT_ON_DEG`` of its own
direction, and of the two sides the smaller. Ways named in turn fill a chain of untagged ways. Two-way ways are
not touched: their tag would have to say how the lanes split between the directions.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Mapping, Sequence

MAIN_ROADS = frozenset({"motorway", "trunk", "primary", "secondary", "tertiary", "motorway_link", "trunk_link",
                        "primary_link", "secondary_link", "tertiary_link"})
STRAIGHT_ON_DEG = 40.0
_ROUNDS = 6


def is_one_way(tags: Mapping[str, str]) -> bool:
    return (tags.get("oneway") in {"yes", "true", "1"} or tags.get("junction") == "roundabout"
            or tags.get("highway", "").startswith("motorway"))


def _count(value: str | None) -> int | None:
    try:
        return int(float(value)) if value is not None else None
    except ValueError:
        return None


def _bearing(first: tuple[float, float], second: tuple[float, float]) -> float:
    (lon1, lat1), (lon2, lat2) = first, second
    return math.degrees(math.atan2((lon2 - lon1) * math.cos(math.radians(lat1)), lat2 - lat1)) % 360.0


def _turn(first: float, second: float) -> float:
    return abs((first - second + 180.0) % 360.0 - 180.0)


def infer_lane_counts(ways: Mapping[str, tuple[Mapping[str, str], Sequence[str]]],
                      positions: Mapping[str, tuple[float, float]]) -> dict[str, int]:
    """Lane count per way id for the one-way main-road ways that have none and continue a way that has one.

    ``ways`` maps a way id to its tags and node ids; ``positions`` maps a node id to (lon, lat).
    """
    roads = {way_id: (tags, nodes) for way_id, (tags, nodes) in ways.items()
             if tags.get("highway") in MAIN_ROADS and is_one_way(tags) and len(nodes) >= 2
             and all(node in positions for node in (nodes[0], nodes[1], nodes[-2], nodes[-1]))}
    known = {way_id: _count(tags.get("lanes")) for way_id, (tags, _nodes) in roads.items()}
    starts, ends = defaultdict(list), defaultdict(list)
    for way_id, (_tags, nodes) in roads.items():
        starts[nodes[0]].append(way_id)
        ends[nodes[-1]].append(way_id)

    def heading(way_id: str, at_end: bool) -> float:
        nodes = roads[way_id][1]
        pair = (nodes[-2], nodes[-1]) if at_end else (nodes[0], nodes[1])
        return _bearing(positions[pair[0]], positions[pair[1]])

    inferred: dict[str, int] = {}
    for _round in range(_ROUNDS):
        found: dict[str, int] = {}
        for way_id, (_tags, nodes) in roads.items():
            if known[way_id] is not None:
                continue
            before = [known[other] for other in ends[nodes[0]] if other != way_id and known[other] is not None
                      and _turn(heading(other, True), heading(way_id, False)) <= STRAIGHT_ON_DEG]
            after = [known[other] for other in starts[nodes[-1]] if other != way_id and known[other] is not None
                     and _turn(heading(other, False), heading(way_id, True)) <= STRAIGHT_ON_DEG]
            sides = [max(side) for side in (before, after) if side]
            if sides:
                found[way_id] = min(sides)
        if not found:
            break
        known.update(found)
        inferred.update(found)
    return inferred
