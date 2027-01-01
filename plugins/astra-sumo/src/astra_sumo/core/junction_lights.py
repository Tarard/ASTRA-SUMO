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

Two lights are near each other when at most ``NEAR_M`` lie between the outlines of their nodes, or along the road from one to the
stop line of the other. Then:

1. Junction lights near each other go under one controller when cars drive from one to the other, over at most ``ROAD_M`` and past
   plain lights at most. Each keeps the stages netconvert planned for it, and they still follow the cars. They are shifted
   against each other so that the roads between them are open while cars are fed into them: on every such road in the group fewer
   cars must arrive at red than with two clocks. A light for which no shift does that keeps its own clock.
2. A plain light goes to the nearest junction light and is open in every stage: the junction's own stop line stops the cars. The
   light stays in the network, for a program that knows when people cross. It stops nobody until then.
3. Plain lights near each other without a junction light near them go under one controller and change together, in the program that
   gives cars the most green. One that never stops anyone stays open.

A road that only passes close by is no part of the junction. In (2) and (3) roads of at most ``ROAD_M`` must lead from one light to
the other, whichever way they may be driven (a slip lane and the other side of the street are one-way roads), or both stand on a
street of the same name on the same level.

Left as it is, and listed in ``left_open`` with the reason:

- a plain light whose cars come out of the junction, that has a stop line of its own on the map (``highway=traffic_signals``),
  while a light that is not the junction's follows within ``REACH_M``: the map does not say to which of the two it belongs, and
  two real controllers in one light are a fault as well;
- a plain light where the road crosses tram or railway tracks (a crossing that the map marks): a tram is no walker;
- a plain light near a junction to which no such road leads;
- two junction lights with different cycles, or for which one clock does not help.

``plan_lights_again`` is for a network whose programs netconvert has to plan anew: it takes the lights apart for that run.

