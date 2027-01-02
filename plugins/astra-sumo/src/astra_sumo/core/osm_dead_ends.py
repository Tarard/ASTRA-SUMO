"""Where a street ends for cars although its line goes on: at a bollard or a closed gate, and where only a closed street leads on.

netconvert reads no barriers, and a street that is closed by a tag it does not read is closed after the import. Cars drove through the
bollards of 5 streets in Hamburg, 13 in Zurich and 13 in Ingolstadt (January 2027). Both are stated here on pieces of ways, in ASTRA's own
copy of the extract, before netconvert reads it: every later step finds the piece closed, and netconvert lets cars turn back in front of it.

**Barriers** (``stops_cars``). The access tags of the node decide, read like those of a road (``osm_access``). Without any, what stands on the
road stops cars: for a bollard "access=no, foot=yes, bicycle=yes and similar like mofa=yes and moped=yes are implied" (OSM wiki). A gate
without any is open unless it is ``locked``: the wiki implies nothing for it. Of the 85 bollards on car roads of the three maps 29 ban cars by a
tag of their own, 2 let them in and 54 say nothing; of 47 gates it is 13, 10 and 24. In a one-way street only a ban in so many words counts:
nobody could leave the street in front of the barrier, so what its kind implies cannot be meant (Brauerstrasse, Zurich: cars park there).

A barrier is a point and a network is made of roads, so ``PIECE_M`` of the street are closed from the barrier on, towards the nearer crossing.
Where less than that would be left before the crossing the piece goes up to it, and where the crossing is nearer than ``PIECE_M`` the rest lies on
the other side of the barrier. The piece has the access tags of the barrier: buses, cycles and walkers go on where these let them. Cars turn back in
front of it on both sides.

**Streets that are cut off** (``_cut_off``). A one-way street that leads only to a closed one takes cars in and never lets them out, and behind a
closed one nobody comes in. A place that cars could reach and leave by the one-way tags alone, and cannot any more with what is closed, is
closed to them as well. Where the roads of the extract end cars leave and come in: nobody knows what lies beyond the box (``_edge_of``).

Streets that are cut off together are one pocket. A pocket with a main road in it stays open and is named in the report: there the map lacks a
way out rather than the city (an extract of January 2027 had 777 m behind a secondary road that runs into a piece for buses).

**Turning back beside a bus lane** (``ways_back_at_ends``). netconvert gives the link back at the end of a street to the innermost lane alone. Where that
is a bus lane, the cars beside it have none (Limmatquai, Zurich). The last compile of the import states it for the lane beside.
"""
from __future__ import annotations

import itertools
import math
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence, Set
from pathlib import Path
from typing import NamedTuple

from .osm_access import _ACCESS_KEYS, _CAR_ROADS, _let_in, closed_to_cars
from .osm_lanes import MAIN_ROADS, is_one_way, is_reversed

# Long enough that no join of junctions takes the two ends of the piece for one place (split_junctions: 10 m between nodes, 7.5 m of road).
PIECE_M = 20.0
_SAME_PLACE_M = 1.0
_CAR_KEYS = ("motorcar", "motor_vehicle", "vehicle", "access")  # the most specific first
# What stands on a road for good, or leaves room for walkers and cycles only.
_OBSTACLES = frozenset({"bollard", "block", "jersey_barrier", "planter", "log", "debris", "chain", "bar", "fence", "wall", "cycle_barrier",
                        "motorcycle_barrier", "kissing_gate", "stile", "turnstile", "bus_trap", "sump_buster"})
# The parts of a way that is cut, and the new nodes, are numbered from here on: the number on the map is the rest by this one.
PART = 10**12
_CUT_OFF = "cut_off"
_OUTSIDE = ""  # all that lies beyond the edge of the extract, as one place
_ON_A_CROSSING = "on_a_crossing"  # the map does not say which of its roads are closed
_IN_A_ONE_WAY_STREET = "one_way_street_without_a_ban"

Ways = Mapping[str, tuple[Mapping[str, str], Sequence[str]]]
Places = Mapping[str, tuple[float, float]]  # nodes: lon, lat
Segment = frozenset[str]  # two nodes that follow each other on a way
Box = tuple[float, float, float, float]  # west, south, east, north


class Piece(NamedTuple):
    """A run of nodes of a way, and why it is closed to cars: a barrier (its node), ``_CUT_OFF``, or None where the way goes on as it is."""
    nodes: list[str]
    why: str | None


class DeadEnds(NamedTuple):
    nodes: dict[str, tuple[float, float]]  # new nodes, where a piece behind a barrier ends
    ways: dict[str, list[Piece]]  # the ways that are closed or cut, along their line
    barriers: list[str]  # the nodes of the barriers that close a street
    left_open: dict[str, str]  # the other barriers that would stop cars, and why they do not: ``_ON_A_CROSSING``, ``_IN_A_ONE_WAY_STREET``
    barrier_m: float
    cut_off_m: float
    pockets_left_open: list[dict[str, object]]  # what is cut off with a main road in it: metres, ways, and its main roads


