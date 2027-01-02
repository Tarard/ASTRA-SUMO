"""One junction, one light, in a network for cars alone.

OpenStreetMap draws a signal at every stop line and at every foot crossing. The build gives a junction its light and lets it
take over the stop lines before it, but a signal that carries a foot crossing keeps a light of its own, because people walk in
the master network. In the layer for cars nobody walks. There such a light stops the cars a second time, a few metres before or
behind the junction and on a clock of its own. One real controller then runs as several lights, and the road between two of
them, often too short for three cars, passes two cars in a green. (A plain ``netconvert`` import with the options of
osmWebWizard avoids this by throwing away every signal on a plain piece of road, a fifth of all signals in Hamburg.)

Two kinds of light:

- A *plain* light has one stage that serves all its streams, and no car has to give way there: a stop line or a foot crossing.
- All others are *junction* lights.

What goes together:

1. Junction lights that are pieces of one junction: cars drive only one way between them, over at most ``ROAD_M`` and past plain
   lights at most, and at most ``PIECES_M`` lie between the outlines of their nodes; or at most ``TOUCH_M`` lie between them. A
   street with two carriageways cuts a junction into pieces that one-way roads connect. Between two junctions of a street cars
   drive both ways: they keep a light each, also where they stand close. The pieces go under one controller. Each keeps the stages
   netconvert planned for it, and they still follow the cars. They are shifted against each other so that cars which get green at
   one stop line find the next one open, or room before it. Every way over two stop lines counts by itself: it keeps at least
   ``KEPT`` of the green that would be of use to it on two clocks, and then the ways that fare worst get as much as can be. (Until January
   2027 the cars at red were added up over all ways: a main road then won and a side street could lose all its green.) A light
   for which no shift does that keeps its own clock.
2. A plain light goes to the nearest junction light at most ``NEAR_M`` away (outline to outline, or along the road to the stop line)
   and is open in every stage: the junction's own stop line stops the cars. The light stays in the network, for a program that
   knows when people cross. It stops nobody until then.
3. Plain lights at most ``NEAR_M`` apart without a junction light near them go under one controller and change together, in the
   program that gives cars the most green. One that never stops anyone stays open.

A road that only passes close by is no part of the junction. In (2) and (3) cars must be able to drive from one light to the other
over at most ``ROAD_M``, or both stand on a street of the same name on the same level, or one foot crossing of the map leads over
both (the other side of a street that changes its name at the junction).

Left as it is, and listed in ``left_open`` with the reason:

- two junction lights at most ``NEAR_M`` apart that do not look like pieces of one junction. Some are: the map does not say which.
  A city's list of controllers does;
- a plain light whose cars come out of the junction, that has a stop line of its own on the map (``highway=traffic_signals``),
  while a light that is not the junction's follows within ``REACH_M``: the map does not say to which of the two it belongs;
- a plain light where the road crosses tram or railway tracks (a crossing that the map marks): a tram is no walker;
- a plain light near a junction to which nothing of the above connects it (a slip lane, a road on another level);
- two pieces of a junction with different cycles, or for which one clock does not help.

``plan_lights_again`` is for a network whose programs netconvert has to plan anew: it takes the lights apart for that run.
``settle_waiting_places`` comes after such a run, because netconvert then also decides anew who waits inside a junction.

The distances are fitted to three registers of real controllers, those of Hamburg and Zurich and the numbers in a hand-made network of
Ingolstadt. ``NEAR_M`` is the distance at which the build joins signals anyway (``tls_join_distance_m``). Over one-way roads two
junctions were seen from 31 m on, over two-way roads from 17 m on.
Nothing here says what the real programs are.
"""
from __future__ import annotations

import heapq
import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from .artifact_io import copy_file_atomic
from .command_runner import CommandResult, run_command

NEAR_M = 35.0
PIECES_M = 25.0
TOUCH_M = 12.0
ROAD_M = 3 * NEAR_M
REACH_M = 60.0
# A group wider than this is named: the build joins no nodes over a wider place either (split_junctions.SPLIT_SPAN_M).
WIDE_M = 75.0
# A car needs about this long to react, and drives about this fast over the few metres between two lights.
START_S = 2.0
SPEED_MPS = 10.0
# Room that a standing car takes, and the time after which the next one follows it over a stop line.
CAR_M = 7.5
CAR_S = 2.0
# On one clock every way over two stop lines keeps at least this share of the green that is of use to it on two clocks.
KEPT = 0.8
_GREEN = frozenset("Gg")
_ROW_LIMIT = 200
_TABLE_LIMIT = 2_000_000
# Where a road crosses the tracks; ``tram_crossing`` and ``crossing`` are places for walkers. Seen this near to a light.
_RAIL = frozenset({"tram_level_crossing", "level_crossing"})
_RAIL_M = 8.0
# Parameter of a joint controller for each light in it: the nodes of that light.
_LIGHT = "astra.light:"


class _Stage(NamedTuple):
    seconds: float
    state: str
    shortest: float
    longest: float


class _Link(NamedTuple):
    start: str
    lane: str
    end: str
    car: bool


