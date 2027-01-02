"""What was seen on the road itself, stated on the map: the lanes of approaches as readers of aerial photos or a person found them.

The number of lanes comes from the map, and where the map is wrong no rule can know it. In the old box of Hamburg (January 2027) the map has
another number than the street at 31 of the 36 approaches where the network is wrong: 14 times ``lanes`` counts both directions without saying how
many lead each way and the turning lanes are missing, 3 times nobody tagged a bus lane. ``core/network/lane_readings`` collects what was seen and
decides what of it counts. Here it goes into ASTRA's own copy of the extract before any other rule reads it, so the network is built by the same
rules as from any other map. Nothing is drawn or edited in a network, and the source file stays as it is.

**Where it is stated** (``_Streets.stretches``). The stop line is looked up on the ways the road was made of, or on the nearest way in its
direction. From there the line of the road is followed back, over the ends of ways where it goes straight on, as far as a photo shows it and then
to the end of that way; never through a crossing with a road of its own kind, nor where the road parts or two roads come together, for other lanes
lead on behind it. Ahead it goes up to the next crossing. Where there is none the light is one for walkers, and the road goes on behind it as it came.

**What is stated** (``_tags``). Where a lane begins the way is cut, and each piece gets the lanes that are there. The way at the stop line gets
the lanes that were seen, more or fewer than the map has. On the ways further back they are the least there is: a lane that ends before the stop
line was not asked for, so none is taken away there, unless the lanes were counted there as well (``behind``: metres before the stop line, and the
lanes for cars at that place). A piece that has the lanes already is left alone, and so is one that an approach further on has been seen to have
right. Of a two-way road only the lanes of the approach change; nobody looked at the other direction. Tags that give a value to every lane of the
old number are taken out; arrows are written only before the stop line, when they are known for all lanes for cars.
"""
from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from .osm_access import _CAR_ROADS, closed_to_cars
from .osm_dead_ends import PART
from .osm_lanes import MAIN_ROADS, _lanes_towards, fit_lane_access, is_one_way, is_reversed, lane_arrows

EVIDENCE_SCHEMA = "astra.lane-evidence/v1"
CORRECTED = "corrected"  # the verdict on an approach whose lanes, or arrows, are stated; any other one says that the map has them right
SEEN_M = 120.0  # so far back a photo shows the road (approach_photos)
_FIRST_CAR_M = 3.0  # behind the stop line
_ITS_OWN_WAY_M, _ANY_WAY_M, _ALONG_DEG, _METRES_PER_DEG = 15.0, 8.0, 40.0, 0.25
_AHEAD_M = 30.0  # from a stop line to the crossing it belongs to
_SHORT_M = 10.0  # two lanes that begin so close together begin together, and no piece of a way is shorter
_BY_THE_CROSSING_M = 12.0  # a node so near behind the stop line belongs to the crossing in front of it
# Numbers of the parts of a cut way, far from those of ``osm_dead_ends``, which may cut them again. By PART the rest is the way on the map.
_PARTS_APART = 100
_NEW_NODES = PART * 1_000_000

Point = tuple[float, float]


class Step(NamedTuple):
    """A way from one place on it to another as it is driven: metres from its first node, and metres before the stop line at both (negative: beyond)."""
    way: str
    backward: bool
    begin: float
    end: float
    begin_m: float
    end_m: float

    def before_m(self, place: float) -> float:
        return self.begin_m - abs(place - self.begin)

    def place(self, before_m: float) -> float:
        return self.begin + math.copysign(self.begin_m - before_m, self.end - self.begin)


class Lanes(NamedTuple):
    """The lanes of one direction on a piece of a way, from the left: ``car`` or ``bus``, and their arrows (None: not known for all cars)."""
    kinds: tuple[str, ...]
    arrows: tuple[str, ...] | None


class Statement(NamedTuple):
    first: float
    last: float
    step: Step
    lanes: Lanes | None  # None: the map is right here