def stops_cars(tags: Mapping[str, str]) -> bool:
    """Whether the barrier on a node keeps the cars of the public from driving on."""
    own = next((tags[key].strip().lower() for key in _CAR_KEYS if key in tags), None)
    if own is not None:
        return _let_in(own) is not None
    kind = tags.get("barrier", "")
    return kind in _OBSTACLES or "gate" in kind and tags.get("locked") == "yes"


def _metres(first: tuple[float, float], second: tuple[float, float]) -> float:
    (lon1, lat1), (lon2, lat2) = first, second
    return math.hypot((lon2 - lon1) * 111_320.0 * math.cos(math.radians(lat1)), (lat2 - lat1) * 110_574.0)


def dead_ends(ways: Ways, places: Places, barriers: Mapping[str, Mapping[str, str]], box: Box | None = None) -> DeadEnds:
    """The pieces of ways to close to cars: behind barriers, and where what is closed cuts a street off.

    ``ways`` maps a way id to its tags and node ids, ``places`` a node id to (lon, lat), ``barriers`` a node with a barrier to its tags.
    ``box``: west, south, east and north of the area of the build, where it is known.
    """
    roads = {way_id: (tags, [node for node, _same in itertools.groupby(nodes)])  # a way may have a node twice in a row
             for way_id, (tags, nodes) in ways.items() if tags.get("highway") in _CAR_ROADS}
    edge = _edge_of(roads, places, box)
    roads = {way_id: (tags, [node for node in nodes if node in places]) for way_id, (tags, nodes) in roads.items()}
    places = dict(places)
    for_cars = {way_id: way for way_id, way in roads.items() if any(_directions(way[0], closed=True))}
    beside: dict[str, list[tuple[str, str]]] = defaultdict(list)  # node: the next nodes on the streets for cars, each with its way
    for way_id, (_tags, nodes) in for_cars.items():
        for first, second in zip(nodes, nodes[1:]):
            beside[first].append((way_id, second))
            beside[second].append((way_id, first))
    closed: dict[str, dict[Segment, str]] = defaultdict(dict)
    found, left_open, new_nodes, barrier_m = [], {}, {}, 0.0

    def close(node: str, arm: tuple[str, str], wanted: float) -> float:
        """Close ``wanted`` metres of the street on one side of a barrier, or all of it up to the next crossing; the metres that are closed."""
        street, metres = _up_to_the_next_crossing(beside, places, node, arm)
        wanted = left = wanted if metres >= wanted + PIECE_M else metres
        for way_id, first, second in street:
            length, segment = _metres(places[first], places[second]), frozenset((first, second))
            if length > left + _SAME_PLACE_M and segment not in closed[way_id]:
                # The piece ends between two nodes of the map.
                new, share = str(PART + int(node)), left / length
                places[new] = new_nodes[new] = tuple(a + (b - a) * share for a, b in zip(places[first], places[second]))
                nodes = for_cars[way_id][1]
                nodes.insert(1 + next(at for at, pair in enumerate(zip(nodes, nodes[1:])) if set(pair) == segment), new)
                for end, other in ((first, second), (second, first)):
                    beside[end][beside[end].index((way_id, other))] = way_id, new
                beside[new] = [(way_id, first), (way_id, second)]
                length, segment = left, frozenset((first, new))
            closed[way_id][segment] = node
            left -= length
            if left <= _SAME_PLACE_M:
                break
        return wanted

    for node in (node for node, tags in barriers.items() if len(beside[node]) > 1 and stops_cars(tags)):
        if len(beside[node]) > 2:
            left_open[node] = _ON_A_CROSSING
            continue
        if not any(key in barriers[node] for key in _CAR_KEYS) and any(not all(_directions(for_cars[way_id][0], closed=False)) for way_id, _ in beside[node]):
            left_open[node] = _IN_A_ONE_WAY_STREET
            continue
        found.append(node)
        near, far = sorted(beside[node], key=lambda arm: _up_to_the_next_crossing(beside, places, node, arm)[1])
        metres = close(node, near, PIECE_M)
        if PIECE_M - metres > _SAME_PLACE_M and far in beside[node]:
            metres += close(node, far, PIECE_M - metres)
        barrier_m += metres
    cut_off_m, left_open_pockets = 0.0, []
    for pocket in _cut_off(roads, for_cars, closed, edge):
        metres = sum(_metres(*(places[node] for node in segment)) for _way_id, segment in pocket)
        main = sorted({way_id for way_id, _segment in pocket if for_cars[way_id][0]["highway"] in MAIN_ROADS})
        if main:
            left_open_pockets.append({"metres": round(metres), "main_roads": main, "ways": sorted({way_id for way_id, _segment in pocket})})
            continue
        cut_off_m += metres
        for way_id, segment in pocket:
            closed[way_id][segment] = _CUT_OFF
    return DeadEnds(new_nodes, {way_id: _pieces(for_cars[way_id][1], segments) for way_id, segments in sorted(closed.items())},
                    found, left_open, barrier_m, cut_off_m, left_open_pockets)


