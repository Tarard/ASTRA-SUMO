"""Compare a network before and after an edit and list what broke, without a picture and without a person reading it.

Two kinds of finding:

- A **fault** is wrong in the network after the edit and was not there before: a way from one road to another is lost,
  a road has no way in or out any more, a car link never gets green, the junction no longer knows that two streams cross,
  a stream loses much of its planned green. A declared road does not excuse a fault; only a line that expects it does.
- A **change** is any other difference at a road or signal that the declared list does not name. A line that is moved at
  one road can push the end of its neighbour, and that is what this finds.

Ways are followed through roads that only one of the two networks has, so a road cut in two or a junction joined from
several is no loss by itself. Pairs of crossing streams are followed the same way; a pair that cannot be compared is
named in the report. With the signal states of two drives (SUMO's ``SaveTLSSwitchStates``) the green shares and
cycles are compared as driven too: an actuated signal does not drive its plan.

Everything that SUMO 1.27.1 reads of a network and that changes how a car drives is compared, down to a connection's
``keepClear`` and the speed inside a junction. ``NOT_COMPARED`` says what is left out.

A pass says that nothing on this list broke. It does not say that the edit is right.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
import csv
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import lru_cache
import gzip
import math
from pathlib import Path
import re
import statistics
from typing import Any
import xml.etree.ElementTree as ET

from ..artifact_io import write_json_atomic
from ..candidate_contracts import file_sha256
from ..lane_joins import _root_attributes, read_lane_net, undrivable_paths
from ..osm_access import _permission_set
from ..split_junctions import _elements

# A stream that loses this many points of its green share, or half of it, is a fault.
GREEN_LOSS_POINTS = 15.0
CYCLE_FACTOR = 1.25
TURN_BACK_DEG = 150.0
LENGTH_TOLERANCE_M = 0.1
END_TOLERANCE_M = 1.0
SPEED_TOLERANCE_MPS = 0.1
# Inside a junction netconvert derives length and speed from the drawn bend, so they move a little with every rebuild.
INSIDE_LENGTH_TOLERANCE_M = 1.0
INSIDE_SPEED_TOLERANCE_MPS = 0.3
# The connected middle of the network is compared from this many roads on; a corridor may have none.
MIN_MIDDLE_ROADS = 20
STOPS_TOLD = 20

FAULT_CHECKS = (
    "way lost", "no way in any more", "no way out any more", "cut off from the network", "closed to cars",
    "lane leads nowhere", "own lanes cross", "car lanes parted", "path no car can drive", "light without a program",
    "program does not fit", "never green", "two crossing streams green", "crossing streams no longer give way",
    "planned green lost", "planned cycle longer", "driven green lost", "driven cycle longer")
_SCOPE_KINDS = ("road", "junction", "signal", "network")
NOT_COMPARED = (
    "Written by netconvert but not read by the simulation: connection pass, contPos, uncontrolled, speed, length, shape, "
    "allow, disallow, changeLeft and changeRight (their effect is in the lanes and rows of the junction, which are "
    "compared); lane endOffset, prefer and customShape; edge spreadType; junction radius, fringe, rightOfWay and customShape.",
    "Read, but nothing a car drives by: names, kilometre distance, params, drawn shapes and outlines, heights, crossings and "
    "walking areas.",
    "Read and left out: the shape of a road between its ends when its length stays the same, WAUT program switches, TAZ, and "
    "everything in additional files.")
CLAIM_BOUNDARY = (
    "Compares two networks and, when given, the signal states of two drives. A pass means that none of the listed faults "
    "is new and that nothing changed outside the declared list. It does not show that the edit is right, that traffic "
    "improves, or that a fault both networks share is absent.")

Fault = tuple[str, str, str]  # check, road, next road or signal
Stream = tuple[str, str]  # road, next road
Pair = tuple[Stream, Stream]
# What the junction's table says of a pair: whether it crosses, and whether the first or the second stream gives way.
CROSSES, FIRST_YIELDS, SECOND_YIELDS = 1, 2, 4
Ways = dict[str, dict[str, float]]


@dataclass(frozen=True)
class _Lane:
    car: bool
    speed: float
    length: float
    stop_offset: float
    shape: tuple[tuple[float, float], ...]
    settings: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class _Road:
    start: str
    end: str
    name: str
    lanes: tuple[_Lane, ...]
    settings: tuple[tuple[str, str], ...] = ()


@dataclass
class _Link:
    lane: int
    to: str
    to_lane: int
    via: str | None
    signal: str | None
    signal_index: int
    state: str
    index: int | None = None  # its row in the junction's table of crossing streams
    settings: dict[str, str] = field(default_factory=dict)
    inside_speed: float | None = None
    inside_length: float = 0.0


@dataclass(frozen=True)
class _InnerLane:
    car: bool
    speed: float
    length: float
    lane_change: str


@dataclass
class _Program:
    raw: tuple[Any, ...]
    phases: list[tuple[float, str]]

    @property
    def cycle(self) -> float:
        return sum(duration for duration, _ in self.phases)


@dataclass
class _Net:
    roads: dict[str, _Road] = field(default_factory=dict)
    links: dict[str, list[_Link]] = field(default_factory=dict)  # car links only
    programs: dict[str, _Program] = field(default_factory=dict)
    rows: dict[str, dict[str, int]] = field(default_factory=dict)  # junction: internal lane: row
    foes: dict[str, list[str]] = field(default_factory=dict)
    responses: dict[str, list[str]] = field(default_factory=dict)
    junction_types: dict[str, str] = field(default_factory=dict)
    settings: dict[tuple[str, str], str] = field(default_factory=dict)  # of the whole network
    fed_by: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    at_signal: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    car_roads: set[str] = field(default_factory=set)

    @staticmethod
    def _marked(rows: list[str], first: _Link, second: _Link) -> bool:
        return (first.index is not None and second.index is not None and first.index < len(rows)
                and rows[first.index][-1 - second.index] == "1")

    def cross(self, junction: str, first: _Link, second: _Link) -> bool:
        return self._marked(self.foes.get(junction, []), first, second)

    def gives_way(self, junction: str, first: _Link, second: _Link) -> bool:
        return self._marked(self.responses.get(junction, []), first, second)

    def planned_green(self, link: _Link) -> float:
        if not link.signal:
            return 100.0
        program = self.programs.get(link.signal)
        if program is None or not program.cycle:
            return 0.0
        green = sum(duration for duration, state in program.phases
                    if 0 <= link.signal_index < len(state) and state[link.signal_index] in "Gg")
        return 100.0 * green / program.cycle

    def ways(self, green: Callable[[_Link], float]) -> Ways:
        """Each road with the roads its car links lead into and the best green share of the links."""
        found: Ways = {}
        for road, links in self.links.items():
            targets = found.setdefault(road, {})
            for link in links:
                targets[link.to] = max(targets.get(link.to, -1.0), green(link))
        return found


@lru_cache(maxsize=None)
def _allows_cars(allow: str | None, disallow: str | None) -> bool:
    return "passenger" in _permission_set({key: value for key, value in (("allow", allow), ("disallow", disallow))
                                           if value is not None})


def _car(attributes: Mapping[str, str]) -> bool:
    return _allows_cars(attributes.get("allow"), attributes.get("disallow"))


def _stop_offset(element: ET.Element) -> float:
    """Metres by which a ``stopOffset`` sets the stop line for cars back."""
    return max((float(offset.get("value", "0")) for offset in element.findall("stopOffset")
                if _allows_cars(offset.get("vClasses"), offset.get("exceptions"))), default=0.0)


def _lane_change(attributes: Mapping[str, str]) -> str:
    """Whether a car may leave the lane to the left and to the right."""
    return " ".join(f"{side} {'yes' if _allows_cars(attributes.get(key), None) else 'no'}"
                    for side, key in (("left", "changeLeft"), ("right", "changeRight")))


def _flag(value: str | None, default: str) -> str:
    return "yes" if (value or default).lower() in {"1", "true", "yes", "x", "on", "t"} else "no"


def _lane_settings(element: ET.Element, permissions: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    others = _permission_set(permissions) - {"passenger"}
    neighbour = element.find("neigh")
    return (("lane change", _lane_change(element.attrib)), ("friction", f"{float(element.get('friction', '1')):g}"),
            ("acceleration lane", _flag(element.get("acceleration"), "0")),
            ("lane width", f"{float(element.get('width', '3.2')):.1f} m"), ("lane type", element.get("type", "")),
            ("lane of the other direction", neighbour.get("lane", "") if neighbour is not None else ""),
            ("access of other classes", " ".join(sorted(others))))


def _link_settings(element: ET.Element) -> dict[str, str]:
    sight = element.get("visibility", "100" if element.get("state") == "Z" else "4.5")
    return {"keep clear": _flag(element.get("keepClear"), "1"), "sight distance": f"{float(sight):g} m",
            "indirect turn": _flag(element.get("indirect"), "0"),
            "own conflicts": "; ".join(" ".join(f"{key}={value}" for key, value in sorted(row.attrib.items()))
                                       for row in element.findall("conflict"))}


def _lane(element: ET.Element, road: ET.Element) -> _Lane:
    own = "allow" in element.attrib or "disallow" in element.attrib
    shape = tuple(tuple(map(float, point.split(",")[:2])) for point in element.get("shape", "").split())
    return _Lane(_car(element.attrib if own else road.attrib), float(element.get("speed", "0")),
                 float(element.get("length", "0")), _stop_offset(element) or _stop_offset(road), shape,
                 _lane_settings(element, element.attrib if own else road.attrib))


def _read(net_file: Path) -> _Net:
    net = _Net()
    raw: dict[str, list[_Link]] = defaultdict(list)
    onward: dict[str, str | None] = {}
    inner: dict[str, _InnerLane] = {}
    cont: dict[str, list[str]] = {}
    root = _root_attributes(net_file)
    net.settings = {("network", key): root.get(key, "") for key in ("version", "lefthand", "junctionHigherSpeed")}
    for element in _elements(net_file):
        if element.tag == "edge" and not element.get("function"):
            lanes = sorted(element.findall("lane"), key=lambda lane: int(lane.get("index", "0")))
            net.roads[element.get("id", "")] = _Road(element.get("from", ""), element.get("to", ""),
                                                     element.get("name", ""), tuple(_lane(lane, element) for lane in lanes),
                                                     (("priority", element.get("priority", "-1")), ("road type", element.get("type", "")),
                                                      ("routing type", element.get("routingType", "")), ("bidi", element.get("bidi", ""))))
        elif element.tag == "edge" and element.get("function") == "internal":
            for lane in element.findall("lane"):
                own = "allow" in lane.attrib or "disallow" in lane.attrib
                inner[lane.get("id", "")] = _InnerLane(_car(lane.attrib if own else element.attrib), float(lane.get("speed", "0")),
                                                       float(lane.get("length", "0")), _lane_change(lane.attrib))
        elif element.tag == "type":
            rules = sorted(" ".join(f"{key}={value}" for key, value in sorted(row.attrib.items()))
                           for row in element if row.tag in ("restriction", "preference"))
            net.settings["speed rules of a road type", element.get("id", "")] = "; ".join(rules)
        elif element.tag in ("preference", "stopOffset"):
            net.settings[element.tag, " ".join(value for key, value in sorted(element.attrib.items()) if key != "priority")] = (
                element.get("priority", "") or "set")
        elif element.tag == "roundabout":
            net.settings["roundabout", " ".join(sorted(element.get("edges", "").split()))] = "set"
        elif element.tag == "junction" and element.get("type") != "internal":
            junction = element.get("id", "")
            net.rows[junction] = {lane: row for row, lane in enumerate(element.get("intLanes", "").split())}
            requests = sorted(element.findall("request"), key=lambda request: int(request.get("index", "0")))
            net.foes[junction] = [request.get("foes", "") for request in requests]
            net.responses[junction] = [request.get("response", "") for request in requests]
            cont[junction] = [_flag(request.get("cont"), "0") for request in requests]
            net.junction_types[junction] = element.get("type", "")
        elif element.tag == "connection":
            start, end = element.get("from", ""), element.get("to", "")
            if start.startswith(":"):
                onward[f"{start}_{element.get('fromLane')}"] = element.get("via")
            elif not end.startswith(":") and _car(element.attrib):
                raw[start].append(_Link(int(element.get("fromLane", "0")), end, int(element.get("toLane", "0")),
                                        element.get("via"), element.get("tl"), int(element.get("linkIndex", "-1")),
                                        element.get("state", ""), settings=_link_settings(element)))
        elif element.tag == "tlLogic":
            phases = element.findall("phase")
            raw_program = (
                (element.get("programID"), element.get("type"), element.get("offset"), tuple(tuple(sorted(phase.attrib.items())) for phase in phases),
                 tuple(sorted((item.get("key"), item.get("value")) for item in element.findall("param")))),)
            if element.get("id") in net.programs:  # a second program that a switch or an additional file can call
                net.programs[element.get("id", "")].raw += raw_program
            else:
                net.programs[element.get("id", "")] = _Program(
                    raw_program, [(float(phase.get("duration", "0")), phase.get("state", "")) for phase in phases])
    net.car_roads = {road_id for road_id, road in net.roads.items() if any(lane.car for lane in road.lanes)}
    for start, links in raw.items():
        if start not in net.car_roads:
            continue
        lanes, rows = net.roads[start].lanes, net.rows.get(net.roads[start].end, {})
        table = cont.get(net.roads[start].end, [])
        kept = []
        for link in links:
            if link.to not in net.car_roads or not lanes[link.lane].car or not net.roads[link.to].lanes[link.to_lane].car:
                continue
            via, inside = link.via, []
            while via and via in inner and len(inside) < 10:
                inside.append(inner[via])
                via = onward.get(via)
            if any(not lane.car for lane in inside):  # the way through the junction is closed to cars
                continue
            if inside:
                link.inside_speed, link.inside_length = min(lane.speed for lane in inside), sum(lane.length for lane in inside)
                link.settings["lane change in the junction"] = ", ".join(sorted({lane.lane_change for lane in inside}))
            kept.append(link)
        for link in kept:
            via = link.via
            while via and via not in rows:  # a waiting place inside the junction: the table names the lane behind it
                via = onward.get(via)
            link.index = rows.get(via) if via else None
            if link.index is not None and link.index < len(table):
                link.settings["waits in the junction"] = table[link.index]
            net.fed_by[link.to].add(start)
            if link.signal:
                net.at_signal[link.signal].add(start)
        net.links[start] = kept
    return net


def _reach(ways: Ways, start: str, through: set[str]) -> dict[str, float]:
    """The roads ``start`` leads to over roads that only this network has, with the least green on the best way."""
    reached: dict[str, float] = {}
    passed: dict[str, float] = {}
    todo = [(start, math.inf)]
    while todo:
        road, green = todo.pop()
        for target, share in ways.get(road, {}).items():
            least = min(green, share)
            if target not in through:
                reached[target] = max(reached.get(target, -1.0), least)
            elif least > passed.get(target, -1.0):
                passed[target] = least
                todo.append((target, least))
    return reached


def _heading(points: Iterable[tuple[float, float]], far: float = 10.0) -> float:
    points = list(points)
    run, last = 0.0, points[0]
    for point in points[1:]:
        run += math.dist(last, point)
        last = point
        if run >= far:
            break
    return math.degrees(math.atan2(last[0] - points[0][0], last[1] - points[0][1]))


def _turns_back(net: _Net, start: str, end: str) -> bool:
    if start.removeprefix("-") == end.removeprefix("-"):
        return True
    arriving = _heading(reversed(net.roads[start].lanes[-1].shape)) + 180.0
    return abs((_heading(net.roads[end].lanes[-1].shape) - arriving + 180.0) % 360.0 - 180.0) > TURN_BACK_DEG


def _middle(net: _Net) -> set[str]:
    """The largest set of car roads that all lead to each other."""
    def walk(start: str, ways: Mapping[str, Iterable[str]]) -> set[str]:
        seen, todo = {start}, [start]
        while todo:
            for road in ways.get(todo.pop(), ()):
                if road not in seen:
                    seen.add(road)
                    todo.append(road)
        return seen

    onward = {road: {link.to for link in links} for road, links in net.links.items()}
    largest: set[str] = set()
    tried: set[str] = set()
    for start in sorted(net.car_roads, key=lambda road: (-len(onward.get(road, ())) * len(net.fed_by.get(road, ())), road))[:30]:
        if start not in tried:
            together = walk(start, onward) & walk(start, net.fed_by)
            tried |= together
            largest = max(largest, together, key=len)
    return largest


def _lane_groups(road: _Road) -> list[list[int]]:
    """Car lanes side by side; a lane closed to cars parts them."""
    groups: list[list[int]] = []
    for index, lane in enumerate(road.lanes):
        if lane.car and groups and groups[-1][-1] == index - 1:
            groups[-1].append(index)
        elif lane.car:
            groups.append([index])
    return groups


def _link_pairs(net: _Net) -> Iterable[tuple[str, tuple[str, _Link], tuple[str, _Link]]]:
    """Every two car links from different roads into one junction."""
    at: dict[str, list[tuple[str, _Link]]] = defaultdict(list)
    for road, links in net.links.items():
        at[net.roads[road].end].extend((road, link) for link in links)
    for junction, links in at.items():
        for position, first in enumerate(links):
            for second in links[position + 1:]:
                if first[0] != second[0]:
                    yield junction, first, second


def _pair(first: Stream, second: Stream) -> Pair:
    return (first, second) if first <= second else (second, first)


def _turned(relation: int) -> int:
    """The relation seen from the other stream."""
    return relation & CROSSES | (SECOND_YIELDS if relation & FIRST_YIELDS else 0) | (FIRST_YIELDS if relation & SECOND_YIELDS else 0)


def _who(pair: Pair, relation: int) -> str:
    roads = [road for (road, _), bit in zip(pair, (FIRST_YIELDS, SECOND_YIELDS)) if relation & bit]
    return "both" if len(roads) == 2 else roads[0] if roads else "nobody"


def _pair_words(pair: Pair) -> tuple[str, str]:
    (road, target), (other, other_target) = pair
    return road, f"{target} / {other} > {other_target}"


def _shared_roads(net: _Net, only_here: set[str], start: str, *, upstream: bool) -> set[str]:
    """The roads of both networks that ``start`` stands for: itself, or those before or behind it over roads that only
    this network has."""
    found: set[str] = set()
    seen, todo = {start}, [start]
    while todo:
        road = todo.pop()
        if road not in only_here:
            found.add(road)
            continue
        for near in net.fed_by.get(road, ()) if upstream else [link.to for link in net.links.get(road, ())]:
            if near not in seen:
                seen.add(near)
                todo.append(near)
    return found


def _shared_crossings(net: _Net, crossing: Mapping[Pair, int], only_here: set[str]) -> tuple[dict[Pair, int], set[Pair]]:
    """The pairs of streams between roads of both networks with what the table says of them, and the crossing pairs that no pair
    of streams of the other network can be compared with."""
    shared: dict[Pair, int] = {}
    lost: set[Pair] = set()
    sides: dict[tuple[str, bool], set[str]] = {}

    def side(road: str, upstream: bool) -> set[str]:
        if (road, upstream) not in sides:
            sides[road, upstream] = _shared_roads(net, only_here, road, upstream=upstream)
        return sides[road, upstream]

    for pair, relation in crossing.items():
        first, second = ([(start, end) for start in side(road, True) for end in side(target, False)] for road, target in pair)
        named = {(one, two) for one in first for two in second if one[0] != two[0]}
        if relation & CROSSES and not named:
            lost.add(pair)
        for one, two in named:
            key = _pair(one, two)
            shared[key] = shared.get(key, 0) | (relation if key == (one, two) else _turned(relation))
    return shared, lost


def _compare_crossings(before: _Net, after: _Net, old_raw: Mapping[Pair, int], new_raw: Mapping[Pair, int],
                       faults: dict[Fault, str]) -> tuple[list[tuple[Pair, str, str]], list[dict[str, str]]]:
    """Write crossings the junction forgot into ``faults``; return the changed pairs and the pairs left uncompared."""
    old, old_lost = _shared_crossings(before, old_raw, before.roads.keys() - after.roads.keys())
    new, new_lost = _shared_crossings(after, new_raw, after.roads.keys() - before.roads.keys())
    left = [(pair, "before", "one of its roads leads to no road of the other network") for pair in old_lost]
    left += [(pair, "after", "one of its roads leads to no road of the other network") for pair in new_lost]
    changed: list[tuple[Pair, str, str]] = []
    for pair, relation in old.items():
        if not relation & CROSSES:
            continue
        if pair not in new:
            left.append((pair, "before", "the two streams meet at no junction after the edit"))
        elif not new[pair] & CROSSES:
            faults["crossing streams no longer give way", *_pair_words(pair)] = (
                "the junction's table had them as crossing before the edit")
        elif new[pair] == CROSSES != relation:
            faults["crossing streams no longer give way", *_pair_words(pair)] = (
                f"they still cross; before the edit {_who(pair, relation)} gave way, now nobody does")
        elif new[pair] != relation:
            changed.append((pair, "who gives way", f"before {_who(pair, relation)}, now {_who(pair, new[pair])}"))
    for pair, relation in new.items():
        if relation & CROSSES and pair not in old:
            left.append((pair, "after", "the two streams met at no junction before the edit"))
        elif relation & CROSSES and not old[pair] & CROSSES:
            changed.append((pair, "crossing new", ""))
    rows = [{"network": where, "road": road, "to": words, "detail": why}
            for (pair, where, why) in sorted(left) for road, words in [_pair_words(pair)]]
    return sorted(changed), rows


def _own_faults(net: _Net, net_file: Path) -> tuple[dict[Fault, str], dict[Fault, float], dict[Pair, int]]:
    """The faults one network shows by itself, the seconds of double green, and which pairs of streams cross."""
    found: dict[Fault, str] = {}
    double_green: dict[Fault, float] = defaultdict(float)
    for road_id in net.car_roads:
        road, links = net.roads[road_id], net.links.get(road_id, [])
        used = {link.lane for link in links}
        dead = [index for index, lane in enumerate(road.lanes) if lane.car and index not in used]
        if links and dead:
            found["lane leads nowhere", road_id, str(len(dead))] = f"lanes {dead}"
        groups = _lane_groups(road)
        targets = [{link.to for link in links if link.lane in group} for group in groups]
        if any(target != targets[0] for target in targets):
            found["car lanes parted", road_id, ""] = f"lanes {groups} lead to different roads"
        for position, first in enumerate(links):
            for second in links[position + 1:]:
                if (first.lane != second.lane and (first.to, first.to_lane) != (second.to, second.to_lane)
                        and net.cross(road.end, first, second)):
                    found["own lanes cross", road_id, ""] = (
                        f"lane {first.lane} to {first.to} and lane {second.lane} to {second.to}")
        for link in links:
            if not link.signal:
                continue
            program = net.programs.get(link.signal)
            if program is None or not program.phases:
                found["light without a program", road_id, ""] = f"signal {link.signal}"
            elif any(not 0 <= link.signal_index < len(state) for _, state in program.phases):
                found["program does not fit", road_id, ""] = f"signal {link.signal}"
            elif not any(state[link.signal_index] in "Gg" for _, state in program.phases):
                found["never green", road_id, link.to] = f"lane {link.lane}, signal {link.signal}"
    crossing: dict[Pair, int] = {}
    for junction, first, second in _link_pairs(net):
        crosses, streams = net.cross(junction, first[1], second[1]), ((first[0], first[1].to), (second[0], second[1].to))
        pair = _pair(*streams)
        if first[1].index is not None and second[1].index is not None:
            relation = 0
            if crosses:
                relation = (CROSSES | (FIRST_YIELDS if net.gives_way(junction, first[1], second[1]) else 0)
                            | (SECOND_YIELDS if net.gives_way(junction, second[1], first[1]) else 0))
            crossing[pair] = crossing.get(pair, 0) | (relation if pair == streams else _turned(relation))
        one, two = first[1], second[1]
        if crosses and one.signal and one.signal == two.signal and one.signal in net.programs:
            seconds = sum(duration for duration, state in net.programs[one.signal].phases
                          if 0 <= min(one.signal_index, two.signal_index) and max(one.signal_index, two.signal_index) < len(state)
                          and state[one.signal_index] == "G" == state[two.signal_index])
            if seconds:
                double_green["two crossing streams green", *_pair_words(pair)] += seconds
                found["two crossing streams green", *_pair_words(pair)] = f"both with full green, signal {one.signal}"
    for path in undrivable_paths(read_lane_net(net_file)):
        found["path no car can drive", path[0], " > ".join(path[1:])] = ""
    return found, double_green, crossing


@dataclass
class _Declared:
    """What the edit was meant to touch, and the faults it was meant to make."""

    names: dict[str, list[str]]
    expected: list[dict[str, str]]
    before: _Net
    after: _Net
    junctions_before: set[str] = field(default_factory=set)
    junctions_after: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        made_of: dict[str, set[str]] = defaultdict(set)
        for road_id in self.before.roads.keys() & self.after.roads.keys():
            old, new = self.before.roads[road_id], self.after.roads[road_id]
            made_of[new.start].add(old.start)
            made_of[new.end].add(old.end)
        self.junctions_before = {junction for junction in self.before.rows if self.names_it("junction", junction)}
        self.junctions_after = {junction for junction in self.after.rows if self.names_it("junction", junction)
                                or made_of[junction] and made_of[junction] <= self.junctions_before}

    def names_it(self, kind: str, item: str) -> bool:
        return any(fnmatchcase(item, pattern) for pattern in self.names[kind])

    def _sides(self) -> tuple[tuple[_Net, set[str]], ...]:
        return (self.before, self.junctions_before), (self.after, self.junctions_after)

    def road(self, road_id: str) -> bool:
        return self.names_it("road", road_id) or any(
            road_id in net.roads and bool({net.roads[road_id].start, net.roads[road_id].end} & junctions)
            for net, junctions in self._sides())

    def signal(self, signal: str) -> bool:
        return self.names_it("signal", signal) or any(
            self.names_it("road", road_id) or net.roads[road_id].end in junctions
            for net, junctions in self._sides() for road_id in net.at_signal.get(signal, ()))

    def reason(self, fault: Fault) -> str | None:
        return next((line["why"] for line in self.expected if self.fits(line, fault)), None)

    @staticmethod
    def fits(line: Mapping[str, str], fault: Fault) -> bool:
        return line["kind"] == fault[0] and fnmatchcase(fault[1], line["id"]) and fnmatchcase(fault[2], line["to"] or "*")


def read_declared(path: Path) -> list[dict[str, str]]:
    """The declared list: a CSV with the columns ``kind``, ``id``, ``to`` and ``why``.

    ``kind`` is ``road``, ``junction`` or ``signal`` for what may change, ``network`` for a setting of the whole network
    (``id`` = the kind of change as the report names it), or the name of a fault that the edit is meant
    to make (``FAULT_CHECKS``) with its road in ``id`` and the next road or the signal in ``to``. ``*`` stands for any
    text. Every line needs a reason.
    """
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        rows = csv.DictReader(line for line in handle if line.strip() and not line.startswith("#"))
        if not {"kind", "id", "why"} <= set(rows.fieldnames or ()):
            raise ValueError(f"{path}: the columns kind, id, to and why are required")
        lines = [{key: (row.get(key) or "").strip() for key in ("kind", "id", "to", "why")} for row in rows]
    for number, line in enumerate(lines, 1):
        if line["kind"] not in (*_SCOPE_KINDS, *FAULT_CHECKS):
            raise ValueError(f"{path}, entry {number}: unknown kind {line['kind']!r}; use one of {(*_SCOPE_KINDS, *FAULT_CHECKS)}")
        if not line["id"] or not line["why"]:
            raise ValueError(f"{path}, entry {number}: an id and a reason are required")
    return lines


def _compare_ways(before: _Net, after: _Net, old_ways: Ways, new_ways: Ways, word: str,
                  faults: dict[Fault, str]) -> tuple[list[list[str]], list[list[str]]]:
    """Write ways lost and green lost into ``faults``; return the turns back that are lost and the ways that are new."""
    gone, new = before.roads.keys() - after.roads.keys(), after.roads.keys() - before.roads.keys()
    turns_back, added = [], []
    unlit = {road for check, road, _ in faults if check == "never green"}
    for road_id in sorted(before.car_roads & after.car_roads):
        old, now = _reach(old_ways, road_id, gone), _reach(new_ways, road_id, new)
        for target, share in old.items():
            if target not in after.car_roads:
                continue
            if target not in now:
                if word == "planned" and _turns_back(before, road_id, target):
                    turns_back.append([road_id, target])
                elif word == "planned":
                    faults["way lost", road_id, target] = "no way from the one road to the other any more"
            elif now[target] == 0 and word == "planned" and road_id in unlit:
                continue
            elif share - now[target] >= GREEN_LOSS_POINTS or 0 < share and now[target] <= share / 2 + 0.01:
                faults[f"{word} green lost", road_id, target] = f"{share:.0f} > {now[target]:.0f} %"
        added += [[road_id, target] for target in now if target in before.roads and target not in old]
    return turns_back, added


def _compare_cycles(before: _Net, after: _Net, old: Mapping[str, float | None], new: Mapping[str, float | None], word: str,
                    faults: dict[Fault, str]) -> None:
    for signal, cycle in new.items():
        roads = after.at_signal.get(signal)
        earlier = [old[link.signal] for road in roads or () for link in before.links.get(road, ())
                   if link.signal and old.get(link.signal)]
        if not cycle or not earlier or cycle <= CYCLE_FACTOR * max(earlier):
            continue
        if word == "driven" and (signal not in after.programs or cycle <= CYCLE_FACTOR * after.programs[signal].cycle):
            continue
        faults[f"{word} cycle longer", min(roads), signal] = f"{max(earlier):.0f} > {cycle:.0f} s"


def _link_changes(before: _Net, after: _Net, old: _Link, new: _Link) -> Iterable[tuple[str, str]]:
    """What differs at one connection that both networks have, from its first lane to its last inside the junction."""
    for name in sorted(old.settings.keys() & new.settings.keys()):
        if old.settings[name] != new.settings[name]:
            yield name, f"{old.settings[name] or 'none'} > {new.settings[name] or 'none'}"
    if old.inside_speed is not None and new.inside_speed is not None:
        if abs(old.inside_speed - new.inside_speed) > INSIDE_SPEED_TOLERANCE_MPS:
            yield "speed in the junction", f"{3.6 * old.inside_speed:.0f} > {3.6 * new.inside_speed:.0f} km/h"
        if abs(old.inside_length - new.inside_length) > INSIDE_LENGTH_TOLERANCE_M:
            yield "length in the junction", f"{old.inside_length:.1f} > {new.inside_length:.1f} m"
    programs = [net.programs.get(link.signal or "") for net, link in ((before, old), (after, new))]
    if old.signal == new.signal and programs[0] and programs[1] and programs[0].raw == programs[1].raw:
        letters = [[state[link.signal_index:link.signal_index + 1] for _, state in program.phases]
                   for program, link in zip(programs, (old, new))]
        if letters[0] != letters[1]:
            yield "signal group", f"{old.signal_index} > {new.signal_index} of signal {old.signal}"


def _road_changes(before: _Net, after: _Net, road_id: str, declared: _Declared) -> Iterable[tuple[str, str, bool]]:
    """(what, words, declared) for one road that both networks have."""
    old, new, inside = before.roads[road_id].lanes, after.roads[road_id].lanes, declared.road(road_id)
    if len(old) != len(new):
        yield "lanes", f"{len(old)} > {len(new)}", inside
    else:
        if [lane.car for lane in old] != [lane.car for lane in new]:
            yield "access", " > ".join("".join("+" if lane.car else "-" for lane in lanes) for lanes in (old, new)), inside
        if any(abs(a.stop_offset - b.stop_offset) > LENGTH_TOLERANCE_M for a, b in zip(old, new)):
            yield "stop line set back", " > ".join(" ".join(f"{lane.stop_offset:.1f}" for lane in lanes)
                                                   for lanes in (old, new)) + " m, lane 0 first", inside
        moved = max(math.dist(a.shape[-1], b.shape[-1]) for a, b in zip(old, new))
        if moved > END_TOLERANCE_M:
            yield "end moved", f"{moved:.1f} m", inside
    speeds = [max(lane.speed for lane in lanes) for lanes in (old, new)]
    if abs(speeds[0] - speeds[1]) > SPEED_TOLERANCE_MPS or len(old) == len(new) and any(
            abs(a.speed - b.speed) > SPEED_TOLERANCE_MPS for a, b in zip(old, new)):
        yield "speed", f"{3.6 * speeds[0]:.0f} > {3.6 * speeds[1]:.0f} km/h", inside
    lengths = [max(lane.length for lane in lanes) for lanes in (old, new)]
    if abs(lengths[0] - lengths[1]) > LENGTH_TOLERANCE_M:
        yield "length", f"{lengths[0]:.1f} > {lengths[1]:.1f} m", inside
    pairs = list(zip(before.roads[road_id].settings, after.roads[road_id].settings))
    if len(old) == len(new):
        for index, (a, b) in enumerate(zip(old, new)):
            pairs += [((f"{name}, lane {index}", value), other) for (name, value), other in zip(a.settings, b.settings)]
    for (name, value), (_, now) in pairs:
        if value != now:
            yield name, f"{value or 'none'} > {now or 'none'}", inside
    both = [{(link.lane, link.to, link.to_lane): link for link in net.links.get(road_id, ())} for net in (before, after)]
    for key in sorted(both[0].keys() & both[1].keys()):
        for what, words in _link_changes(before, after, both[0][key], both[1][key]):
            yield what, f"lane {key[0]} to {key[1]}: {words}", inside or declared.names_it("road", key[1])
    links = [{key: "light" if link.signal else link.state for key, link in rows.items()} for rows in both]
    differ = links[0].keys() ^ links[1].keys()
    if differ:
        targets = {target for _, target, _ in differ}
        yield ("car links", f"{len(links[0].keys() - links[1].keys())} gone, {len(links[1].keys() - links[0].keys())} new, "
               f"to {sorted(targets)[:4]}", inside or all(declared.names_it("road", target) for target in targets))
    states = sorted({(links[0][link], links[1][link]) for link in links[0].keys() & links[1].keys()
                     if links[0][link] != links[1][link]})
    if states:
        what = ("light gone" if any(old_state == "light" for old_state, _ in states) else
                "light new" if any(new_state == "light" for _, new_state in states) else "right of way")
        signals = {link.signal for net in (before, after) for link in net.links.get(road_id, ()) if link.signal}
        yield what, ", ".join(f"{a} > {b}" for a, b in states), inside or any(map(declared.signal, signals))


def _changes(before: _Net, after: _Net, declared: _Declared) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def add(what: str, item: str, words: str, inside: bool) -> None:
        rows.append({"what": what, "id": item, "detail": words, "declared": inside})

    for road_id in sorted(before.roads.keys() | after.roads.keys()):
        if road_id not in after.roads:
            add("road gone", road_id, before.roads[road_id].name, declared.road(road_id))
        elif road_id not in before.roads:
            add("road new", road_id, after.roads[road_id].name, declared.road(road_id))
        else:
            for what, words, inside in _road_changes(before, after, road_id, declared):
                add(what, road_id, words, inside)
    for junction in sorted(before.junction_types.keys() & after.junction_types.keys()):
        types = before.junction_types[junction], after.junction_types[junction]
        if types[0] != types[1]:
            arms = {road for net in (before, after) for road in net.links if net.roads[road].end == junction}
            add("junction type", junction, " > ".join(types), junction in declared.junctions_before | declared.junctions_after
                or any(declared.names_it("road", road) for road in arms))
    for what, item in sorted(before.settings.keys() | after.settings.keys()):
        old, new = before.settings.get((what, item), ""), after.settings.get((what, item), "")
        if old != new:
            add(what, item, f"{old or 'none'} > {new or 'none'}", declared.names_it("network", what))
    for signal in sorted(before.programs.keys() | after.programs.keys()):
        if signal not in after.programs:
            add("signal gone", signal, "", declared.signal(signal))
        elif signal not in before.programs:
            add("signal new", signal, "", declared.signal(signal))
        elif before.programs[signal].raw != after.programs[signal].raw:
            add("program", signal, "", declared.signal(signal))
    return rows


_STATE = re.compile(rb'<tlsState .*?time="([\d.]+)".*?id="([^"]+)".*?state="([^"]+)"')


def _driven(states_file: Path, hours: tuple[float, float]) -> tuple[dict[str, list[float]], dict[str, float | None], dict[str, list[float]]]:
    """Green share in per cent and ends of green an hour of every link, and the cycle of every signal, as driven."""
    start, end = 3600.0 * hours[0], 3600.0 * hours[1]
    switches: dict[str, list[tuple[float, str]]] = defaultdict(list)
    last = 0.0
    opener = gzip.open if str(states_file).endswith(".gz") else open
    with opener(states_file, "rb") as handle:
        for line in handle:
            if match := _STATE.search(line):
                last = float(match[1])
                if last < end:
                    rows = switches[match[2].decode()]
                    if last <= start:
                        rows.clear()
                    rows.append((max(last, start), match[3].decode()))
    if last < end - 1800.0:
        raise ValueError(f"{states_file} ends at {last:.0f} s, before the compared hours are over")
    green: dict[str, list[float]] = {}
    cycles: dict[str, float | None] = {}
    stops: dict[str, list[float]] = {}
    for signal, rows in switches.items():
        width = min(len(state) for _, state in rows)
        seconds, ends = [0.0] * width, [0] * width
        starts: dict[str, list[float]] = defaultdict(list)
        for (time, state), (until, following) in zip(rows, [*rows[1:], (end, rows[-1][1])]):
            if any(letter in "Gg" for letter in state):
                starts[state].append(time)
            for index in range(width):
                if state[index] in "Gg":
                    seconds[index] += until - time
                    ends[index] += following[index] not in "Gg"
        periods = [(times[-1] - times[0]) / (len(times) - 1) for times in starts.values() if len(times) > 2]
        green[signal] = [100.0 * value / (end - start) for value in seconds]
        cycles[signal] = statistics.median(periods) if periods else None
        stops[signal] = [value / (hours[1] - hours[0]) for value in ends]
    return green, cycles, stops


def _of_link(values: Mapping[str, list[float]], without_light: float) -> Callable[[_Link], float]:
    def value(link: _Link) -> float:
        if not link.signal:
            return without_light
        row = values.get(link.signal, [])
        return row[link.signal_index] if 0 <= link.signal_index < len(row) else 0.0
    return value


def _compare_drives(before: _Net, after: _Net, states: tuple[Path, Path], hours: tuple[float, float],
                    faults: dict[Fault, str]) -> list[dict[str, Any]]:
    (old_green, old_cycles, old_stops), (new_green, new_cycles, new_stops) = (_driven(path, hours) for path in states)
    _compare_ways(before, after, before.ways(_of_link(old_green, 100.0)), after.ways(_of_link(new_green, 100.0)), "driven", faults)
    _compare_cycles(before, after, old_cycles, new_cycles, "driven", faults)
    told = []
    for road_id in sorted(before.car_roads & after.car_roads):
        old, new = (max(map(_of_link(stops, 0.0), net.links.get(road_id, ())), default=0.0)
                    for net, stops in ((before, old_stops), (after, new_stops)))
        if abs(new - old) >= max(STOPS_TOLD, 0.5 * old):
            told.append({"road": road_id, "before": round(old), "after": round(new)})
    return told


def _unanswered(declared: _Declared, lines: Iterable[Mapping[str, str]], faults: Iterable[Fault],
                changes: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Declared lines that nothing in the network answers: ordered but not built, or a wrong id."""
    faults = list(faults)
    touched = {row["id"] for row in changes} | {road for _, road, _ in faults}
    nets = (declared.before, declared.after)
    found = {"road": touched,
             "junction": touched | {end for net in nets for road in touched if road in net.roads
                          for end in (net.roads[road].start, net.roads[road].end)},
             "network": {row["what"] for row in changes},
             "signal": touched | {link.signal for net in nets for road in touched for link in net.links.get(road, ()) if link.signal}}
    return [dict(line) for line in lines
            if not (any(fnmatchcase(item, line["id"]) for item in found[line["kind"]]) if line["kind"] in found
                    else any(declared.fits(line, fault) for fault in faults))]