def state_lane_evidence(root: ET.Element, evidence_file: Path) -> dict[str, Any]:
    """State the lanes of an evidence file on the ways of an OSM tree. The report names every correction with what became of it."""
    payload = json.loads(Path(evidence_file).read_text(encoding="utf-8"))
    if payload.get("schema") != EVIDENCE_SCHEMA or not isinstance(payload.get("approaches"), list):
        raise ValueError(f"a lane evidence file has schema {EVIDENCE_SCHEMA} and a list of approaches")
    net, rows = _Streets(root), []
    statements: dict[str, list[Statement]] = defaultdict(list)
    for seen in payload["approaches"]:
        steps, painted = net.stretches(seen), seen.get("arrows") == CORRECTED
        if seen.get("verdict") != CORRECTED and not painted:
            for step in steps:
                statements[step.way].append(Statement(*sorted((step.begin, step.end)), step, None))
            continue
        row = {key: seen.get(key) for key in ("approach", "basis")}
        rows.append(row)
        if not steps:
            row.update(status="blocked", reason="no_way_for_cars_there")
            continue
        changed = []
        reach, behind = min(max(step.begin_m for step in steps), SEEN_M), seen.get("behind")
        for near, far, lanes in _counted(seen["lanes"], behind, reach) if behind else _pieces(seen["lanes"], reach):
            for number, step in enumerate(steps):
                if min(far, step.begin_m) - max(near, step.end_m) > 0.01:
                    wrong = not net.has(step.way, step.backward, lanes, painted) if number == 0 or behind else net.lacks(step.way, step.backward, lanes)
                    ends = sorted((step.place(min(far, step.begin_m)), step.place(max(near, step.end_m))))
                    statements[step.way].append(Statement(*ends, step, lanes if wrong else None))
                    changed += [step.way] * wrong
        row.update({"status": "measured", "ways": list(dict.fromkeys(changed))} if changed else {"status": "no_effect", "reason": "the_map_has_these_lanes"})
    wanted = {way: row for way, row in statements.items() if any(statement.lanes for statement in row)}
    cut = net.write(wanted)
    of = {status: sum(row["status"] == status for row in rows) for status in ("measured", "no_effect", "blocked")}
    return {"status": "measured" if of["measured"] else "no_effect", "evidence_file": str(evidence_file), "approaches_stated": of["measured"],
            "approaches_the_map_has_right": of["no_effect"], "approaches_without_a_way": of["blocked"], "ways_changed": len(wanted), "ways_cut": cut,
            "approaches": rows}


def _pieces(lanes: Sequence[Mapping[str, Any]], reach: float) -> list[tuple[float, float, Lanes]]:
    """The lanes by their distance before the stop line: (from, to, lanes), the nearest piece first. Of lanes that begin close together the longest
    says where they begin: that takes away no room to queue."""
    begins = [math.inf if lane["from_m"] is None or lane["from_m"] >= reach - _SHORT_M else max(float(lane["from_m"]), _SHORT_M) for lane in lanes]
    groups: list[list[float]] = []
    for begin in sorted(set(begins) - {math.inf}):
        if groups and begin - groups[-1][0] < _SHORT_M:
            groups[-1].append(begin)
        else:
            groups.append([begin])
    together = {begin: max(group) for group in groups for begin in group} | {math.inf: math.inf}
    found, near = [], -math.inf
    for far in [*sorted({value for value in together.values() if value < math.inf}), math.inf]:
        there = [lane for lane, begin in zip(lanes, begins) if together[begin] >= far]
        if there:
            known = near < 0.0 and not any(lane["kind"] == "car" and lane["arrow"] == "unreadable" for lane in there)
            found.append((near, far, Lanes(tuple(lane["kind"] for lane in there), tuple(lane["arrow"] for lane in there) if known else None)))
        near = far
    return found


def _counted(lanes: Sequence[Mapping[str, Any]], behind: Sequence[Sequence[float]], reach: float) -> list[tuple[float, float, Lanes]]:
    """The lanes by distance as they were counted at several places: a change lies where a lane was seen to begin, else half-way between two places.
    Behind the last place the lanes go on or end as they were seen from the stop line."""
    begins = sorted(float(lane["from_m"]) for lane in lanes if lane["from_m"] is not None)
    counts = sorted((float(metres), int(cars)) for metres, cars in behind)
    counts += [(begin + 1.0, sum(lane["kind"] == "car" and (lane["from_m"] is None or lane["from_m"] > begin) for lane in lanes))
               for begin in begins if begin > counts[-1][0]]
    first = Lanes(*_pieces([{**lane, "from_m": None} for lane in lanes], reach)[0][2])
    found, near, last_m = [(-math.inf, math.inf, first)], -math.inf, 0.0
    for metres, cars in counts:
        now = found[-1][2].kinds
        if metres <= reach and cars != now.count("car"):
            edge = next((begin for begin in begins if last_m <= begin <= metres), (last_m + metres) / 2)
            buses = tuple(lane["kind"] for lane in lanes if lane["kind"] == "bus" and (lane["from_m"] is None or lane["from_m"] >= metres))
            kinds = ("car",) * cars + buses
            if edge - near < _SHORT_M and len(found) > 1:
                found[-1] = (near, math.inf, Lanes(kinds, None))  # two changes at one place
            else:
                found[-1], near = (near, max(edge, _SHORT_M), found[-1][2]), max(edge, _SHORT_M)
                found.append((near, math.inf, Lanes(kinds, None)))
        last_m = metres
    return [piece for piece in found if piece[2].kinds]


