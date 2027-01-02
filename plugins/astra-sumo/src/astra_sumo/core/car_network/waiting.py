"""Who waits inside a junction stands in nobody's way.

A car that turns left drives on behind its stop line and waits there for the cars that it has to let go first. netconvert puts that place
just before the middle of its way meets the edge of theirs. Where the two ways meet at a sharp angle, as often in a junction that was
joined from several nodes, the side of the waiting car is on their way long before, and they drive into it: they take it for a car that
waits outside their way. In Hamburg, Zurich and Ingolstadt (January 2027) this was so at 4 of the 6 collisions that were left.

Here the car is laid on its way at that place, 5 m long and as wide as a car, and the place is moved back until the car is clear of the
ground that the cars cover which it lets go first, on the first metres of the road they leave by as well. So it is, where that can be, of
those that have to let it go: while it stands they drive on. Where no place behind the stop line is clear, it waits at the stop line (``contPos`` of the link in the net file; netconvert
keeps it in every later run). So does one of two lanes of a road that lead into the same lane: side by side inside the junction both
would start at the same moment, and there nobody gives way any more.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Any

import numpy as np
import shapely
from shapely.ops import substring

from .drawing import _parts_inside
from .model import EXAMPLES, Link, Net, Point, Roads, attributes_of_links, points_of
from .right_of_way import _ways, _yields_to

CAR_LENGTH_M, CAR_WIDTH_M = 5.0, 1.8
CLEAR_M = 0.3  # between the waiting car and a car that passes
_STEP_M, _ROUNDING_M = 0.5, 0.05
_LANES_M = 10.0  # of the lanes before and behind a junction: the roads of a wide one may begin beside the place where a car waits


def _cars_on(line: list[Point], fronts: np.ndarray) -> Any:
    """The ground under a car on a way, for each place of its front in metres from the begin of the way. A car is straight: in a bend its
    middle lies inside the way. Before the way and behind it the car stands on a lane, straight on."""
    def beyond(at: Point, before: Point) -> Point:
        part = CAR_LENGTH_M / (math.dist(at, before) or 1.0)
        return at[0] + part * (at[0] - before[0]), at[1] + part * (at[1] - before[1])

    whole = shapely.LineString([beyond(line[0], line[1]), *line, beyond(line[-1], line[-2])])
    front, back = (shapely.get_coordinates(shapely.line_interpolate_point(whole, fronts + more)) for more in (CAR_LENGTH_M, 0.0))
    return shapely.buffer(shapely.linestrings(np.stack([back, front], axis=1)), CAR_WIDTH_M / 2, cap_style="flat")


def _driven_over(line: list[Point]) -> Any:
    """The ground that a car covers on a way from lane to lane."""
    return shapely.union_all(_cars_on(line, np.arange(0.0, shapely.LineString(line).length + CAR_LENGTH_M, _STEP_M)))


def _with_its_lanes(roads: Roads, way: Any) -> list[Point]:
    """The line of a way with the last metres of the lane that leads to it and the first of the lane that it leads to."""
    before, behind = (shapely.LineString(points_of(roads.edges[road].findall("lane")[lane].get("shape", ""))) for road, lane in (way.link[:2], way.link[2:]))
    line = [*substring(before, max(before.length - _LANES_M, 0.0), before.length).coords, *way.line, *substring(behind, 0.0, _LANES_M).coords]
    return [point for number, point in enumerate(line) if not number or math.dist(point, line[number - 1]) > 0.01]


def _clear_place(way: list[Point], place: float, passing: list[Any]) -> float:
    """The last place on a way, not beyond ``place``, where a waiting car is clear of the ground of the cars that pass; 0.0: none."""
    places = np.arange(place, _STEP_M, -_STEP_M)
    if not passing or not len(places):
        return place
    clear = (shapely.distance(_cars_on(way, places)[:, None], np.array(passing)[None, :]) >= CLEAR_M - _ROUNDING_M).all(axis=1)
    return float(places[np.argmax(clear)]) if clear.any() else 0.0


def clear_the_waiting_places(net: Net) -> dict[str, Any]:
    """Move the places inside junctions where cars wait out of the way of those that they let go first. Links and lights stay as they are."""
    roads = Roads(net.root)
    parts, yields, meets = _parts_inside(net.root), _yields_to(net.root), _yields_to(net.root, "foes")
    at: dict[str, dict[int, Any]] = defaultdict(dict)
    for way in _ways(net.root):
        at[way.node][way.index] = way
    places: dict[Link, tuple[float, float]] = {}
    for node, ways in at.items():
        ground: dict[int, Any] = {}
        for index, way in ways.items():
            first = yields.get(node, {}).get(index, set()) & ways.keys()
            if len(parts.get(way.link, ())) < 2 or len(parts[way.link][0]) < 2 or not first:
                continue
            place = shapely.LineString(parts[way.link][0]).length
            if any(ways[other].link[0] == way.link[0] and ways[other].link[2:] == way.link[2:] for other in first):
                places[way.link] = place, 0.0  # beside a car of its own road that goes into the same lane
                continue
            others = [other for other in meets[node][index] & ways.keys() if ways[other].link[0] != way.link[0]]
            ground |= {other: _driven_over(_with_its_lanes(roads, ways[other])) for other in others if other not in ground}
            clear = _clear_place(way.line, place, [ground[other] for other in others]) or _clear_place(
                way.line, place, [ground[other] for other in others if other in first])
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