``NEAR_M`` is the distance at which the build joins signals anyway (``tls_join_distance_m``). It was held against two registers of
real controllers, Hamburg and Ingolstadt, and is a fitted value: in Hamburg 36 m would already join two real controllers.
Nothing here says what the real programs are.
"""
from __future__ import annotations

import heapq
import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from .artifact_io import copy_file_atomic
from .command_runner import CommandResult, run_command

NEAR_M = 35.0
ROAD_M = 3 * NEAR_M
REACH_M = 60.0
# A group wider than this is named: the build joins no nodes over a wider place either (split_junctions.SPLIT_SPAN_M).
WIDE_M = 75.0
# A car needs about this long to react, and drives about this fast over the few metres between two lights.
START_S = 2.0
SPEED_MPS = 10.0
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
        self.beside: dict[str, list[tuple[str, float]]] = defaultdict(list)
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
                if open_lanes := [lane.get("id", "") for lane in lanes if cars(lane.attrib)]:
                    car_lanes.update(open_lanes)
                    for one, other in (self.ends[edge_id], self.ends[edge_id][::-1]):
                        self.beside[one].append((other, self.length[edge_id]))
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

    def around(self, tl: str, limit: float, lights_at: Mapping[str, set[str]]) -> set[str]:
        """The lights to which roads lead from this one, whichever way they may be driven, past plain lights at most."""
        found: set[str] = set()
        seen: set[str] = set()
        queue = [(0.0, node) for node in sorted(self.nodes(tl))]
        while queue:
            metres, node = heapq.heappop(queue)
            if node in seen:
                continue
            seen.add(node)
            found |= (here := lights_at.get(node, set()) - {tl})
            if here - set(self.open_state):
                continue
            for following, length in self.beside.get(node, ()):
                if metres + length <= limit:
                    heapq.heappush(queue, (metres + length, following))
        return found


class _Map:
    """What the map says about a light: its stop line, a railway, and the names and levels of its roads."""

    def __init__(self, osm_file: Path | None, net: _Net) -> None:
        from .osm_network import _completed_elements, _open_xml

        self.known = osm_file is not None
        self._stop_lines: set[str] = set()
        self._rail: set[str] = set()
        self._street: dict[str, tuple[str, tuple[str, ...]]] = {}
        places: dict[str, tuple[float, float]] = {}
        for element in _completed_elements(_open_xml(Path(osm_file), "rt")) if osm_file is not None else ():
            tags = {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag")}
            if element.tag == "node" and (tags.get("highway") == "traffic_signals" or tags.get("railway") in _RAIL):
                (self._rail if tags.get("railway") in _RAIL else self._stop_lines).add(element.get("id", ""))
                places[element.get("id", "")] = (float(element.get("lon", "0")), float(element.get("lat", "0")))
            elif element.tag == "way" and "highway" in tags:
                level = tuple(tags.get(key, "") for key in ("layer", "bridge", "tunnel"))
                self._street[element.get("id", "")] = (tags.get("name", ""), level)
        self._places = _on_net(places, net.location)

    def _holds(self, wanted: set[str], nodes: Iterable[str], area: Any, within_m: float = 1.0) -> bool:
        """Whether one of some map nodes is in a node of the network, by its number or by its place."""
        from shapely.geometry import Point

        return any(wanted & set(re.findall(r"\d+", node)) for node in nodes) or any(
            area.distance(Point(self._places[node])) <= within_m for node in wanted if node in self._places)

    def stop_line(self, nodes: Iterable[str], area: Any) -> bool:
        """Whether the map draws a stop line there. Without a map every light counts as if it had one."""
        return not self.known or self._holds(self._stop_lines, nodes, area)

    def rail(self, nodes: Iterable[str], area: Any) -> bool:
        return self._holds(self._rail, nodes, area, _RAIL_M)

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
        # The lights met first after each, and those a road leads to past plain lights at most.
        self._first = {tl: {other: far for other, (far, _edge) in net.after(tl, max(REACH_M, near_m), lambda _tl: False).items()
                            if other in self.metres} for tl in net.lights}
        lights_at: dict[str, set[str]] = defaultdict(set)
        for tl in net.lights:
            for node in net.nodes(tl):
                lights_at[node].add(tl)
        self._around = {tl: net.around(tl, ROAD_M, lights_at) for tl in plain}
        self._before: dict[str, set[str]] = defaultdict(set)
        for tl, rows in self._first.items():
            for other, far in rows.items():
                self._before[other].add(tl)
                if far <= near_m:
                    self.metres[tl][other] = self.metres[other][tl] = min(far, self.metres[tl].get(other, far))
        near = [(tl, other) for tl, other in net.linked(net.lights) if other in self.metres[tl]]
        self.pairs = [pair for pair in near if net.cycle(pair[0]) == net.cycle(pair[1])]
        self.other_cycle = [pair for pair in near if pair not in self.pairs]

    def _one_street(self, tl: str, other: str) -> bool:
        return other in self._around[tl] or bool(self._map.streets(self.net.roads(tl)) & self._map.streets(self.net.roads(other)))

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
            near = [(far, other) for far, other in beside if self._one_street(tl, other)]
            if self._map.rail(net.nodes(tl), self.areas[tl]):
                left_open.append({"light": tl, "near": near[0][1] if near else None, "reason": "on_a_railway"})
                continue
            if not near:
                if beside:
                    left_open.append({"light": tl, "near": beside[0][1], "metres": round(beside[0][0], 1), "reason": "no_road_between"})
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
                if other in self.metres[tl] and self._one_street(tl, other):
                    groups.join(tl, other)
        return groups.groups(), left_open


class _Between(NamedTuple):
    """Of the cars that two lights let into the roads between them, those that arrive at red at the other one.

    For every number of seconds that the first light starts later than the second, and for two clocks that know nothing of each
    other. A stream counts as one car in every second of its green."""

    by_shift: Any
    two_clocks: float
    cars: int

    def missing(self, at_red: Any) -> Any:
        """By how many cars one clock fails to be better than two: at least one car fewer must arrive at red."""
        return at_red - self.two_clocks + 1.0


def _by_second(stages: list[_Stage]) -> list[int]:
    """Which stage runs in each second of the cycle."""
    return [number for number, stage in enumerate(stages) for _ in range(round(stage.seconds))]


def _between(net: _Net, pair: tuple[str, str]) -> _Between:
    import numpy as np

    cycle = net.cycle(pair[0])
    by_shift, two_clocks, cars = np.zeros(cycle), 0.0, 0
    for start, end, sign in ((*pair, 1), (*pair[::-1], -1)):
        feeding: dict[str, tuple[float, set[int]]] = {}
        for index, rows in net.links[start].items():
            for link in rows:
                hit = net.ahead([link.end], start, ROAD_M, net.open_state.__contains__).get(end) if link.car else None
                if hit is not None:
                    metres, indices = feeding.setdefault(hit[1], (hit[0], set()))
                    indices.add(index)
        first, second = net.stages(start), net.stages(end)
        for edge_id, (metres, indices) in sorted(feeding.items()):
            lanes: dict[str, set[int]] = defaultdict(set)
            for index, rows in net.links[end].items():
                for link in rows:
                    if link.start == edge_id and link.car:
                        lanes[link.lane].add(index)
            let_in = np.array([sum(first[number].state[index] in _GREEN for index in indices) for number in _by_second(first)])
            shut = np.array([1.0 - sum(any(second[number].state[index] in _GREEN for index in lane) for lane in lanes.values()) / len(lanes)
                             for number in _by_second(second)])
            arrive = np.arange(cycle) + round(START_S + metres / SPEED_MPS)
            by_shift += [float(let_in @ shut[(arrive + sign * seconds) % cycle]) for seconds in range(cycle)]
            two_clocks += float(let_in.sum() * shut.mean())
            cars += int(let_in.sum())
    return _Between(by_shift, two_clocks, cars)


def _shifts(lights: list[str], between: Mapping[tuple[str, str], _Between], cycle: int) -> dict[str, int]:
    """By how many seconds each light of a group starts later: each pair better than with two clocks, then the fewest cars at red.

    In steps of a second, or wider ones where so many lights hang together that the tables would get too large."""
    return next(shift for step in range(1, cycle + 1) if (shift := _best_shifts(lights, between, cycle, step)) is not None)


def _best_shifts(lights: list[str], between: Mapping[tuple[str, str], _Between], cycle: int, step: int) -> dict[str, int] | None:
    """The best of all combinations. The cars at red of a pair depend on the difference of its shifts alone, so one light after the
    other can be taken out, with its best start for every start of its neighbours."""
    import numpy as np

    starts = np.arange(0, cycle, step)
    tables = []
    for pair, row in between.items():
        cost = np.round(np.maximum(row.missing(row.by_shift), 0.0), 6) * 1e6 + row.by_shift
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
        total = np.round(total, 6)
        taken.append((tl, names, total.argmin(axis=-1)))
        tables = [row for row in tables if tl not in row[0]] + [(tuple(names), total.min(axis=-1))]
    chosen = {lights[0]: 0}
    for tl, names, best in reversed(taken):
        chosen[tl] = int(best[tuple(chosen[name] for name in names)])
    return {tl: int(starts[chosen[tl]]) for tl in lights}


def _side_by_side(stages: Mapping[str, list[_Stage]], shift: Mapping[str, int]) -> list[_Stage]:
    """The stages of several lights that run at the same time, as the stages of one.

    A joint stage lasts while none of them changes. It follows the cars where all of them do: it takes of each light's shortest and
    longest green the part that it is of that light's stage. SUMO does not lengthen it for a lane whose cars have the next light
    of the group at red: they could only fill the road before it."""
    seconds = {tl: _by_second(rows) for tl, rows in stages.items()}
    cycle = len(next(iter(seconds.values())))
    joint: list[tuple[int, tuple[int, ...]]] = []
    for at in range(cycle):
        now = tuple(seconds[tl][(at - shift[tl]) % cycle] for tl in stages)
        joint[-1:] = [(joint[-1][0] + 1, now)] if joint and joint[-1][1] == now else [*joint[-1:], (1, now)]
    rows = []
    for length, numbers in joint:
        parts = [stages[tl][number] for tl, number in zip(stages, numbers)]
        shortest = longest = length
        if all(part.longest > part.shortest for part in parts):
            shortest = min(length, max(1, math.ceil(max(part.shortest * length / part.seconds for part in parts))))
            longest = max(length, math.floor(min(part.longest * length / part.seconds for part in parts)))
        rows.append(_Stage(length, "".join(part.state for part in parts), shortest, longest))
    return rows


class _Joint(NamedTuple):
    """One program for several lights: the controller that stays is the first; ``base`` is the number of each light's first link."""

    base: dict[str, int]
    junctions: list[str]
    stages: list[_Stage]
    shift: dict[str, int]
    # For each pair of junction lights with a road between them, and the cars at red on it on one clock.
    roads: dict[tuple[str, str], tuple[_Between, float]]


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
    stages, shift, roads = net.stages(order[0]), {}, {}
    if len(junctions) > 1:
        between = {pair: _between(net, pair) for pair in net.linked(junctions)}
        shift = _shifts(junctions, between, net.cycle(order[0]))
        roads = {(one, other): (row, float(row.by_shift[(shift[one] - shift[other]) % len(row.by_shift)]))
                 for (one, other), row in between.items()}
        stages = _side_by_side({tl: net.stages(tl) for tl in junctions}, shift)
    rows = []
    for stage in stages:
        letters = [stage.state]
        for tl in changing[1:]:
            lead = {stage.state[index] for index in net.links[changing[0]]}
            letters.append(net.open_state[tl] if lead <= _GREEN else ("y" if lead & set("yYu") else "r") * len(net.open_state[tl]))
        letters += [net.open_state[tl] for tl in always if tl != order[0]]
        rows.append(stage._replace(state="".join(letters)))
    return _Joint(base, junctions, rows, shift, roads)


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
            for pair, (road, one_clock) in row.roads.items():
                if (cars := road.missing(one_clock)) > 1e-6:
                    for tl in pair:
                        missing[tl] += cars
        if not missing:
            break
        # The light that fits least keeps its own clock.
        alone = max(missing, key=lambda tl: (round(missing[tl], 6), tl))
        no_help += [pair for pair in pairs if alone in pair]
        pairs = [pair for pair in pairs if alone not in pair]
    left_open += [{"light": tl, "near": other, "metres": round(near.metres[tl][other], 1), "reason": reason}
                  for rows, reason in ((near.other_cycle, "another_cycle"), (no_help, "one_clock_does_not_help")) for tl, other in rows]
    wide = {next(iter(row.base)): round(width) for row in programs if (width := _width(near.areas[tl] for tl in row.base)) > WIDE_M}
    report = {
        "status": "measured" if programs else "no_effect", "file": None, "near_m": near_m, "lights_before": len(net.lights),
        "lights_after": len(net.lights) - sum(len(row.base) - 1 for row in programs), "controllers_joined": len(programs),
        "lights_open_in_every_stage": sum(len(row.base) - len(row.junctions) for row in programs if row.junctions),
        "junction_lights_together": [
            {"controller": next(iter(row.base)), "starts_later_by_s": row.shift,
             "share_of_cars_let_in_that_arrive_at_red": {
                 " - ".join(pair): {"two_clocks": round(road.two_clocks / road.cars, 2), "one_clock": round(one_clock / road.cars, 2)}
                 for pair, (road, one_clock) in row.roads.items()}}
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