class _Net:
    """What the step needs of a network: roads, the links of each light, its program and the outline of its nodes."""

    def __init__(self, net_file: Path) -> None:
        from .osm_access import _permission_set
        from .split_junctions import _elements

        def cars(attributes: Mapping[str, str]) -> bool:
            return "passenger" in _permission_set(attributes)

        self.ends: dict[str, tuple[str, str]] = {}
        self.length: dict[str, float] = {}
        self.onward: dict[str, set[str]] = defaultdict(set)
        self.links: dict[str, dict[int, list[_Link]]] = defaultdict(lambda: defaultdict(list))
        self.programs: dict[str, list[list[_Stage]]] = defaultdict(list)
        self.outline: dict[str, list[tuple[float, float]]] = {}
        self.location: dict[str, str] = {}
        self.together: dict[str, dict[str, list[str]]] = {}
        car_lanes: set[str] = set()
        for element in _elements(Path(net_file)):
            if element.tag == "edge" and not element.get("function"):
                edge_id = element.get("id", "")
                self.ends[edge_id] = (element.get("from", ""), element.get("to", ""))
                lanes = element.findall("lane")
                self.length[edge_id] = float(lanes[0].get("length", "0")) if lanes else 0.0
                car_lanes.update(lane.get("id", "") for lane in lanes if cars(lane.attrib))
            elif element.tag == "location":
                self.location = dict(element.attrib)
            elif element.tag == "tlLogic":
                self.programs[element.get("id", "")].append([
                    _Stage(float(phase.get("duration", "0")), phase.get("state", ""),
                           float(phase.get("minDur", phase.get("duration", "0"))), float(phase.get("maxDur", phase.get("duration", "0"))))
                    for phase in element.findall("phase")])
                if lights := {param.get("key", "")[len(_LIGHT):]: param.get("value", "").split() for param in element.findall("param")
                              if param.get("key", "").startswith(_LIGHT)}:
                    self.together[element.get("id", "")] = lights
            elif element.tag == "junction" and element.get("type") != "internal":
                points = [tuple(map(float, point.split(",")[:2])) for point in element.get("shape", "").split()]
                self.outline[element.get("id", "")] = points or [(float(element.get("x", "0")), float(element.get("y", "0")))]
            elif element.tag == "connection" and element.get("from") in self.ends and element.get("to") in self.ends:
                start, end = element.get("from", ""), element.get("to", "")
                lane = f"{start}_{element.get('fromLane')}"
                car = (lane in car_lanes and f"{end}_{element.get('toLane')}" in car_lanes
                       and cars({key: element.attrib[key] for key in ("allow", "disallow") if key in element.attrib}))
                if car and element.get("dir") != "t":
                    self.onward[start].add(end)
                if element.get("tl"):
                    self.links[element.get("tl", "")][int(element.get("linkIndex", "-1"))].append(_Link(start, lane, end, car))
        controlled: dict[str, set[str]] = defaultdict(set)
        for tl, links in self.links.items():
            for rows in links.values():
                for link in rows:
                    if link.car:
                        controlled[link.start].add(tl)
        mixed = {tl for lights in controlled.values() if len(lights) > 1 for tl in lights}
        # A light with several programs, or one that shares a road with another light, is not touched.
        self.untouched = sorted(tl for tl in self.links if tl in mixed or len(self.programs[tl]) != 1)
        self.lights = sorted(tl for tl, links in self.links.items() if tl not in self.untouched
                             and any(link.car for rows in links.values() for link in rows))
        self.light_of_edge = {edge_id: min(lights) for edge_id, lights in controlled.items()}
        self.open_state = {tl: state for tl in self.lights if (state := self._open_state(tl))}

    def _open_state(self, tl: str) -> str | None:
        """The state of a plain light when it is open: every stream has green at once, and no car gives way."""
        for stage in self.programs[tl][0]:
            if all(index < len(stage.state) and stage.state[index] in ("G" if any(link.car for link in rows) else "Gg")
                   for index, rows in self.links[tl].items()):
                return stage.state
        return None

    def stages(self, tl: str) -> list[_Stage]:
        return self.programs[tl][0]

    def cycle(self, tl: str) -> int:
        return sum(round(stage.seconds) for stage in self.stages(tl))

    def open_s(self, tl: str) -> float:
        """For how many seconds of its cycle a plain light is open."""
        return sum(stage.seconds for stage in self.stages(tl) if all(stage.state[index] in _GREEN for index in self.links[tl]))

    def nodes(self, tl: str) -> set[str]:
        return {self.ends[link.start][1] for rows in self.links[tl].values() for link in rows}

    def roads(self, tl: str) -> set[str]:
        return {edge_id for rows in self.links[tl].values() for link in rows for edge_id in (link.start, link.end)}

    def ahead(self, starts: Iterable[str], own: str, limit: float, passes: Callable[[str], bool]) -> dict[str, tuple[float, str]]:
        """The lights a car meets first from the begin of some roads: the metres to their stop line and the road that ends there.

        A light for which ``passes`` holds is noted and driven on from; the light ``own`` is not seen."""
        found: dict[str, tuple[float, str]] = {}
        seen: set[str] = set()
        queue = [(0.0, edge_id) for edge_id in sorted(set(starts))]
        while queue:
            metres, edge_id = heapq.heappop(queue)
            if edge_id in seen:
                continue
            seen.add(edge_id)
            metres += self.length[edge_id]
            if metres > limit:
                continue
            other = self.light_of_edge.get(edge_id)
            if other is not None and other != own:
                found.setdefault(other, (metres, edge_id))
                if not passes(other):
                    continue
            for following in self.onward.get(edge_id, ()):
                heapq.heappush(queue, (metres, following))
        return found

    def after(self, tl: str, limit: float, passes: Callable[[str], bool]) -> dict[str, tuple[float, str]]:
        """The lights a car meets first after it has passed this one."""
        return self.ahead((link.end for rows in self.links[tl].values() for link in rows if link.car), tl, limit, passes)

    def linked(self, lights: Iterable[str]) -> list[tuple[str, str]]:
        """The pairs of junction lights among these between which cars drive, past plain lights at most."""
        among, pairs = {tl for tl in lights if tl not in self.open_state}, {}
        for tl in sorted(among):
            for other in sorted(self.after(tl, ROAD_M, self.open_state.__contains__)):
                if other in among and (other, tl) not in pairs:
                    pairs[tl, other] = None
        return list(pairs)