def check_network_change(*, before_file: Path, after_file: Path, output_dir: Path, declared_file: Path | None = None,
                         before_signal_states: Path | None = None, after_signal_states: Path | None = None,
                         hours: tuple[float, float] = (7.0, 9.0)) -> dict[str, Any]:
    """Compare two networks (and two drives, when their signal states are given) and write ``change-check.json``.

    ``pass`` when no fault is new and nothing changed outside the declared list, else ``review_required``.
    """
    if (before_signal_states is None) != (after_signal_states is None):
        raise ValueError("Give the signal states of both drives or of none.")
    if not 0 <= hours[0] < hours[1]:
        raise ValueError("The first of the two hours must be the earlier one.")
    before_file, after_file, output_dir = Path(before_file).resolve(), Path(after_file).resolve(), Path(output_dir).resolve()
    if output_dir.exists():
        raise FileExistsError(f"Refusing to overwrite an existing output directory: {output_dir}")
    lines = read_declared(declared_file) if declared_file else []
    before, after = _read(before_file), _read(after_file)
    declared = _Declared({kind: [line["id"] for line in lines if line["kind"] == kind] for kind in _SCOPE_KINDS},
                         [line for line in lines if line["kind"] in FAULT_CHECKS], before, after)

    old_faults, old_double, old_crossing = _own_faults(before, before_file)
    new_faults, new_double, new_crossing = _own_faults(after, after_file)
    faults = {fault: words for fault, words in new_faults.items()
              if fault not in old_faults or new_double.get(fault, 0.0) > old_double.get(fault, 0.0) + 1.0}
    changed_pairs, uncompared = _compare_crossings(before, after, old_crossing, new_crossing, faults)
    turns_back, new_ways = _compare_ways(before, after, before.ways(before.planned_green), after.ways(after.planned_green),
                                         "planned", faults)
    _compare_cycles(before, after, {signal: program.cycle for signal, program in before.programs.items()},
                    {signal: program.cycle for signal, program in after.programs.items()}, "planned", faults)
    middle_before, middle_after = _middle(before), _middle(after)
    for road_id in before.car_roads & after.car_roads:
        if before.fed_by.get(road_id) and not after.fed_by.get(road_id):
            faults["no way in any more", road_id, ""] = ""
        elif before.links.get(road_id) and not after.links.get(road_id):
            faults["no way out any more", road_id, ""] = ""
        elif len(middle_before) >= MIN_MIDDLE_ROADS and road_id in middle_before and road_id not in middle_after:
            faults["cut off from the network", road_id, ""] = ""
    for road_id in (before.car_roads & after.roads.keys()) - after.car_roads:
        faults["closed to cars", road_id, ""] = ""
    stops = _compare_drives(before, after, (Path(before_signal_states), Path(after_signal_states)), hours, faults) \
        if before_signal_states and after_signal_states else None

    changes = _changes(before, after, declared)
    for pair, what, detail in changed_pairs:
        road_id, words = _pair_words(pair)
        changes.append({"what": what, "id": road_id, "detail": f"{words}: {detail}" if detail else words,
                        "declared": any(declared.road(road) for road, _ in pair)})
    open_faults, expected = [], []
    for fault, words in sorted(faults.items()):
        check, road_id, target = fault
        row = {"check": check, "road": road_id, "to": target, "detail": words, "name": after.roads[road_id].name}
        reason = declared.reason(fault)
        if reason is None:
            open_faults.append(row)
        else:
            expected.append({**row, "why": reason})
    outside = [{key: row[key] for key in ("what", "id", "detail")} for row in changes if not row["declared"]]
    report_file = output_dir / "change-check.json"
    report: dict[str, Any] = {
        "schema": "astra.network_change_check/v1", "status": "review_required" if open_faults or outside else "pass",
        "before_file": str(before_file), "before_sha256": file_sha256(before_file),
        "after_file": str(after_file), "after_sha256": file_sha256(after_file),
        "declared_file": str(declared_file) if declared_file else None, "report_file": str(report_file),
        "faults": open_faults, "changes_outside_declared": outside, "expected_faults": expected,
        "declared_but_unchanged": _unanswered(declared, lines, faults, changes),
        "changes_declared": dict(Counter(row["what"] for row in changes if row["declared"])),
        "crossings_not_compared": uncompared, "turns_back_lost": turns_back, "new_ways": new_ways,
        "faults_in_both": len(old_faults.keys() & new_faults.keys()),
        "drives_compared": stops is not None, "not_compared": list(NOT_COMPARED), "claim_boundary": CLAIM_BOUNDARY}
    if stops is not None:
        report |= {"hours": list(hours), "ends_of_green_per_hour": stops,
                   "signal_states": [str(before_signal_states), str(after_signal_states)]}
    output_dir.mkdir(parents=True)
    write_json_atomic(report_file, report)
    return report
