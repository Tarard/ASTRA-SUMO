"""Where a road begins and ends: at the ends of its line on the map.

netconvert decides by itself where a road ends at a junction: where its edge meets the edge of the next road, and a radius further
back. For a road that crosses, this is right. Two roads that run beside each other (a road and its slip road, the turning lanes that
the map draws as a second line, two approaches of one junction) meet far away, and both are cut back to that point. And at a junction
that was joined from several nodes, the roads into and out of one arm get one common end, so that a stop line moves into the
junction. In three cities (January 2027) 95 roads had room for less than two cars in front of their light; on the map 62 of them are
longer than 15 m, and up to 76 m were lost to the surface of junctions.

- **No road goes beyond the end of its line**, when that is less than ``BEYOND_M``. In Hamburg 80 stop lines move back by this; their
  distance to the city's own stop lines falls from 5.7 m to 0.5 m (median).
- **A stop line that was cut back goes on to the end of its line when nobody else drives on the way there.** Then the line ends at the
  stop line. When others drive there it ends somewhere inside the junction and says nothing; the cut stays.
- **At a fork or a merge without a light the road that runs on is not cut.** The other begins, or ends, where it is clear of it. And nobody is drawn on
  over the way of cars that he has to let go first, at a light of all others: he would stand in it at his stop line. In a part of Hamburg (January 2027)
  12 lanes did, and none does now.
- **A join moves no end** (``tell_ends``, called by ``places``).

The ends are written into the lines of the roads, and ``junctionsEndpointShape`` in the net file makes every later netconvert keep them.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

import shapely
from shapely.ops import substring

from .model import EXAMPLES, Link, Net, Roads, centre_line, direction_of, ends_at, line_of, points_of, tell_ends, width_of
from .right_of_way import _ways, _yields_to

CUT_M = 5.0  # a road that is cut back by less lost nothing to a road beside it
# Lanes that go further beyond the end of their line stay as they are: the master has taken the rest of the road into the junction.
# Of 80 stop lines moved back by less 75 come nearer to the city's own, of 8 moved by more only 3.
BEYOND_M = 15.0
_BESIDE_DEG = 50.0  # two roads at one node that point in directions this close run beside each other
_STRAIGHT_DEG = 45.0
_STEP_M = 0.5
_TOUCH_M = 0.4  # of its width that a road may lie on others: lines on a map are not that exact
_SHARED_M2 = 0.15
_CAR_M = 2.4  # the width of ground a car needs on a link


def _between(first: float, second: float) -> float:
    return abs((first - second + 180.0) % 360.0 - 180.0)


def _links_at(net: Net) -> dict[Link, Any]:
    """The ground every link drives over, from stop line to exit."""
    inside = {lane.get("id"): points_of(lane.get("shape", "")) for edge in net.root.findall("edge") if edge.get("function") == "internal"
              for lane in edge.findall("lane")}
    links = net.root.findall("connection")
    onward = {f"{link.get('from')}_{link.get('fromLane')}": link.get("via") for link in links if link.get("from", "").startswith(":")}
    grounds = {}
    for link in links:
        via, parts = link.get("via"), []
        if link.get("from", "").startswith(":"):
            continue
        while via:
            if len(inside.get(via, ())) > 1:
                parts.append(shapely.LineString(inside[via]).buffer(_CAR_M / 2, cap_style="flat"))
            via = onward.get(via)
        if parts:
            grounds[link.get("from", ""), int(link.get("fromLane", "0")), link.get("to", ""), int(link.get("toLane", "0"))] = shapely.union_all(parts)
    return grounds


class _Node:
    """The roads at one node as they are drawn now, and how far each may go on towards it."""

    def __init__(self, roads: Roads, node: str, links: list[tuple[Link, Any]], first: dict[str, set[Link]]) -> None:
        self.roads, self.node, self.links, self.first = roads, node, links, first
        self.ends = {(end.road, end.last): end for end in ends_at(roads, node)}
        self.points = {key: direction_of(line_of(roads, key[0]), key[1]) for key in self.ends}
        self.ground: dict[tuple[str, bool], Any] = {}

    def turn(self, name: str, last: bool) -> float:
        """How much a road bends off from the one it goes on in, or comes from: 0 for the road that runs on."""
        mates = [(other, not last) for other in (self.roads.ways.get(name, ()) if last else self.roads.feeders.get(name, ()))]
        return min((180.0 - _between(self.points[name, last], self.points[mate]) for mate in mates if mate in self.points), default=180.0)

    def cut_by_a_road_beside_it(self, key: tuple[str, bool]) -> bool:
        name, last = key
        return self.ends[key].cut_m > CUT_M and any(
            _between(self.points[key], self.points[other]) < _BESIDE_DEG for other in self.ends
            if other[0] != name and not (self.roads.start(other[0]) == self.roads.end(name) and self.roads.end(other[0]) == self.roads.start(name)))

    def _in_the_way(self, key: tuple[str, bool]) -> list[Any]:
        """Ground of the other roads and of the cars that cross. Cars that leave the same road, or run into the same one from beside, do not, unless
        those of this road have to let them go first: then they stand at their stop line while the others drive by."""
        name, last = key
        if not self.ground:
            self.ground = {other: shapely.union_all([
                shapely.LineString(points_of(lane.get("shape", ""))).buffer(1.5, cap_style="flat")
                for lane in self.roads.edges[other[0]].findall("lane")]) for other in self.ends}
        grounds = [ground for other, ground in self.ground.items() if other[0] != name]
        for link, ground in self.links:
            start, _a, end, _b = link
            if last:
                along = start == name or (end in self.roads.ways.get(name, {}) and link not in self.first.get(name, ())
                                          and _between(self.points[start, True], self.points[key]) < _BESIDE_DEG)
            else:
                along = end == name or (start in self.roads.feeders.get(name, ())
                                        and 180.0 - _between(self.points[start, True], self.points[key]) < _STRAIGHT_DEG)
            if not along:
                grounds.append(ground)
        return grounds

    def free_cut(self, key: tuple[str, bool]) -> float:
        """How little a road may be cut: it goes on towards the end of its line until it meets ground where others are."""
        name, last = key
        line = shapely.LineString(centre_line(self.roads, name)[::-1] if last else centre_line(self.roads, name))
        half = (width_of(self.roads.edges[name]) - _TOUCH_M) / 2
        others = shapely.STRtree(self._in_the_way(key))
        free = at = self.ends[key].cut_m
        while at > 0:
            at = max(at - _STEP_M, 0.0)
            piece = substring(line, at, at + _STEP_M).buffer(half, cap_style="flat")
            if any(shapely.intersection(piece, others.geometries[index]).area > _SHARED_M2 for index in others.query(piece, predicate="intersects")):
                break
            free = at
        return free

    def drawn_on(self, key: tuple[str, bool], cut: float) -> None:
        line = shapely.LineString(centre_line(self.roads, key[0])[::-1] if key[1] else centre_line(self.roads, key[0]))
        more = substring(line, cut, self.ends[key].cut_m).buffer(width_of(self.roads.edges[key[0]]) / 2, cap_style="flat")
        self.ground[key] = shapely.union(self.ground[key], more)


def _who_goes_first(net: Net, roads: Roads) -> dict[str, set[Link]]:
    """For every road the ways of other roads that its cars let go first: by the right-of-way table, and at a light all, for there they stand at red."""
    ways, yields = _ways(net.root), _yields_to(net.root)
    at: dict[str, dict[int, Link]] = defaultdict(dict)
    for way in ways:
        at[way.node][way.index] = way.link
    lit = {link[0] for link in roads.lit}
    first: dict[str, set[Link]] = defaultdict(set)
    for way in ways:
        here = at[way.node]
        first[way.link[0]] |= set(here.values()) if way.link[0] in lit else {here[index] for index in yields[way.node].get(way.index, ()) if index in here}
    return first


def draw_to_the_ends(net: Net) -> dict[str, Any]:
    """Give every road the ends it has on the map. Lanes, links and lights stay as they are."""
    roads = Roads(net.root)
    net.map_lines = {name: line_of(roads, name) for name in roads.edges}
    at: dict[str, list[tuple[Link, Any]]] = defaultdict(list)
    for link, ground in _links_at(net).items():
        at[roads.end(link[0])].append((link, ground))
    first = _who_goes_first(net, roads)
    cuts: dict[tuple[str, bool], float] = {}
    nodes, back, on, metres = [], 0, 0, 0.0
    for name in sorted(roads.incoming.keys() | roads.outgoing.keys()):
        node = _Node(roads, name, at[name], first)
        found = {}
        for key in sorted((key for key in node.ends if node.cut_by_a_road_beside_it(key)), key=lambda key: (
                node.turn(*key), -width_of(roads.edges[key[0]]), key)):
            if name in roads.lights and not key[1]:
                continue  # the city's own tables let roads begin further from a lit junction, not nearer
            cut = node.free_cut(key)
            if name in roads.lights and cut > _STEP_M:
                continue
            if cut < node.ends[key].cut_m - _TOUCH_M:
                found[key] = cut
                node.drawn_on(key, cut)
                metres += node.ends[key].cut_m - cut
        on += len(found)
        beyond = {key: 0.0 for key, end in node.ends.items() if end.told and -BEYOND_M <= end.cut_m < 0}
        back += sum(node.ends[key].cut_m < -_STEP_M for key in beyond)
        if found or any(end.told for end in node.ends.values()):
            nodes.append(name)
            cuts |= found | beyond
    report: dict[str, Any] = {"roads_drawn_on": on, "metres_drawn_on": round(metres, 1), "roads_drawn_back": back}
    if not nodes:
        return {"status": "no_effect", **report}
    trial = net.copy()
    told = Roads(trial.root)
    tell_ends(told, nodes, cuts)
    trial.keep_ends()
    tree = trial.convert()
    if tree is None:
        return {"status": "blocked", "reason": "netconvert_could_not_draw_the_ends", "error": trial.error, **report}
    links, now = roads.links, Roads(tree.getroot()).links
    if now != links:
        return {"status": "blocked", "reason": "a_link_between_two_roads_changed", **report,
                "examples": sorted(now.keys() ^ links.keys())[:EXAMPLES]}
    net.take(tree)
    return {"status": "measured", **report}