def _directions(tags: Mapping[str, str], closed: bool) -> tuple[bool, bool]:
    """Whether cars may drive a road along its line, and against it: by its one-way tags, and with ``closed`` by its access tags as well."""
    along, against = not is_reversed(tags), not is_one_way(tags)
    return (along and not closed_to_cars(tags, "forward"), against and not closed_to_cars(tags, "backward")) if closed else (along, against)


def _up_to_the_next_crossing(beside: Mapping[str, list[tuple[str, str]]], places: Places, node: str,
                             arm: tuple[str, str]) -> tuple[list[tuple[str, str, str]], float]:
    """The street on one side of a barrier as far as the next crossing or its end: (way, node, next node), and its metres."""
    street, metres = [], 0.0
    while True:
        way_id, onward = arm
        street.append((way_id, node, onward))
        metres += _metres(places[node], places[onward])
        rest = [other for other in beside[onward] if other != (way_id, node)]
        if len(rest) != 1 or onward == street[0][1]:
            return street, metres
        node, arm = onward, rest[0]


def _edge_of(roads: Ways, places: Places, box: Box | None) -> set[str]:
    """The nodes where the extract ends and a road may go on: the ends of ways outside the box, and the nodes beside one that the file lacks."""
    found = set()
    for _tags, nodes in roads.values():
        known = [node in places for node in nodes]
        found.update(node for at, node in enumerate(nodes) if known[at] and not all(known[max(at - 1, 0):at + 2]))
        if box:
            west, south, east, north = box
            found.update(node for node in {nodes[0], nodes[-1]} & places.keys()
                         if not (west <= places[node][0] <= east and south <= places[node][1] <= north))
    return found


def _cut_off(roads: Ways, for_cars: Ways, closed: Mapping[str, Mapping[Segment, str]], edge: Set[str]) -> list[list[tuple[str, Segment]]]:
    """The open pieces of road that cars could reach and leave by the one-way tags alone, and cannot with what is closed: one list, of ways
    and their segments, for every pocket that hangs together."""
    def arcs(of: Ways, lawful: bool) -> list[tuple[str, str]]:
        found = []
        for way_id, (tags, nodes) in of.items():
            along, against = _directions(tags, closed=lawful)
            shut = closed.get(way_id, {}) if lawful else {}
            for first, second in zip(nodes, nodes[1:]):
                if frozenset((first, second)) not in shut:
                    found += [(first, second)] * along + [(second, first)] * against
        return found

    all_arcs = arcs(roads, False)
    entered, left = {end for _start, end in all_arcs}, {start for start, _end in all_arcs}
    ends = edge & (entered | left)
    outside = [(node, _OUTSIDE) for node in sorted(entered - left | ends)] + [(_OUTSIDE, node) for node in sorted(left - entered | ends)]
    before, after = _in_the_net(all_arcs + outside), _in_the_net(arcs(for_cars, True) + outside)
    beside: dict[str, list[tuple[str, Segment]]] = defaultdict(list)  # node that is cut off: what is cut off beside it
    for way_id, (_tags, nodes) in for_cars.items():
        for segment in map(frozenset, zip(nodes, nodes[1:])):
            if before >= segment and not after >= segment and segment not in closed.get(way_id, {}):
                for node in segment - after:
                    beside[node].append((way_id, segment))
    pockets, seen = [], set()
    for start in beside:
        todo, pocket = [start], {}
        while todo:
            node = todo.pop()
            if node not in seen:
                seen.add(node)
                pocket.update(dict.fromkeys(beside[node]))
                todo += [other for _way_id, segment in beside[node] for other in segment - after]
        if pocket:
            pockets.append(list(pocket))
    return pockets


