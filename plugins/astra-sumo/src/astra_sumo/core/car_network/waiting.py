"""Who waits inside a junction stands in nobody's way.

A car that turns left drives on behind its stop line and waits there for the cars that it has to let go first. netconvert puts that place
just before the middle of its way meets the edge of theirs. Where the two ways meet at a sharp angle, as often in a junction that was
joined from several nodes, the side of the waiting car is on their way long before, and they drive into it: they take it for a car that
waits outside their way. In Hamburg, Zurich and Ingolstadt (January 2027) this was so at 4 of the 6 collisions that were left.

Here the car is laid on its way at that place (5 m long, as wide as a car and a little more) and the place is moved back until the car is
clear of every way that it lets go first. Where no place behind the stop line is clear, it waits at the stop line (``contPos`` of the link
in the net file; netconvert keeps it in every later run). So does one of two lanes of a road that lead into the same lane: side by side
inside the junction both would start at the same moment, and there nobody gives way any more.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Any

import shapely
from shapely.ops import substring

from .drawing import _parts_inside
from .model import EXAMPLES, Link, Net, Roads, attributes_of_links
from .right_of_way import _ways, _yields_to

CAR_LENGTH_M, CAR_WIDTH_M = 5.0, 1.8
CLEAR_M = 0.3  # between the waiting car and a car that passes
_STEP_M = 0.5


def _clear_place(way: shapely.LineString, place: float, passing: list[Any]) -> float:
    """The last place on a way, not beyond ``place``, where a waiting car is clear of the ground of the cars that pass; 0.0: none."""
    grounds = shapely.STRtree(passing)
    while place > _STEP_M:
        car = substring(way, max(place - CAR_LENGTH_M, 0.0), place).buffer(CAR_WIDTH_M / 2, cap_style="flat")
        if not len(grounds.query(car, predicate="intersects")):
            return place
        place -= _STEP_M
    return 0.0


def clear_the_waiting_places(net: Net) -> dict[str, Any]:
    """Move the places inside junctions where cars wait out of the way of those that they let go first. Links and lights stay as they are."""
    roads = Roads(net.root)
    parts, yields = _parts_inside(net.root), _yields_to(net.root)
    at: dict[str, dict[int, Any]] = defaultdict(dict)
    for way in _ways(net.root):
        at[way.node][way.index] = way
    places: dict[Link, tuple[float, float]] = {}
    for node, ways in at.items():
        ground = {index: shapely.LineString(way.line).buffer(CAR_WIDTH_M / 2 + CLEAR_M, cap_style="flat") for index, way in ways.items()}
        for index, way in ways.items():
            first = yields.get(node, {}).get(index, set()) & ways.keys()
            if len(parts.get(way.link, ())) < 2 or len(parts[way.link][0]) < 2 or not first:
                continue
            place = shapely.LineString(parts[way.link][0]).length
            if any(ways[other].link[0] == way.link[0] and ways[other].link[2:] == way.link[2:] for other in first):
                places[way.link] = place, 0.0  # beside a car of its own road that goes into the same lane
                continue
            clear = _clear_place(shapely.LineString(way.line), place, [ground[other] for other in first if ways[other].link[0] != way.link[0]])
            if clear < place:
                places[way.link] = place, clear
    report: dict[str, Any] = {"places_moved_back": sum(now > 0.0 for _was, now in places.values()),
                              "wait_at_the_stop_line": sum(now == 0.0 for _was, now in places.values())}
    if not places:
        return {"status": "no_effect", **report}
    own = attributes_of_links(net.root)
    patch = ET.Element("connections")
    for link, (_was, now) in sorted(places.items()):
        ET.SubElement(patch, "connection", {**own[link], "contPos": f"{now:.2f}"})
    tree = net.convert(patch=patch, patch_option="--connection-files")
    if tree is None:
        return {"status": "blocked", "reason": "netconvert_could_not_move_the_waiting_places", "error": net.error, **report}
    after = Roads(tree.getroot())
    if after.links != roads.links or after.lit != roads.lit:
        return {"status": "blocked", "reason": "a_link_between_two_roads_changed", **report,
                "examples": sorted(after.links.keys() ^ roads.links.keys())[:EXAMPLES]}
    net.take(tree)
    return {"status": "measured", **report, "examples": [[*link, round(was, 1), round(now, 1)] for link, (was, now) in sorted(places.items())][:EXAMPLES]}