class _Map:
    """What the map says about a light: its stop line, a railway, its foot crossings, and the names and levels of its roads."""

    def __init__(self, osm_file: Path | None, net: _Net) -> None:
        from shapely import STRtree
        from shapely.geometry import Point

        from .osm_network import _completed_elements, _open_xml

        self.known = osm_file is not None
        self._street: dict[str, tuple[str, tuple[str, ...]]] = {}
        self._crossings: dict[str, set[str]] = defaultdict(set)
        stop_lines, rail = set(), set()
        places: dict[str, tuple[float, float]] = {}
        for element in _completed_elements(_open_xml(Path(osm_file), "rt")) if osm_file is not None else ():
            tags = {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag")}
            if element.tag == "node" and (tags.get("highway") in {"traffic_signals", "crossing"} or tags.get("railway") in _RAIL):
                node = element.get("id", "")
                places[node] = (float(element.get("lon", "0")), float(element.get("lat", "0")))
                if tags.get("railway") in _RAIL:
                    rail.add(node)
                elif tags["highway"] == "traffic_signals":
                    stop_lines.add(node)
            elif element.tag == "way" and "crossing" in (tags.get("footway"), tags.get("cycleway"), tags.get("path")):
                for node in element.findall("nd"):
                    self._crossings[node.get("ref", "")].add(element.get("id", ""))
            elif element.tag == "way" and "highway" in tags:
                level = tuple(tags.get(key, "") for key in ("layer", "bridge", "tunnel"))
                self._street[element.get("id", "")] = (tags.get("name", ""), level)
        on_net = _on_net(places, net.location)
        # The nodes of each kind, with those of them that have a place in the network, and a tree of these places.
        self._kinds = {}
        for kind, nodes in (("stop line", stop_lines), ("rail", rail), ("crossing", set(self._crossings))):
            placed = sorted(nodes & set(on_net))
            self._kinds[kind] = (nodes, placed, STRtree([Point(on_net[node]) for node in placed]))

    def _held(self, kind: str, nodes: Iterable[str], area: Any, within_m: float = 1.0) -> set[str]:
        """The map nodes of a kind that are in some nodes of the network, by their number or by their place."""
        wanted, placed, tree = self._kinds[kind]
        return (wanted & {number for node in nodes for number in re.findall(r"\d+", node)}
                | {placed[int(index)] for index in tree.query(area, predicate="dwithin", distance=within_m)})

    def stop_line(self, nodes: Iterable[str], area: Any) -> bool:
        """Whether the map draws a stop line there. Without a map every light counts as if it had one."""
        return not self.known or bool(self._held("stop line", nodes, area))

    def rail(self, nodes: Iterable[str], area: Any) -> bool:
        return bool(self._held("rail", nodes, area, _RAIL_M))

    def crossings(self, nodes: Iterable[str], area: Any) -> set[str]:
        """The foot crossings that lead over the nodes of a light."""
        return {crossing for node in self._held("crossing", nodes, area) for crossing in self._crossings[node]}

    def streets(self, roads: Iterable[str]) -> set[tuple[str, tuple[str, ...]]]:
        """The named streets of some roads, each with its level."""
        return {street for road in roads if (street := self._street.get(road.lstrip("-").split("#")[0], ("", ())))[0]}


def _on_net(places: Mapping[str, tuple[float, float]], location: Mapping[str, str]) -> dict[str, tuple[float, float]]:
    """Map coordinates in those of a network, or nothing when the network has no projection."""
    projection = location.get("projParameter", "!")
    if not places or projection in {"!", "-", "."}:
        return {}
    from pyproj import Transformer

    shift_x, shift_y = map(float, location.get("netOffset", "0,0").split(","))
    nodes = list(places)
    xs, ys = Transformer.from_crs("EPSG:4326", projection, always_xy=True).transform(
        [places[node][0] for node in nodes], [places[node][1] for node in nodes])
    return {node: (x + shift_x, y + shift_y) for node, x, y in zip(nodes, xs, ys)}


class _Groups:
    """Lights that go together (a disjoint-set forest)."""

    def __init__(self, members: Iterable[str]) -> None:
        self._parent = {member: member for member in members}

    def find(self, member: str) -> str:
        while self._parent[member] != member:
            self._parent[member] = self._parent[self._parent[member]]
            member = self._parent[member]
        return member

    def join(self, one: str, other: str) -> None:
        one, other = self.find(one), self.find(other)
        if one != other:
            self._parent[max(one, other)] = min(one, other)

    def groups(self) -> list[list[str]]:
        rows: dict[str, list[str]] = defaultdict(list)
        for member in sorted(self._parent):
            rows[self.find(member)].append(member)
        return [lights for lights in rows.values() if len(lights) > 1]


def _areas(net: _Net) -> dict[str, Any]:
    """The outline of each light: the shapes of its nodes."""
    from shapely.geometry import LineString, Point, Polygon
    from shapely.ops import unary_union

    def shape(points: list[tuple[float, float]]) -> Any:
        area = Polygon(points).buffer(0) if len(points) > 2 else LineString(points) if len(points) == 2 else Point(points[0])
        return Point(points[0]) if area.is_empty else area

    return {tl: unary_union([shape(net.outline[node]) for node in net.nodes(tl)]) for tl in net.lights}


class _Near:
    """Which lights of a network are near each other, and the groups that follow from it."""

    def __init__(self, net: _Net, osm_file: Path | None, near_m: float) -> None:
        from shapely import STRtree

        self.net, self.near_m, self.areas, self._map = net, near_m, _areas(net), _Map(osm_file, net)
        plain = net.open_state
        tree = STRtree([self.areas[tl] for tl in net.lights])
        # Metres between two lights, outline to outline or along the road, where they are near.
        self.metres: dict[str, dict[str, float]] = {tl: {} for tl in net.lights}
        for tl in net.lights:
            for number in tree.query(self.areas[tl], predicate="dwithin", distance=near_m):
                other = net.lights[int(number)]
                if other != tl:
                    self.metres[tl][other] = float(self.areas[tl].distance(self.areas[other]))
        # The lights met first after each, and those that cars reach past plain lights at most.
        self._first = {tl: {other: far for other, (far, _edge) in net.after(tl, max(REACH_M, near_m), lambda _tl: False).items()
                            if other in self.metres} for tl in net.lights}
        self._onward = {tl: set(net.after(tl, ROAD_M, plain.__contains__)) for tl in net.lights}
        self._before: dict[str, set[str]] = defaultdict(set)
        for tl, rows in self._first.items():
            for other, far in rows.items():
                self._before[other].add(tl)
                if far <= near_m:
                    self.metres[tl][other] = self.metres[other][tl] = min(far, self.metres[tl].get(other, far))
        self.pairs: list[tuple[str, str]] = []
        self.other_cycle: list[tuple[str, str]] = []
        self.two_junctions: list[tuple[str, str]] = []
        for tl, other in net.linked(net.lights):
            apart, both_ways = self.areas[tl].distance(self.areas[other]), tl in self._onward[other] and other in self._onward[tl]
            if apart <= TOUCH_M or apart <= PIECES_M and not both_ways:
                (self.pairs if net.cycle(tl) == net.cycle(other) else self.other_cycle).append((tl, other))
            elif other in self.metres[tl]:
                self.two_junctions.append((tl, other))

    def _connected(self, tl: str, other: str) -> bool:
        """Whether two lights, one of them plain, stand at one place and not only near each other."""
        net, areas = self.net, self.areas
        return (other in self._onward[tl] or tl in self._onward[other]
                or bool(self._map.streets(net.roads(tl)) & self._map.streets(net.roads(other)))
                or bool(self._map.crossings(net.nodes(tl), areas[tl]) & self._map.crossings(net.nodes(other), areas[other])))

    def groups(self, pairs: Iterable[tuple[str, str]]) -> tuple[list[list[str]], list[dict[str, Any]]]:
        """The lights that go together when these pairs of junction lights do, and the plain lights left as they are."""
        net, plain, groups = self.net, self.net.open_state, _Groups(self.net.lights)
        left_open: list[dict[str, Any]] = []
        for tl, other in pairs:
            groups.join(tl, other)
        junction = {tl: groups.find(tl) for tl in net.lights if tl not in plain}
        alone = []
        for tl in sorted(plain):
            beside = sorted((far, other) for other, far in self.metres[tl].items() if other in junction)
            near = [(far, other) for far, other in beside if self._connected(tl, other)]
            if self._map.rail(net.nodes(tl), self.areas[tl]):
                left_open.append({"light": tl, "near": near[0][1] if near else None, "reason": "on_a_railway"})
                continue
            if not near:
                if beside:
                    left_open.append({"light": tl, "near": beside[0][1], "metres": round(beside[0][0], 1), "reason": "not_connected"})
                else:
                    alone.append(tl)
                continue
            far, other = near[0]
            own = {light for light, root in junction.items() if root == junction[other]}
            # Another light follows that neither belongs to the junction nor stands near it.
            follows = sorted(light for light in self._first[tl] if light not in own and other not in self.metres[light])
            if (follows and self._before[tl] & own and not own & set(self._first[tl])
                    and self._map.stop_line(net.nodes(tl), self.areas[tl])):
                left_open.append({"light": tl, "near": other, "metres": round(far, 1), "before": follows,
                                  "reason": "a_stop_line_of_its_own_before_another_light"})
            else:
                groups.join(tl, other)
        for number, tl in enumerate(alone):
            for other in alone[number + 1:]:
                if other in self.metres[tl] and self._connected(tl, other):
                    groups.join(tl, other)
        return groups.groups(), left_open


class _Between(NamedTuple):
    """Two lights with roads between them, for every number of seconds that the first light starts later than the second."""

    # Each way over both stop lines: how many seconds of its green are of use (``_ways``), and how long the green is.
    ways: list[tuple[Any, int]]
    # How many greens of the two find no second in which the other light follows the cars too: they could not get longer.
    stuck: Any

    def lacks(self) -> Any:
        """The seconds that the ways lack to ``KEPT`` of what two clocks that know nothing of each other give them, all together."""
        import numpy as np

        return sum((np.maximum(KEPT * useful.mean() - useful, 0.0) for useful, _green in self.ways), np.zeros(len(self.stuck)))

    def unserved(self) -> Any:
        """How far the ways are from having all their green; a way with little of it counts more than two with half of theirs."""
        import numpy as np

        return sum(((1.0 - useful / green) ** 2 for useful, green in self.ways), np.zeros(len(self.stuck)))

    def worst(self, later: int) -> tuple[float, float] | None:
        """For the way that fares worst the share of its green that is of use, on two clocks and on one."""
        return min(((float(useful.mean() / green), float(useful[later] / green)) for useful, green in self.ways), key=lambda row: row[1], default=None)


def _by_second(stages: list[_Stage]) -> list[int]:
    """Which stage runs in each second of the cycle."""
    return [number for number, stage in enumerate(stages) for _ in range(round(stage.seconds))]


def _ways(net: _Net, start: str, end: str, edge_id: str, metres: float, feeding: set[int], later: int) -> Iterator[tuple[Any, int]]:
    """The ways over two stop lines: from a road into light ``start``, along ``edge_id``, out of light ``end`` into another road.

    A second of the first green is of use when a car that starts in it finds the second light open, or finds room before it: one car for every
    ``CAR_M``, one every ``CAR_S`` seconds. Yields these seconds for every shift of the two lights, and the length of the green. ``later``
    is 1 if the shift is that of ``start`` and -1 if it is that of ``end``."""
    import numpy as np

    cycle, room_s = net.cycle(start), CAR_S * max(metres / CAR_M, 1.0)
    arrive = np.arange(cycle) + round(START_S + metres / SPEED_MPS)
    into: dict[str, set[int]] = defaultdict(set)
    out: dict[str, set[int]] = defaultdict(set)
    for index in feeding:
        for link in net.links[start][index]:
            if link.car:
                into[link.start].add(index)
    for index, rows in net.links[end].items():
        for link in rows:
            if link.start == edge_id and link.car:
                out[link.end].add(index)

    def green(tl: str, links: set[int]) -> Any:
        stages = net.stages(tl)
        return np.array([any(stages[number].state[index] in _GREEN for index in links) for number in _by_second(stages)])

    for _road, before in sorted(into.items()):
        starts = green(start, before)
        for _exit, behind in sorted(out.items()):
            goes_on = green(end, behind)
            if starts.any() and not goes_on.all():
                both = np.array([int((starts & goes_on[(arrive + later * seconds) % cycle]).sum()) for seconds in range(cycle)])
                yield both + np.minimum(room_s, starts.sum() - both), int(starts.sum())


def _between(net: _Net, pair: tuple[str, str]) -> _Between:
    import numpy as np

    cycle, ways = net.cycle(pair[0]), []
    for start, end, later in ((*pair, 1), (*pair[::-1], -1)):
        feeding: dict[str, tuple[float, set[int]]] = {}
        for index, rows in net.links[start].items():
            for link in rows:
                hit = net.ahead([link.end], start, ROAD_M, net.open_state.__contains__).get(end) if link.car else None
                if hit is not None:
                    metres, indices = feeding.setdefault(hit[1], (hit[0], set()))
                    indices.add(index)
        for edge_id, (metres, indices) in sorted(feeding.items()):
            ways += _ways(net, start, end, edge_id, metres, indices, later)
    stuck = np.zeros(cycle)
    for tl, other, later in ((*pair, 1), (*pair[::-1], -1)):
        running, following = np.array(_by_second(net.stages(tl))), np.array([
            net.stages(other)[number].longest > net.stages(other)[number].shortest for number in _by_second(net.stages(other))])
        for number, stage in enumerate(net.stages(tl)):
            if stage.longest > stage.shortest:
                at = np.flatnonzero(running == number)
                stuck += [not following[(at + later * seconds) % cycle].any() for seconds in range(cycle)]
    return _Between(ways, stuck)


def _shifts(lights: list[str], between: Mapping[tuple[str, str], _Between], cycle: int) -> dict[str, int]:
    """By how many seconds each light of a group starts later: no way may lack green against two clocks, then as few greens as can be
    that could not get longer, then the ways that fare worst get the most.

    In steps of a second, or wider ones where so many lights hang together that the tables would get too large."""
    return next(shift for step in range(1, cycle + 1) if (shift := _best_shifts(lights, between, cycle, step)) is not None)


def _best_shifts(lights: list[str], between: Mapping[tuple[str, str], _Between], cycle: int, step: int) -> dict[str, int] | None:
    """The best of all combinations. How a pair fares depends on the difference of its shifts alone, so one light after the other can be
    taken out, with its best start for every start of its neighbours."""
    import numpy as np

    starts = np.arange(0, cycle, step)
    tables = []
    for pair, row in between.items():
        cost = np.round(row.lacks(), 6) * 1e7 + row.stuck * 1e4 + row.unserved() * 100.0
        tables.append((pair, cost[(starts[:, None] - starts[None, :]) % cycle]))
    taken = []
    for _ in lights[1:]:
        around = {tl: {name for names, _table in tables if tl in names for name in names} - {tl}
                  for tl in lights[1:] if tl not in {row[0] for row in taken}}
        tl = min(around, key=lambda name: (len(around[name]), name))
        names = sorted(around[tl])
        if len(starts) ** (len(names) + 1) > _TABLE_LIMIT:
            return None
        at = dict(zip([*names, tl], np.ogrid[tuple(slice(len(starts)) for _name in (*names, tl))]))
        total = np.zeros((len(starts),) * len(at))
        for own, table in tables:
            if tl in own:
                total = total + table[tuple(at[name] for name in own)]
        total = np.round(total, 4)
        taken.append((tl, names, total.argmin(axis=-1)))
        tables = [row for row in tables if tl not in row[0]] + [(tuple(names), total.min(axis=-1))]
    chosen = {lights[0]: 0}
    for tl, names, best in reversed(taken):
        chosen[tl] = int(best[tuple(chosen[name] for name in names)])
    return {tl: int(starts[chosen[tl]]) for tl in lights}


def _side_by_side(stages: Mapping[str, list[_Stage]], shift: Mapping[str, int]) -> tuple[list[_Stage], list[tuple[str, float]]]:
    """The stages of several lights that run at the same time, as the stages of one, and the greens that can no longer get longer.

    A joint stage lasts while none of them changes, and it follows the cars where all of them do. Its shortest green is the part
    that it is of each light's stage. What a light may add to a stage goes into the last joint stage of it that follows the cars,
    so no light's longest green gets shorter as long as there is one. SUMO does not lengthen a stage for a lane whose cars have the next light of the
    group at red: they could only fill the road before it."""
    seconds = {tl: _by_second(rows) for tl, rows in stages.items()}
    cycle = len(next(iter(seconds.values())))
    joint: list[tuple[int, tuple[int, ...]]] = []
    for at in range(cycle):
        now = tuple(seconds[tl][(at - shift[tl]) % cycle] for tl in stages)
        joint[-1:] = [(joint[-1][0] + 1, now)] if joint and joint[-1][1] == now else [*joint[-1:], (1, now)]
    parts = [[stages[tl][number] for tl, number in zip(stages, numbers)] for _length, numbers in joint]
    follows = [all(part.longest > part.shortest for part in row) for row in parts]
    more, stuck = [0.0] * len(joint), []
    for place, (tl, rows) in enumerate(stages.items()):
        for number, stage in enumerate(rows):
            pieces = [index for index, (_length, numbers) in enumerate(joint) if numbers[place] == number]
            # A stage that runs over the end of the cycle starts after the first gap.
            start = next((at for at, index in enumerate(pieces) if at and index > pieces[at - 1] + 1), 0)
            growing = [index for index in pieces[start:] + pieces[:start] if follows[index]]
            if growing:
                more[growing[-1]] = max(more[growing[-1]], stage.longest - stage.seconds)
            elif stage.longest > stage.shortest:
                stuck.append((tl, stage.seconds))
    return [_Stage(length, "".join(part.state for part in row),
                   min(length, max(1, math.ceil(max(part.shortest * length / part.seconds for part in row)))) if grows else length,
                   length + extra) for (length, _numbers), row, grows, extra in zip(joint, parts, follows, more)], stuck


class _Joint(NamedTuple):
    """One program for several lights: the controller that stays is the first; ``base`` is the number of each light's first link."""

    base: dict[str, int]
    junctions: list[str]
    stages: list[_Stage]
    shift: dict[str, int]
    # For each pair of junction lights with a road between them, and by how many seconds the first starts later than the second.
    roads: dict[tuple[str, str], tuple[_Between, int]]
    # Light and seconds of the greens that no longer follow the cars.
    stuck: list[tuple[str, float]]


def _joint_program(net: _Net, lights: list[str]) -> _Joint:
    plain = [tl for tl in lights if tl in net.open_state]
    junctions = sorted(set(lights) - set(plain), key=lambda tl: (-len(net.links[tl]), tl))
    # Beside a junction its crossings are open all the time. Alone they change together in the program with the most green for
    # cars, and one that is never red stays so.
    always = [tl for tl in plain if junctions or net.open_s(tl) >= net.cycle(tl)]
    changing = sorted(set(plain) - set(always), key=lambda tl: (-net.open_s(tl), tl))
    order = [*junctions, *changing, *always]
    base, width = {}, 0
    for tl in order:
        base[tl] = width
        width += len(net.stages(tl)[0].state)
    stages, shift, roads, stuck = net.stages(order[0]), {}, {}, []
    if len(junctions) > 1:
        between = {pair: _between(net, pair) for pair in net.linked(junctions)}
        shift = _shifts(junctions, between, net.cycle(order[0]))
        roads = {(one, other): (row, (shift[one] - shift[other]) % len(row.stuck)) for (one, other), row in between.items()}
        stages, stuck = _side_by_side({tl: net.stages(tl) for tl in junctions}, shift)
    rows = []
    for stage in stages:
        letters = [stage.state]
        for tl in changing[1:]:
            lead = {stage.state[index] for index in net.links[changing[0]]}
            letters.append(net.open_state[tl] if lead <= _GREEN else ("y" if lead & set("yYu") else "r") * len(net.open_state[tl]))
        letters += [net.open_state[tl] for tl in always if tl != order[0]]
        rows.append(stage._replace(state="".join(letters)))
    return _Joint(base, junctions, rows, shift, roads, stuck)


def _width(areas: Iterable[Any]) -> float:
    """The widest distance across some outlines."""
    from shapely.ops import unary_union

    hull = unary_union(list(areas)).convex_hull
    points = list(getattr(hull, "exterior", hull).coords)
    return max(math.dist(one, other) for one in points for other in points)


def _write(net: _Net, programs: list[_Joint], net_file: Path, output: Path) -> None:
    """Write a copy of a network in which each of these programs is the one light of its lights."""
    from .xml_stream import rewrite_indented

    moved = {tl: (next(iter(row.base)), row) for row in programs for tl in row.base}

    def edit(_index: int, element: ET.Element) -> ET.Element | None:
        tl = element.get("tl") if element.tag == "connection" else element.get("id") if element.tag == "tlLogic" else None
        if tl not in moved:
            return element
        lead, row = moved[tl]
        if element.tag == "connection":
            element.set("tl", lead)
            element.set("linkIndex", str(row.base[tl] + int(element.get("linkIndex", "0"))))
            return element
        if tl != lead:
            return None
        if row.shift:
            for phase in element.findall("phase"):
                element.remove(phase)
            for stage in row.stages:
                follows = {"minDur": f"{stage.shortest:g}", "maxDur": f"{stage.longest:g}"} if stage.longest > stage.shortest else {}
                ET.SubElement(element, "phase", duration=f"{stage.seconds:g}", state=stage.state, **follows)
        else:
            for phase, stage in zip(element.findall("phase"), row.stages):
                phase.set("state", stage.state)
        for light in row.base:
            ET.SubElement(element, "param", key=f"{_LIGHT}{light}", value=" ".join(sorted(net.nodes(light))))
        if row.junctions:
            # A lane that is always open would keep a stage of the junction going.
            for lane in sorted({link.lane for light in set(row.base) - set(row.junctions) for links in net.links[light].values() for link in links}):
                ET.SubElement(element, "param", key=lane, value="NO_DETECTOR")
        return element

    output.parent.mkdir(parents=True, exist_ok=True)
    if output.resolve() != net_file.resolve():
        copy_file_atomic(net_file, output)
    rewrite_indented(output, edit)


def one_light_per_junction(net_file: Path, osm_file: Path | None, output: Path, *, near_m: float = NEAR_M) -> dict[str, Any]:
    """Write a copy of a network for cars in which the lights of one junction are one light, and say what was done.

    Only ``tlLogic`` elements and the ``tl`` and ``linkIndex`` of connections change; roads, lanes, turns and the network given
    stay as they are. Nothing is written when no two lights belong together.
    """
    net = _Net(Path(net_file))
    near = _Near(net, osm_file, near_m)
    pairs, no_help = near.pairs, []
    while True:
        groups, left_open = near.groups(pairs)
        programs = [_joint_program(net, lights) for lights in groups]
        missing: dict[str, float] = defaultdict(float)
        for row in programs:
            for pair, (road, later) in row.roads.items():
                if (seconds := float(road.lacks()[later])) > 1e-6:
                    for tl in pair:
                        missing[tl] += seconds
        if not missing:
            break
        # The light that fits least keeps its own clock.
        alone = max(missing, key=lambda tl: (round(missing[tl], 6), tl))
        no_help += [pair for pair in pairs if alone in pair]
        pairs = [pair for pair in pairs if alone not in pair]
    # Two lights can still stand under one controller through a third one between them.
    joint = {tl: number for number, row in enumerate(programs) for tl in row.base}
    apart = [(tl, other) for tl, other in near.two_junctions if joint.get(tl, tl) != joint.get(other, other)]
    left_open += [{"light": tl, "near": other, "metres": round(near.metres[tl][other], 1), "reason": reason}
                  for rows, reason in ((apart, "maybe_two_junctions"), (near.other_cycle, "another_cycle"),
                                       (no_help, "one_clock_does_not_help")) for tl, other in rows]
    wide = {next(iter(row.base)): round(width) for row in programs if (width := _width(near.areas[tl] for tl in row.base)) > WIDE_M}
    report = {
        "status": "measured" if programs else "no_effect", "file": None, "near_m": near_m, "lights_before": len(net.lights),
        "lights_after": len(net.lights) - sum(len(row.base) - 1 for row in programs), "controllers_joined": len(programs),
        "lights_open_in_every_stage": sum(len(row.base) - len(row.junctions) for row in programs if row.junctions),
        "junction_lights_together": [
            {"controller": next(iter(row.base)), "starts_later_by_s": row.shift,
             "green_of_use_on_the_way_that_fares_worst": {
                 " - ".join(pair): {"two_clocks": round(worst[0], 2), "one_clock": round(worst[1], 2)}
                 for pair, (road, later) in row.roads.items() if (worst := road.worst(later))},
             "greens_that_no_longer_follow_the_cars": [{"light": tl, "seconds": seconds} for tl, seconds in row.stuck]}
            for row in programs if row.shift][:_ROW_LIMIT],
        "wider_than_m": {"limit": WIDE_M, "controllers": wide}, "left_open_count": len(left_open), "left_open": left_open[:_ROW_LIMIT],
        "not_touched": net.untouched[:_ROW_LIMIT],
        "claim_boundary": "Which lights belong together is read from distances, street names and the map's stop lines; the greens are "
                          "netconvert's plan. Neither is a record of the real controllers. A light that is open in every stage "
                          "stops nobody."}
    if not programs:
        return report
    _write(net, programs, Path(net_file), Path(output))
    return report | {"file": str(output)}


def _take_apart(net: _Net, net_file: Path, output: Path) -> None:
    """Write a copy in which each light that was put under another controller is a light of its own again, for netconvert to plan."""
    from .xml_stream import DirectChildren, element_bytes, read_blocks

    light_at = {node: light for lights in net.together.values() for light, nodes in lights.items() for node in nodes}
    with output.open("wb") as handle, net_file.open("rb") as original:
        stream = DirectChildren(read_blocks(original))
        end = b""
        for element in stream:
            if not end:
                head = ET.tostring(ET.Element(stream.root.tag, stream.root.attrib), short_empty_elements=False)
                end = head[head.rindex(b"</"):]
                handle.write(head[:-len(end)])
            if element.tag == "connection" and element.get("tl") in net.together:
                start = element.get("from", "")
                # A foot crossing starts at a walking area, ``:node_w0``.
                node = net.ends[start][1] if start in net.ends else start[1:].rpartition("_")[0]
                element.set("tl", light_at.get(node, element.get("tl", "")))
            elif element.tag == "tlLogic" and element.get("id") in net.together:
                # The numbers of the links stay, so each light gets the joint program until it has its own.
                for light in net.together[element.get("id", "")]:
                    own = ET.Element(element.tag, {**element.attrib, "id": light})
                    own.extend(element.findall("phase"))
                    handle.write(element_bytes(own))
                continue
            handle.write(element_bytes(element))
        handle.write(end)


def plan_lights_again(net_file: Path, output: Path, *, timeout_seconds: float) -> CommandResult:
    """Let netconvert plan every program of a network again (``--tls.rebuild``), also where lights were put together.

    netconvert would make one program of many stages for all nodes of a joint controller. So it plans each light by itself, then
    the same lights go together again, with the new programs."""
    net_file, output = Path(net_file).resolve(), Path(output).resolve()
    net, apart = _Net(net_file), output.with_name(output.name + ".apart.xml")
    if net.together:
        _take_apart(net, net_file, apart)
    try:
        result = run_command(["netconvert", "--sumo-net-file", str(apart if net.together else net_file), "--tls.rebuild", "true",
                              "--output-file", str(output)], cwd=output.parent, timeout_seconds=timeout_seconds)
    finally:
        apart.unlink(missing_ok=True)
    if net.together and result.status == "pass" and output.is_file():
        again = _Net(output)
        groups = [[light for light in lights if light in again.lights] for lights in net.together.values()]
        _write(again, [_joint_program(again, lights) for lights in groups if len(lights) > 1], output, output)
    return result


def settle_waiting_places(net_file: Path, *, timeout_seconds: float) -> dict[str, Any]:
    """Look once more, in a network for cars alone, at who waits inside a junction (``car_network.waiting``).

    netconvert decides that anew whenever it plans the lights and adds places that no step before has seen: 6, 13 and 25 in Hamburg,
    Zurich and Ingolstadt (January 2027). Cars with green drove into who waited at 2, 3 and 7 of them. The file is written again only if
    every link, light and program, and every row that says who gives way (``prohibition``), stays as it is."""
    from .car_network import _FAILURES
    from .car_network.model import Net, classes_of
    from .car_network.waiting import clear_the_waiting_places

    def programs_and_rights(root: ET.Element) -> tuple[dict[str, Any], list[dict[str, str]]]:
        return ({logic.get("id", ""): (dict(logic.attrib), [(part.tag, dict(part.attrib)) for part in logic]) for logic in root.iter("tlLogic")},
                [dict(row.attrib) for row in root.iter("prohibition")])

    net_file = Path(net_file).resolve()
    work = net_file.with_name(net_file.name + ".waiting.net.xml")
    try:
        net = Net(net_file, work, timeout_seconds)
        if any(not classes_of(lane) for edge in net.root.findall("edge") if edge.get("function") != "internal" for lane in edge.findall("lane")):
            return {"status": "no_effect", "reason": "the_network_has_lanes_for_walkers_or_cycles"}
        before = programs_and_rights(net.root)
        report = clear_the_waiting_places(net)
        if report["status"] != "measured":
            return report
        if programs_and_rights(net.root) != before:
            return {**report, "status": "blocked", "reason": "a_program_or_a_prohibition_changed"}
        net.tree.write(work, encoding="utf-8", xml_declaration=True)
        work.replace(net_file)
    except _FAILURES as error:
        work.unlink(missing_ok=True)
        return {"status": "blocked", "reason": "the_waiting_places_could_not_be_settled", "error": repr(error)[:400]}
    return report