def _in_the_net(arcs: list[tuple[str, str]]) -> set[str]:
    """The nodes of the largest part of a road graph in which every place can be reached from every other one, and those that cars come to from
    beyond the extract and leave for it again."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    number = {node: at for at, node in enumerate(dict.fromkeys(node for arc in arcs for node in arc))}
    if not number:
        return set()
    starts, ends = zip(*((number[start], number[end]) for start, end in arcs))
    _count, part = connected_components(coo_matrix(([1] * len(arcs), (starts, ends)), shape=(len(number), len(number))), connection="strong")
    sizes = Counter(part.tolist())
    kept = {max(sizes, key=lambda name: (sizes[name], -name)), *(part[at] for node, at in number.items() if node == _OUTSIDE)}
    return {node for node, at in number.items() if part[at] in kept}


def _pieces(nodes: Sequence[str], closed: Mapping[Segment, str]) -> list[Piece]:
    """A way as the runs of its nodes that are open, or closed for one reason."""
    pieces: list[Piece] = []
    for first, second in zip(nodes, nodes[1:]):
        why = closed.get(frozenset((first, second)))
        if pieces and pieces[-1].why == why:
            pieces[-1].nodes.append(second)
        else:
            pieces.append(Piece([first, second], why))
    return pieces


def _passed_by(barrier: Mapping[str, str]) -> dict[str, str]:
    """The access tags of a barrier, with what its kind implies where it says nothing of cars."""
    own = {key: value for key, value in barrier.items() if key in _ACCESS_KEYS}
    return own if any(key in own for key in _CAR_KEYS) else {"motor_vehicle": "no", "moped": "yes", **own}


def write_dead_ends(root: ET.Element, ends: DeadEnds, barriers: Mapping[str, Mapping[str, str]]) -> None:
    """Cut the ways of an OSM tree into the pieces of ``dead_ends`` and close those to cars.

    The longest piece that stays open keeps the number of the way. Turn restrictions name the piece that reaches their junction.
    """
    at = 1 + max((index for index, element in enumerate(root) if element.tag == "node"), default=-1)
    for name, (lon, lat) in reversed(ends.nodes.items()):
        root.insert(at, ET.Element("node", id=name, lat=f"{lat:.7f}", lon=f"{lon:.7f}", version="1"))
    parts: dict[str, list[tuple[str, set[str]]]] = {}
    for way in [way for way in root.findall("way") if way.get("id") in ends.ways]:
        way_id, pieces = way.get("id", ""), ends.ways[way.get("id", "")]
        whole = max(range(len(pieces)), key=lambda index: (pieces[index].why is None, len(pieces[index].nodes), -index))
        tags = {tag.get("k", ""): tag.get("v", "") for tag in way.findall("tag")}
        parts[way_id] = []
        place = list(root).index(way)
        root.remove(way)
        for index, piece in enumerate(pieces):
            number = way_id if index == whole else str(PART * (index + 1) + int(way_id))
            mine = dict(tags)
            if piece.why in barriers:
                mine = {key: value for key, value in tags.items() if key.split(":", 1)[0] not in _CAR_KEYS}
                mine |= {**_passed_by(barriers[piece.why]), "astra:closed_by": f"barrier {piece.why}"}
            elif piece.why:
                mine = {key: value for key, value in tags.items() if key.split(":", 1)[0] != "motorcar"}
                mine |= {"motorcar": "no", "astra:closed_by": piece.why}
            element = ET.Element("way", {**way.attrib, "id": number})
            element.extend([ET.Element("nd", ref=node) for node in piece.nodes] + [ET.Element("tag", k=key, v=value) for key, value in mine.items()])
            root.insert(place + index, element)
            parts[way_id].append((number, set(piece.nodes)))
    if not parts:
        return
    nodes_of = {way.get("id"): {node.get("ref", "") for node in way.findall("nd")} for way in root.findall("way")}
    for relation in root.findall("relation"):
        members = relation.findall("member")
        via = {node for member in members if member.get("role") == "via"
               for node in ([member.get("ref")] if member.get("type") == "node" else nodes_of.get(member.get("ref"), ()))}
        for member in members:
            if member.get("type") == "way" and member.get("role") != "via" and member.get("ref") in parts:
                member.set("ref", next((number for number, nodes in parts[member.get("ref", "")] if nodes & via), member.get("ref", "")))


def ways_back_at_ends(net_file: Path, osm_file: Path, stated: Collection[tuple[str, int, str, int]] = ()) -> list[tuple[str, int, str, int]]:
    """The links back (edge, lane, edge, lane) of the roads that no car can leave: between the innermost lanes that cars may use.

    A road is no end that gets a way on by the links ``stated`` in the same compile, and nobody turns back where the map forbids it."""
    from .lane_joins import read_lane_net, turns_against_osm

    net = read_lane_net(net_file)
    forbidden, ways_on = turns_against_osm(net, osm_file), {link[0] for link in stated}
    found = []
    for edge, (start, end) in net.edges.items():
        lanes, back = net.car_lanes(edge), [other for other in net.car_edges(net.outgoing.get(end, ())) if net.edges[other] == (end, start)]
        if lanes and back and edge not in ways_on and (edge, back[0]) not in forbidden and not any(net.car_links(edge).values()):
            found.append((edge, lanes[-1], back[0], net.car_lanes(back[0])[-1]))
    return sorted(found)