class _Streets:
    """The roads for cars of an OSM tree, on a plane in metres."""

    def __init__(self, root: ET.Element) -> None:
        self.root = root
        nodes = [(node.get("id", ""), float(node.get("lon", "0")), float(node.get("lat", "0"))) for node in root.findall("node")]
        self._lat = math.radians(sum(lat for _name, _lon, lat in nodes) / max(len(nodes), 1))
        self.point = {name: self._metres(lon, lat) for name, lon, lat in nodes}
        self.tags: dict[str, dict[str, str]] = {}
        self.nodes: dict[str, list[str]] = {}
        self.along: dict[str, list[float]] = {}  # metres from the first node, at every node
        self.on_node: dict[str, list[tuple[str, int]]] = defaultdict(list)
        self._grid: dict[tuple[int, int], set[tuple[str, int]]] = defaultdict(set)
        for way in root.findall("way"):
            name, tags = way.get("id", ""), {tag.get("k", ""): tag.get("v", "") for tag in way.findall("tag")}
            refs = [ref for ref in (node.get("ref", "") for node in way.findall("nd")) if ref in self.point]
            if tags.get("highway") not in _CAR_ROADS or len(refs) < 2 or all(closed_to_cars(tags, side) for side in ("forward", "backward")):
                continue
            self.tags[name], self.nodes[name], self.along[name] = tags, refs, [0.0]
            for number, ref in enumerate(refs):
                self.on_node[ref].append((name, number))
            for number, (first, second) in enumerate(zip(refs, refs[1:])):
                (ax, ay), (bx, by) = self.point[first], self.point[second]
                self.along[name].append(self.along[name][-1] + math.dist((ax, ay), (bx, by)))
                for x in range(int(min(ax, bx) // 50), int(max(ax, bx) // 50) + 1):
                    for y in range(int(min(ay, by) // 50), int(max(ay, by) // 50) + 1):
                        self._grid[x, y].add((name, number))

    def _metres(self, lon: float, lat: float) -> Point:
        return lon * 111_320.0 * math.cos(self._lat), lat * 110_574.0

    def _directions(self, name: str) -> list[bool]:
        """The directions in which cars drive a way: False along it, True against it."""
        tags = self.tags[name]
        return [backward for backward in (False, True) if not (is_one_way(tags) if backward else is_reversed(tags))
                and not closed_to_cars(tags, "backward" if backward else "forward")]

    def _heading(self, name: str, number: int, backward: bool) -> float:
        """The direction in which a piece of a way is driven, clockwise from north."""
        (ax, ay), (bx, by) = (self.point[self.nodes[name][number + more]] for more in (0, 1))
        return (math.degrees(math.atan2(bx - ax, by - ay)) + 180.0 * backward) % 360.0

    def _under(self, place: Point, heading: float, own: set[int]) -> tuple[str, bool, float] | None:
        """The way under a point that leads in a direction, whether against its own, and the metres from its first node: one the road was made
        of when there is one, else the nearest."""
        best: tuple[bool, float, str, bool, float] | None = None
        x, y = int(place[0] // 50), int(place[1] // 50)
        for name, number in sorted({piece for i in (-1, 0, 1) for j in (-1, 0, 1) for piece in self._grid.get((x + i, y + j), ())}):
            (ax, ay), (bx, by) = (self.point[self.nodes[name][number + more]] for more in (0, 1))
            length, other = math.dist((ax, ay), (bx, by)), int(name) % PART not in own
            if not length:
                continue
            share = min(1.0, max(0.0, ((place[0] - ax) * (bx - ax) + (place[1] - ay) * (by - ay)) / length ** 2))
            away = math.dist(place, (ax + share * (bx - ax), ay + share * (by - ay)))
            if away > (_ANY_WAY_M if other else _ITS_OWN_WAY_M):
                continue
            for backward in self._directions(name):
                # A slip road that turns away may lie nearer than the road itself.
                bend = _bend(self._heading(name, number, backward), heading)
                if bend <= _ALONG_DEG and (best is None or (other, away + bend * _METRES_PER_DEG) < best[:2]):
                    best = other, away + bend * _METRES_PER_DEG, name, backward, self.along[name][number] + share * length
        return best and best[2:]

    def stretches(self, seen: Mapping[str, Any]) -> list[Step]:
        """The ways of an approach, from the crossing in front of it back as far as its lanes are known."""
        heading = math.radians(float(seen["heading_deg"]))
        ahead = float(seen.get("stop_line_m") or 0.0) - _FIRST_CAR_M
        x, y = self._metres(float(seen["lon"]), float(seen["lat"]))
        under = self._under((x + ahead * math.sin(heading), y + ahead * math.cos(heading)), math.degrees(heading), {int(way) % PART for way in seen.get("ways") or ()})
        if under is None:
            return []
        name, backward, at = under
        stop = at + (-_FIRST_CAR_M if backward else _FIRST_CAR_M)  # of the stop line on the way; it may lie beyond its end
        end = self._ahead(name, backward, stop)
        steps = [self._back(name, backward, stop, 0.0)]
        steps[0] = steps[0]._replace(end=end, end_m=-abs(end - stop) if (end - stop) * (-1 if backward else 1) > 0 else abs(end - stop))
        while steps[-1].begin_m < SEEN_M and (following := self._before(steps[-1])) is not None:
            steps.append(self._back(*following, steps[-1].begin_m))
        return [step for step in steps if step.begin_m - step.end_m > 0.01]

    def _ahead(self, name: str, backward: bool, stop: float) -> float:
        """Where the lanes of an approach end on its way: at the crossing in front of the stop line, or, without one, at the next one or the end."""
        places = list(zip(self.nodes[name], self.along[name]))
        for ref, place in places[::-1] if backward else places:
            if (stop - place if backward else place - stop) > -_FIRST_CAR_M and self._crossing(ref, name, every=(abs(place - stop) <= _AHEAD_M)):
                return place
        return 0.0 if backward else places[-1][1]

    def _back(self, name: str, backward: bool, start: float, before_m: float) -> Step:
        """From a place on a way back against the traffic, to a crossing or to where the way begins."""
        places = list(zip(self.nodes[name], self.along[name]))
        for ref, place in places if backward else places[::-1]:
            gone = before_m + (place - start if backward else start - place)
            if gone > max(before_m, _BY_THE_CROSSING_M) and self._crossing(ref, name):
                return Step(name, backward, place, start, gone, before_m)
        begin = places[-1][1] if backward else 0.0
        return Step(name, backward, begin, start, before_m + abs(start - begin), before_m)

    def _before(self, step: Step) -> tuple[str, bool, float] | None:
        """The way that leads straight into the beginning of another one, and the metres on it there; None at a crossing, and where the road parts or
        another one joins it."""
        refs, at_its_end = self.nodes[step.way], step.begin == (self.along[step.way][-1] if step.backward else 0.0)
        node, heading = (refs[-1], self._heading(step.way, len(refs) - 2, True)) if step.backward else (refs[0], self._heading(step.way, 0, False))
        if not at_its_end or self._crossing(node, step.way):
            return None
        before, behind = [], []
        for other, number in self.on_node[node]:
            for backward in self._directions(other):
                for piece, found in ((number if backward else number - 1, before), (number - 1 if backward else number, behind)):
                    if 0 <= piece < len(self.nodes[other]) - 1 and _bend(self._heading(other, piece, backward), heading) <= _ALONG_DEG:
                        found.append((other, backward, self.along[other][number]))
        return before[0] if len(before) == len(behind) == 1 and before[0][0] != step.way else None

    def _crossing(self, node: str, road: str, every: bool = False) -> bool:
        """Whether another road meets ``road`` at a node from the side: one of its own kind or a greater one, or with ``every`` any street. A road that
        runs beside it there is none: the map draws a lane, or the other direction, as a way of its own."""
        main = self.tags[road]["highway"] in MAIN_ROADS and not every
        mine = [self._heading(name, number - before, False) for name, number in self.on_node[node] if name == road
                for before in (0, 1) if 0 <= number - before < len(self.nodes[name]) - 1]
        arms = [self._heading(name, number - before, False) for name, number in self.on_node[node] if name != road
                and not (main and self.tags[name]["highway"] not in MAIN_ROADS) for before in (0, 1) if 0 <= number - before < len(self.nodes[name]) - 1]
        return any(all(min(_bend(arm, own), _bend(arm, own + 180.0)) > _ALONG_DEG for own in mine) for arm in arms)

    def has(self, name: str, backward: bool, lanes: Lanes, painted: bool = False) -> bool:
        """Whether the map has these lanes for cars and buses already, and with ``painted`` their arrows."""
        tags = self.tags[name]
        count, closed = _lanes_towards(tags, backward), fit_lane_access(_one_direction(tags, backward))["closed"]
        if count is None or (count - closed, closed) != (lanes.kinds.count("car"), lanes.kinds.count("bus")):
            return False
        if not painted or lanes.arrows is None:
            return True
        cars = [set(arrow.split(";")) - {"none"} for kind, arrow in zip(lanes.kinds, lanes.arrows) if kind == "car"]
        return [set(arrows) for arrows in lane_arrows(tags, backward) or ()] == cars

    def lacks(self, name: str, backward: bool, lanes: Lanes) -> bool:
        """Whether a way further back has fewer lanes for cars than lead from it to the stop line. Where it has other lanes for buses it is left alone."""
        tags = self.tags[name]
        count, closed = _lanes_towards(tags, backward) or 1, fit_lane_access(_one_direction(tags, backward))["closed"]
        return count - closed < lanes.kinds.count("car") and closed == lanes.kinds.count("bus")

    def write(self, wanted: Mapping[str, list[Statement]]) -> int:
        """Cut the ways where the lanes change and state them; how many had to be cut. Turn restrictions name the piece that reaches their node."""
        elements = {way.get("id", ""): way for way in self.root.findall("way")}
        parts: dict[str, list[tuple[str, set[str]]]] = {}
        new_nodes: list[ET.Element] = []
        for name, statements in wanted.items():
            pieces: list[tuple[list[tuple[str, float]], dict[str, str]]] = []
            for nodes in self._cut(name, statements, new_nodes):
                seen = _seen_at((nodes[0][1] + nodes[-1][1]) / 2, statements)
                tags = _tags(self.tags[name], seen) if seen else self.tags[name]
                if pieces and pieces[-1][1] == tags:
                    pieces[-1][0].extend(nodes[1:])
                else:
                    pieces.append((nodes, tags))
            whole = max(range(len(pieces)), key=lambda index: (pieces[index][0][-1][1] - pieces[index][0][0][1], -index))
            way, place, parts[name] = elements[name], list(self.root).index(elements[name]), []
            self.root.remove(way)
            for index, (nodes, tags) in enumerate(pieces):
                number = name if index == whole else str(PART * _PARTS_APART * (index + 1) + int(name))
                element = ET.Element("way", {**way.attrib, "id": number})
                element.extend([ET.Element("nd", ref=ref) for ref, _place in nodes] + [ET.Element("tag", k=key, v=value) for key, value in tags.items()])
                self.root.insert(place + index, element)
                parts[name].append((number, {ref for ref, _place in nodes}))
        used = {ref for row in parts.values() for _number, refs in row for ref in refs}
        new_nodes = [node for node in new_nodes if node.get("id") in used]
        at = 1 + max((index for index, element in enumerate(self.root) if element.tag == "node"), default=-1)
        for node in reversed(new_nodes):
            self.root.insert(at, node)
        _name_the_parts(self.root, parts)
        return sum(len(row) > 1 for row in parts.values())

    def _cut(self, name: str, statements: Sequence[Statement], new_nodes: list[ET.Element]) -> list[list[tuple[str, float]]]:
        """A way in pieces, each the nodes with their metres from its first one, cut where a statement about it begins or ends and at stop lines:
        what one approach says ends there for another one further on."""
        line, cuts = list(zip(self.nodes[name], self.along[name])), set()
        lights = {place for statement in statements if statement.first < (place := statement.step.place(0.0)) < statement.last}
        for place in sorted({value for statement in statements for value in (statement.first, statement.last)} | lights):
            near = min(line, key=lambda node: abs(node[1] - place))
            if abs(near[1] - place) > 1.0 and min(place, line[-1][1] - place) >= _SHORT_M:
                at = next(index for index, (_ref, metres) in enumerate(line) if metres > place)
                (first, before), (second, after) = line[at - 1], line[at]
                near, share = (str(_NEW_NODES + len(self.point)), place), (place - before) / (after - before)
                x, y = self.point[near[0]] = tuple(a + (b - a) * share for a, b in zip(self.point[first], self.point[second]))
                new_nodes.append(ET.Element("node", id=near[0], lat=f"{y / 110_574.0:.7f}", lon=f"{x / (111_320.0 * math.cos(self._lat)):.7f}", version="1"))
                line.insert(at, near)
            elif abs(near[1] - place) > 1.0:
                continue  # so near to an end of the way that the piece would be shorter than a car with its gap
            cuts.add(near[0])
        pieces = [[line[0]]]
        for node in line[1:]:
            pieces[-1].append(node)
            if node[0] in cuts and node is not line[-1]:
                pieces.append([node])
        return pieces


def _seen_at(place: float, statements: Sequence[Statement]) -> dict[bool, Lanes]:
    """The lanes that were seen at a place on a way and that the map lacks, by direction. Where two approaches have been seen on one piece it belongs
    to the one it leads to; what lies behind a stop line comes last."""
    here: dict[bool, tuple[tuple[bool, float], Lanes | None]] = {}
    for statement in statements:
        before_m, backward = statement.step.before_m(place), statement.step.backward
        rank = before_m < 0.0, abs(before_m)
        if statement.first <= place <= statement.last and (backward not in here or rank < here[backward][0]):
            here[backward] = rank, statement.lanes
    return {backward: lanes for backward, (_rank, lanes) in here.items() if lanes is not None}


def _bend(first: float, second: float) -> float:
    return abs((first - second + 180.0) % 360.0 - 180.0)


def _one_direction(tags: Mapping[str, str], backward: bool) -> dict[str, str]:
    """The tags without those that speak of single lanes of the other direction."""
    other = "forward" if backward else "backward"
    return {key: value for key, value in tags.items() if is_one_way(tags) or is_reversed(tags) or not (
        "lanes" in key.split(":") and other in key.split(":") and key != f"lanes:{other}")}


def _tags(tags: Mapping[str, str], here: Mapping[bool, Lanes]) -> dict[str, str]:
    """The tags of a piece of a way with the lanes of one direction, or of both, as they were seen."""
    single, stated = is_one_way(tags) or is_reversed(tags), dict(tags)
    for backward, lanes in here.items():
        side, other = "" if single else ":backward" if backward else ":forward", "forward" if backward else "backward"
        for key in tags:  # a value for every lane of the old number, or a count of some of them
            words = key.split(":")
            if ("lanes" in words or words[0] == "placement") and (single or other not in words):
                stated.pop(key, None)
        if lanes.arrows and set(lanes.arrows) - {"none", "unreadable"}:
            stated[f"turn:lanes{side}"] = "|".join("none" if arrow == "unreadable" else arrow for arrow in lanes.arrows)
        if "bus" in lanes.kinds:
            stated[f"bus:lanes{side}"] = "|".join("designated" if kind == "bus" else "yes" for kind in lanes.kinds)
            stated[f"vehicle:lanes{side}"] = "|".join("no" if kind == "bus" else "yes" for kind in lanes.kinds)
    count = {backward: len(here[backward].kinds) if backward in here else _lanes_towards(tags, backward) or 1 for backward in (False, True)}
    if single:
        stated["lanes"] = str(count[is_reversed(tags)])
    else:
        stated |= {"lanes": str(sum(count.values())), "lanes:forward": str(count[False]), "lanes:backward": str(count[True])}
    return {**stated, "astra:lanes": "seen"}


def _name_the_parts(root: ET.Element, parts: Mapping[str, list[tuple[str, set[str]]]]) -> None:
    """Let every turn restriction name the piece of a cut way that reaches its node."""
    nodes_of = {way.get("id"): {node.get("ref", "") for node in way.findall("nd")} for way in root.findall("way")}
    for relation in root.findall("relation"):
        members = relation.findall("member")
        via = {node for member in members if member.get("role") == "via"
               for node in ([member.get("ref")] if member.get("type") == "node" else nodes_of.get(member.get("ref"), ()))}
        for member in members:
            if member.get("type") == "way" and member.get("role") != "via" and member.get("ref") in parts:
                member.set("ref", next((number for number, nodes in parts[member.get("ref", "")] if nodes & via), member.get("ref", "")))
