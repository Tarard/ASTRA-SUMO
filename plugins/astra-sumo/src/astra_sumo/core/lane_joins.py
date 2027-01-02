"""Lanes that cross, lead nowhere, end or begin at a node, and the form of a node where a carriageway splits or merges.

OpenStreetMap gives the number of lanes of a way, not what each lane does where the number changes, and netconvert
connects the lanes of an approach by rules of its own. Ten things then come out in a way no road is built:

- A join of several nodes takes a way from cars that nobody forbids: the lanes are dealt out anew at the joined junction
  (``split_junctions.lost_ways`` finds it, ``ways_back`` of ``lane_joins`` brings it back).
- The ways on of a road start in a lane closed to cars, and no car lane has them (``held_turn_connections``).
- A restriction with an exception takes all ways on from a road; the build of the vehicle roads alone has them
  (``reference_connections_for``).
- Two lanes of one approach lead into one road in crossed order: the right lane into its left lanes, the left lane
  into one on the right. The two streams conflict inside the node, and one of them waits for every gap in the other
  (``crossed_lane_connections``). The same lanes are connected in their order across the road.
- A lane painted for two turns keeps one of them, or lanes lead another way than they are painted. Where the arrows fit
  the ways on clearly, the lanes of the approach follow them, connections taken away as well as added
  (``painted_lane_connections``). What is still lost is counted (``lost_painted_turns``).
- A car lane keeps no connection while a lane near it leads into several lanes of a road or into two roads. The lanes
  share these ways on (``shared_exit_connections``).
- A car lane keeps no connection while the lane beside it goes on into a road that has a car lane nobody feeds.
  Every vehicle of the approach then queues in the lanes that do go on (``dead_lane_connections``).
- One carriageway goes on with fewer or more car lanes and nothing else joins. The ending lane keeps no connection
  and vehicles in it stand until they are let into the neighbour lane, or the new lane is fed by nobody
  (``lane_count_connections``). The ending lane gets a connection into its neighbour's lane and the node
  becomes a ``zipper`` node; the new lane is fed by the lane that feeds the one beside it.
- A road is fed on one side of a bus or cycle lane between its car lanes while a turn leaves it from the other side: no
  car gets there. The road that feeds it leads into the nearest car lane of the other side as well
  (``parted_road_connections``).
- One carriageway splits in two or two merge into one, and because the two edges run side by side for a while
  netconvert makes the whole overlap one junction: an area tens of metres long with edge stubs under a metre
  (``thin_node_shapes``). The node gets a band a few metres deep across the single edge, so the two edges keep
  their length.

Each function reads a streamed view of a built net (``read_lane_net``) and returns rows; ``lane_joins`` runs
them and gives the connection rows and node rows for netconvert's plain files. Nothing is written to the net read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import gzip
import itertools
import math
import re
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping, Sequence
import xml.etree.ElementTree as ET

DEFAULT_LANE_WIDTH_M = 3.2
# A split or merge node is given the band when a car lane inside it is this long or longer.
THIN_NODE_MIN_AREA_M = 20.0
THIN_NODE_DEPTH_M = 2.0
# A change of direction beyond this is a turn back.
TURN_BACK_DEG = 150.0
# A left arrow fits a way on that bends this far to the right at most, and the other way round.
ARROW_TOLERANCE_DEG = 10.0
TURN_BESIDE_STRAIGHT_DEG = 25.0
STRAIGHT_ON_DEG = 60.0
# Two ways to match paint and directions must differ by this much, summed over the ways, for the better one to be clear.
CLEAR_MATCH_DEG = 20.0
REPORT_ROW_LIMIT = 20


@dataclass(frozen=True)
class Lane:
    index: int
    car: bool
    width: float
    shape: str
    to_left: bool = True  # a car may change to the lane on its left (``changeLeft``), and to the right
    to_right: bool = True


@dataclass
class LaneNet:
    """What the rules need of a net: normal edges with their lanes, car connections by lane, node types and the
    longest car lane inside each node."""

    edges: dict[str, tuple[str, str]] = field(default_factory=dict)  # edge: from node, to node
    lanes: dict[str, list[Lane]] = field(default_factory=dict)
    links: dict[str, dict[int, set[tuple[str, int]]]] = field(default_factory=dict)  # edge: lane: (to edge, to lane)
    node_types: dict[str, str] = field(default_factory=dict)
    area_m: dict[str, float] = field(default_factory=dict)
    incoming: dict[str, list[str]] = field(default_factory=dict)
    outgoing: dict[str, list[str]] = field(default_factory=dict)
    left_hand: bool = False
    types: dict[str, str] = field(default_factory=dict)  # edge: road class
    # What a lane closed to cars leads into, per edge and road on: (lane, lane of the road, open to cars by its own rights).
    closed_links: dict[tuple[str, str], list[tuple[int, int, bool]]] = field(default_factory=dict)
    turnarounds: set[tuple[str, str]] = field(default_factory=set)  # pairs that only SUMO's turnaround connects
    undone: list[str] = field(default_factory=list)  # approaches whose change would have put a path out of reach

    def car_lanes(self, edge_id: str) -> list[int]:
        return [lane.index for lane in self.lanes.get(edge_id, ()) if lane.car]

    def car_edges(self, edge_ids: Iterable[str]) -> list[str]:
        return sorted(edge_id for edge_id in edge_ids if self.car_lanes(edge_id))

    def car_links(self, edge_id: str) -> dict[int, set[tuple[str, int]]]:
        """The car lanes of an edge with the car lanes each leads into."""
        stated = self.links.get(edge_id, {})
        return {index: set(stated.get(index, ())) for index in self.car_lanes(edge_id)}


def _root_attributes(net_file: Path) -> dict[str, str]:
    with net_file.open("rb") as stream:
        for _, element in ET.iterparse(stream, events=("start",)):
            return dict(element.attrib)
    return {}


def read_lane_net(net_file: Path) -> LaneNet:
    from .osm_access import _permission_set
    from .split_junctions import _elements

    net = LaneNet(left_hand=_root_attributes(Path(net_file)).get("lefthand", "false").lower() in {"true", "1", "yes"})
    car: set[tuple[str, int]] = set()
    onward: set[tuple[str, str]] = set()
    for element in _elements(Path(net_file)):
        if element.tag == "edge":
            edge_id, function = element.get("id", ""), element.get("function")
            if function == "internal":
                node_id = edge_id[1:].rpartition("_")[0]
                for lane in element.findall("lane"):
                    if "passenger" in _permission_set(lane.attrib):
                        net.area_m[node_id] = max(net.area_m.get(node_id, 0.0), float(lane.get("length", "0")))
            elif not function:
                rows = []
                for lane in element.findall("lane"):
                    attributes = lane.attrib if "allow" in lane.attrib or "disallow" in lane.attrib else element.attrib
                    rows.append(Lane(int(lane.get("index", "0")), "passenger" in _permission_set(attributes),
                                     float(lane.get("width", DEFAULT_LANE_WIDTH_M)), lane.get("shape", ""),
                                     *(name not in lane.attrib or bool({"passenger", "all"} & set(lane.attrib[name].split()))
                                       for name in ("changeLeft", "changeRight"))))
                rows.sort(key=lambda lane: lane.index)
                net.edges[edge_id] = (element.get("from", ""), element.get("to", ""))
                net.lanes[edge_id] = rows
                net.types[edge_id] = (element.get("type") or "").split("|")[0].removeprefix("highway.")
                car.update((edge_id, lane.index) for lane in rows if lane.car)
                net.incoming.setdefault(element.get("to", ""), []).append(edge_id)
                net.outgoing.setdefault(element.get("from", ""), []).append(edge_id)
        elif element.tag == "junction" and element.get("type") != "internal":
            net.node_types[element.get("id", "")] = element.get("type") or ""
        elif element.tag == "connection" and element.get("from") in net.edges and element.get("to") in net.edges:
            start = (element.get("from"), int(element.get("fromLane", "0")))
            end = (element.get("to"), int(element.get("toLane", "0")))
            # A connection with its own permissions (a turn only buses may take) is open to those classes only.
            own = "passenger" in _permission_set(element.attrib) if {"allow", "disallow"} & element.attrib.keys() else True
            if own and start in car and end in car:
                net.links.setdefault(start[0], {}).setdefault(start[1], set()).add(end)
                (net.turnarounds if element.get("dir") == "t" else onward).add((start[0], end[0]))
            else:
                net.closed_links.setdefault((start[0], end[0]), []).append((start[1], end[1], own))
    net.turnarounds -= onward
    return net


def _next_car_lanes(net: LaneNet, edge_id: str, index: int) -> list[int]:
    """The next car lane on each side of a lane, the lower index first."""
    lanes = net.car_lanes(edge_id)
    return [lane for lane in (max((lane for lane in lanes if lane < index), default=None),
                              min((lane for lane in lanes if lane > index), default=None)) if lane is not None]


def _car_lane_groups(net: LaneNet, edge_id: str) -> dict[int, int]:
    """The group of each car lane: lanes side by side, between which a car can change. A lane closed to cars parts them."""
    groups: dict[int, int] = {}
    for index in net.car_lanes(edge_id):
        groups[index] = groups[index - 1] if index - 1 in groups else len(set(groups.values()))
    return groups


def undrivable_paths(net: LaneNet) -> list[tuple[str, ...]]:
    """Roads in a row that no car can drive although every turn between two of them is there.

    A bus lane that begins between the car lanes parts them: a car that comes in on its left never reaches the right
    turn on its other side and waits at the junction for good. Lists of turns do not show it, only the lanes followed
    from road to road do. Every path named here is as short as it can be: it runs through roads with parted car lanes and
    ends its search where a car can be in any of them, for what comes after does not depend on what came before.
    """
    groups = {edge_id: _car_lane_groups(net, edge_id) for edge_id in net.edges}
    parted = {edge_id for edge_id, lanes in groups.items() if len(set(lanes.values())) > 1}
    onward: dict[tuple[str, int], set[tuple[str, int]]] = {}
    turns: dict[str, set[str]] = {}
    for edge_id, lanes in groups.items():
        for index, targets in net.car_links(edge_id).items():
            for to_edge, to_lane in targets:
                onward.setdefault((edge_id, lanes[index]), set()).add((to_edge, groups[to_edge][to_lane]))
                turns.setdefault(edge_id, set()).add(to_edge)
    found: list[tuple[str, ...]] = []
    for start in sorted(edge_id for edge_id, targets in turns.items() if targets & parted):
        paths = [((start,), {(start, group) for group in set(groups[start].values())})]
        while paths:
            path, reached = paths.pop()
            for to_edge in sorted(turns.get(path[-1], set()) - set(path)):
                there = {place for at in reached for place in onward.get(at, ()) if place[0] == to_edge}
                if not there:
                    found.append((*path, to_edge))
                elif len(there) < len(set(groups[to_edge].values())):
                    paths.append(((*path, to_edge), there))
    # A path that holds a shorter one says nothing new.
    known = set(found)
    return sorted(path for path in known if not any(path[at:] in known for at in range(1, len(path) - 1)))


MAIN_ROADS = frozenset(f"{name}{end}" for name in ("motorway", "trunk", "primary", "secondary", "tertiary") for end in ("", "_link"))


def held_turns(net: LaneNet, banned_turns: Collection[tuple[str, str]] = ()) -> list[tuple[str, str]]:
    """Turns between two car roads that only a lane closed to cars leads into and that nobody forbids.

    A connection with rights of its own (a turn OSM leaves to bicycles) says that cars may not turn there."""
    there = {(edge_id, to_edge) for edge_id in net.edges for targets in net.car_links(edge_id).values() for to_edge, _ in targets}
    return sorted(turn for turn, rows in net.closed_links.items()
                  if turn not in there and turn not in set(banned_turns) and all(own for *_, own in rows)
                  and net.car_lanes(turn[0]) and net.car_lanes(turn[1]) and net.edges[turn[1]][1] != net.edges[turn[0]][0])


def roads_without_a_way_through(net: LaneNet, classes: Collection[str] = MAIN_ROADS) -> list[dict[str, str]]:
    """The roads of the given classes that cars cannot leave, or not enter, although a car road goes on there.

    A turn back is no way on. ``no way out`` and ``no way in`` name the place itself, ``no way to an exit`` and ``no way
    from an entry`` the roads whose only ways on or in end at such a place. An end of the network is no fault."""
    def turns_back(edge_id: str, to_edge: str) -> bool:
        return (edge_id, to_edge) in net.turnarounds or (net.edges[to_edge] == net.edges[edge_id][::-1]
                                                        and abs(_turn_deg(net, edge_id, to_edge)) > TURN_BACK_DEG)

    on: dict[str, set[str]] = {edge_id: set() for edge_id in net.edges if net.car_lanes(edge_id)}
    into: dict[str, set[str]] = {edge_id: set() for edge_id in on}
    for edge_id in on:
        for to_edge in {to_edge for targets in net.car_links(edge_id).values() for to_edge, _ in targets}:
            if not turns_back(edge_id, to_edge):
                on[edge_id].add(to_edge)
                into[to_edge].add(edge_id)

    def reached(starts: Iterable[str], step: Mapping[str, set[str]]) -> set[str]:
        seen, todo = set(starts), list(starts)
        while todo:
            new = step[todo.pop()] - seen
            seen |= new
            todo += new
        return seen

    exits = [edge_id for edge_id in on if not any(net.edges[other][1] != net.edges[edge_id][0]
                                                  for other in net.car_edges(net.outgoing.get(net.edges[edge_id][1], ())))]
    entries = [edge_id for edge_id in on if not any(net.edges[other][0] != net.edges[edge_id][1]
                                                    for other in net.car_edges(net.incoming.get(net.edges[edge_id][0], ())))]
    leaving, entered = reached(exits, into), reached(entries, on)
    rows = []
    for edge_id in sorted(on):
        faults = [name for name, wrong in (("no way out", not on[edge_id] and edge_id not in leaving),
                                           ("no way in", not into[edge_id] and edge_id not in entered),
                                           ("no way to an exit", bool(on[edge_id]) and edge_id not in leaving),
                                           ("no way from an entry", bool(into[edge_id]) and edge_id not in entered)) if wrong]
        if faults and net.types.get(edge_id) in classes:
            rows.append({"edge": edge_id, "class": net.types[edge_id], "fault": ", ".join(faults)})
    return sorted(rows, key=lambda row: ("out" not in row["fault"] and "way in" not in row["fault"], row["edge"]))


def drivable_review(before: LaneNet, after: LaneNet, banned_turns: Collection[tuple[str, str]] = (),
                    kept_shut: Collection[tuple[str, str]] = ()) -> dict[str, Any]:
    """What a car cannot drive in ``after``: turns between two roads that ``before`` had and that nobody forbids, paths
    over several roads that no lane carries through (``undrivable_paths``), turns that only a lane closed to cars leads
    into (``held_turns``, those in ``kept_shut`` left out) and main roads without a way through (``roads_without_a_way_through``)."""
    def turns(net: LaneNet) -> set[tuple[str, str]]:
        return {(edge_id, to_edge) for edge_id in net.edges for targets in net.car_links(edge_id).values() for to_edge, _ in targets}

    lost = sorted(turns(before) - turns(after) - set(banned_turns))
    paths = undrivable_paths(after)
    held = held_turns(after, {*banned_turns, *kept_shut})
    roads = roads_without_a_way_through(after)
    return {"status": "measured" if lost or paths or held or roads else "no_effect",
            "turns_held_by_closed_lanes_count": len(held), "turns_held_by_closed_lanes": [list(turn) for turn in held[:REPORT_ROW_LIMIT]],
            "roads_without_a_way_through_count": len(roads), "roads_without_a_way_through": roads[:REPORT_ROW_LIMIT],
            "lost_turn_count": len(lost),
            "lost_turns": [list(turn) for turn in lost[:REPORT_ROW_LIMIT]], "undrivable_path_count": len(paths),
            "undrivable_paths": [list(path) for path in paths[:REPORT_ROW_LIMIT]]}


def turns_against_osm(net: LaneNet, osm_file: Path) -> set[tuple[str, str]]:
    """The turns between car roads of one node that an OSM turn restriction names, or that a mandatory one leaves out.

    Read by way, whatever node the restriction speaks of and whatever classes it excepts: a rule that gives a road a new
    turn stays away from all of them. netconvert marks such a turn on the connection only where the lane has cars."""
    from .split_junctions import osm_turn_restrictions

    def way(edge_id: str) -> str:
        return edge_id.lstrip("-").split("#")[0]

    by_way: dict[str, list[tuple[bool, str]]] = {}
    for row in osm_turn_restrictions(osm_file):
        by_way.setdefault(row["from"], []).append((row["restriction"].startswith("only_"), row["to"]))
    return {(edge_id, to_edge) for edge_id, (_, node_id) in net.edges.items() if way(edge_id) in by_way
            for to_edge in net.outgoing.get(node_id, ())
            if any((way(to_edge) == named) != mandatory for mandatory, named in by_way[way(edge_id)])}


def _needed(net: LaneNet, turns: Collection[tuple[str, str]]) -> set[tuple[str, str]]:
    """The turns without which cars could not leave the first road, or not enter the second. A turn back is no way."""
    ways = {(edge_id, to_edge) for edge_id in net.edges for targets in net.car_links(edge_id).values() for to_edge, _ in targets
            if (edge_id, to_edge) not in net.turnarounds and net.edges[to_edge][1] != net.edges[edge_id][0]}
    left, entered = {edge_id for edge_id, _ in ways}, {to_edge for _, to_edge in ways}
    return {turn for turn in turns if turn[0] not in left or turn[1] not in entered}


def turns_osm_names(net: LaneNet, turns: Collection[tuple[str, str]], osm_file: Path) -> set[tuple[str, str]]:
    """The turns that OSM shows to be for cars: a painted arrow of a car lane names the way, or, where the car lanes have
    no arrows, the way goes straight on along the same street (the same name or number)."""
    from .osm_lanes import STRAIGHT_ON_DEG as SAME_STREET_DEG, car_lane_arrows
    from .split_junctions import _elements

    def way(edge_id: str) -> str:
        return edge_id.lstrip("-").split("#")[0]

    wanted = {way(edge_id) for turn in turns for edge_id in turn}
    tags: dict[str, dict[str, str]] = {}
    with (gzip.open(osm_file) if Path(osm_file).suffix == ".gz" else Path(osm_file).open("rb")) as stream:
        for element in _elements(stream):
            if wanted and element.tag == "way" and element.get("id") in wanted:
                tags[element.get("id", "")] = {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag")}
    named = set()
    for edge_id, to_edge in turns:
        here, there = tags.get(way(edge_id), {}), tags.get(way(to_edge), {})
        lanes = car_lane_arrows(here, edge_id.startswith("-"), len(net.car_lanes(edge_id)), net.left_hand) or []
        sides = [{_ARROW_SIDES[arrow] for arrow in lane if arrow in _ARROW_SIDES} for lane in lanes]
        angle = _turn_deg(net, edge_id, to_edge)
        if any(sides):
            # A left or right arrow means a real turn here: a fork that bends a little is no proof.
            if any(_fits(arrow, angle, True) for lane in sides for arrow in lane):
                named.add((edge_id, to_edge))
        elif abs(angle) <= SAME_STREET_DEG and any(
                set(here.get(key, "").split(";")) & set(there.get(key, "").split(";")) - {""} for key in ("name", "ref")):
            named.add((edge_id, to_edge))
    return named


def held_turn_connections(net: LaneNet, banned_turns: Collection[tuple[str, str]] = (),
                          osm_file: Path | None = None) -> list[dict[str, Any]]:
    """Give the turns that only a lane closed to cars leads into (``held_turns``) to the car lane next to it.

    A turn of a bus lane may be for buses only although nobody drew a restriction. So it is opened only where cars could
    else not leave the road or not enter the next one, or where OSM shows that it is for cars (``turns_osm_names``). The
    others stay shut and are named in the review.

    netconvert deals out the ways on before anybody asks who may use a lane: where the left lane of a street is for
    buses and trams it can get all of them, and the car lane beside it none. The turn leads from the car lane nearest to
    the closed one into the car lane nearest to the one it led into. The connections are entered in ``net.links``.
    """
    rows: list[dict[str, Any]] = []
    held = held_turns(net, banned_turns)
    opened = _needed(net, held)
    if osm_file is not None and set(held) - opened:
        opened |= turns_osm_names(net, set(held) - opened, osm_file)
    for edge_id, to_edge in sorted(opened):
        _, _, from_lane, to_lane = min((abs(lane - closed), abs(target - led), lane, target)
                                       for closed, led, _ in net.closed_links[edge_id, to_edge]
                                       for lane in net.car_lanes(edge_id) for target in net.car_lanes(to_edge))
        rows.append(_replace(net, edge_id, to_edge, set(), {(from_lane, to_lane)}))
    return rows


def reference_connections_for(net: LaneNet, connection_file: Path, banned_turns: Collection[tuple[str, str]] = ()) -> list[dict[str, Any]]:
    """The ways on of a road that cars can only turn back on, from the plain connections of the vehicle-road build.

    An OSM restriction with an exception (``no_left_turn`` into a service road, ``except=emergency``) makes netconvert
    drop the other ways on of the road as well. The build of the vehicle roads alone, without that service road, has them.
    Roads are matched by their OSM way and direction, lanes by their position among the car lanes. Only roads of which no
    car lane leads on although a car road does are changed, and no turn in ``banned_turns`` is opened."""
    def way(edge_id: str) -> str:
        return edge_id.split("#")[0]

    stuck: dict[str, list[str]] = {}
    for edge_id, (start, node_id) in net.edges.items():
        onward = [other for other in net.car_edges(net.outgoing.get(node_id, ())) if net.edges[other][1] != start]
        ways = {to_edge for targets in net.car_links(edge_id).values() for to_edge, _ in targets}
        if net.car_lanes(edge_id) and onward and not any(net.edges[other][1] != start and (edge_id, other) not in net.turnarounds for other in ways):
            stuck[edge_id] = onward
    if not stuck or not Path(connection_file).is_file():
        return []
    stated: dict[str, dict[str, set[tuple[int, int]]]] = {}
    ways = {way(edge_id) for edge_id in stuck}
    for row in ET.parse(connection_file).getroot().findall("connection"):
        if way(row.get("from", "")) in ways and row.get("to") and row.get("toLane") and "allow" not in row.attrib:
            stated.setdefault(way(row.get("from", "")), {}).setdefault(way(row.get("to", "")), set()).add(
                (int(row.get("fromLane", "0")), int(row.get("toLane", "0"))))
    rows: list[dict[str, Any]] = []
    for edge_id, onward in sorted(stuck.items()):
        lanes = net.car_lanes(edge_id)
        for to_edge in onward:
            pairs = stated.get(way(edge_id), {}).get(way(to_edge), set())
            if not pairs or (edge_id, to_edge) in set(banned_turns) or way(to_edge) == way(edge_id):
                continue
            road = net.car_lanes(to_edge)
            rows.append(_replace(net, edge_id, to_edge, set(), {
                (lanes[min(start, len(lanes) - 1)], road[min(end, len(road) - 1)]) for start, end in pairs}))
    return rows


def crossed_lane_connections(net: LaneNet, banned_turns: Collection[tuple[str, str]] = ()) -> list[dict[str, Any]]:
    """The car connections of an approach into one road, put in the order of the lanes, where two of them cross.

    Every lane keeps the number of connections it has and every lane of the road its number of feeders: only which
    leads into which changes, so that no lane leads further right than a lane on its right. A turn in
    ``banned_turns`` is left alone, and so are the turn back into the other direction of the same road and an
    approach where one order would give fewer connections (every lane leading into every lane of the road).
    The new connections replace the old ones in ``net.links``.
    """
    banned = set(banned_turns)
    rows: list[dict[str, Any]] = []
    for edge_id in sorted(net.edges):
        stated: dict[str, list[tuple[int, int]]] = {}
        for from_lane, targets in net.car_links(edge_id).items():
            for to_edge, to_lane in targets:
                stated.setdefault(to_edge, []).append((from_lane, to_lane))
        for to_edge, pairs in sorted(stated.items()):
            if (edge_id, to_edge) in banned or not any(a[0] < b[0] and a[1] > b[1] for a in pairs for b in pairs):
                continue
            ordered = set(zip(sorted(from_lane for from_lane, _ in pairs), sorted(to_lane for _, to_lane in pairs)))
            if len(ordered) < len(pairs) or net.edges[to_edge][1] == net.edges[edge_id][0]:
                continue
            rows += _replace_all(net, edge_id, {to_edge: ordered})
    return rows


def _replace_all(net: LaneNet, edge_id: str, new: Mapping[str, set[tuple[int, int]]]) -> list[dict[str, Any]]:
    """Put new connections (from lane, to lane) of an approach in place of the old ones, per road on, and say what
    changed. Nothing changes when a path that a car could drive before would be out of reach (``undrivable_paths``), or
    a car lane of a road on that a car could get into before (``_lanes_out_of_reach``)."""
    old: dict[str, set[tuple[int, int]]] = {to_edge: set() for to_edge in new}
    for index, targets in net.car_links(edge_id).items():
        for to_edge, to_lane in targets:
            if to_edge in old:
                old[to_edge].add((index, to_lane))
    changed = [to_edge for to_edge in sorted(new) if old[to_edge] != new[to_edge]]
    # Only a bus lane between car lanes can put a turn out of reach: without one there is nothing to compare.
    parted = any(len(set(_car_lane_groups(net, name).values())) > 1 for name in (edge_id, *changed))
    before = set(undrivable_paths(net)) if parted and changed else set()
    out_of_reach = {to_edge: _lanes_out_of_reach(net, to_edge) for to_edge in changed}
    rows = [_replace(net, edge_id, to_edge, old[to_edge], new[to_edge]) for to_edge in changed]
    if (any(not _lanes_out_of_reach(net, to_edge) <= lanes for to_edge, lanes in out_of_reach.items())
            or parted and changed and not set(undrivable_paths(net)) <= before):
        for to_edge in changed:
            _replace(net, edge_id, to_edge, new[to_edge], old[to_edge])
        net.undone.append(edge_id)
        return []
    return rows


def _lanes_out_of_reach(net: LaneNet, edge_id: str) -> set[int]:
    """The car lanes of a road that no connection leads into and that no car may change into from a lane beside them."""
    lanes = {lane.index: lane for lane in net.lanes[edge_id] if lane.car}
    reached: set[int] = set()
    todo = [to_lane for other in net.incoming.get(net.edges[edge_id][0], ()) for targets in net.car_links(other).values()
            for to_edge, to_lane in targets if to_edge == edge_id]
    while todo:
        index = todo.pop()
        if index in lanes and index not in reached:
            reached.add(index)
            todo += [index + 1] * lanes[index].to_left + [index - 1] * lanes[index].to_right
    return set(lanes) - reached


def _replace(net: LaneNet, edge_id: str, to_edge: str, old: set[tuple[int, int]], new: set[tuple[int, int]]) -> dict[str, Any]:
    """Put the connections ``new`` between two edges in place of ``old`` and say what changed."""
    removed, added = sorted(old - new), sorted(new - old)
    for from_lane, to_lane in removed:
        net.links[edge_id][from_lane].discard((to_edge, to_lane))
    for from_lane, to_lane in added:
        net.links.setdefault(edge_id, {}).setdefault(from_lane, set()).add((to_edge, to_lane))
    node_id = net.edges[edge_id][1]
    return {"node": node_id, "node_type": net.node_types.get(node_id, ""), "from": edge_id, "to": to_edge,
            "removed": [list(pair) for pair in removed], "added": [list(pair) for pair in added]}


_WAY_OF_EDGE = re.compile(r"(-?)(\d+)(?:#\d+)?$")
_ARROW_SIDES = {"left": "L", "slight_left": "L", "sharp_left": "L", "through": "T", "right": "R", "slight_right": "R",
                "sharp_right": "R"}


def painted_arrows(osm_file: Path, net: LaneNet, unread: list[dict[str, Any]] | None = None) -> dict[str, list[frozenset[str]]]:
    """The painted arrows of each edge (``turn:lanes``), one set of ``L``, ``T`` and ``R`` per car lane from lane 0.

    A lane without an arrow, or with one that names no way across a junction (a merge arrow, a turn back), has an empty
    set. An edge whose tag lists another number of lanes than it has for cars is left out and, where cars have a choice
    of way at its end, goes into ``unread``."""
    from .osm_lanes import lane_arrows
    from .split_junctions import _elements

    edges: dict[str, list[tuple[str, bool]]] = {}
    for edge_id in net.edges:
        match = _WAY_OF_EDGE.match(edge_id)
        if match and net.car_lanes(edge_id):
            edges.setdefault(match[2], []).append((edge_id, bool(match[1])))
    arrows: dict[str, list[frozenset[str]]] = {}
    with (gzip.open(osm_file) if Path(osm_file).suffix == ".gz" else Path(osm_file).open("rb")) as stream:
        for element in _elements(stream):
            if element.tag != "way" or element.get("id") not in edges:
                continue
            tags = {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag")}
            for edge_id, backward in edges[element.get("id", "")]:
                lanes = lane_arrows(tags, backward)
                count = len(net.car_lanes(edge_id))
                if lanes is not None and len(lanes) != count and unread is not None and len(_ways_on(net, edge_id)) > 1:
                    unread.append({"edge": edge_id, "painted_lanes": len(lanes), "car_lanes": count})
                if lanes is not None and count > 1 and len(lanes) == count:
                    sides = [frozenset(_ARROW_SIDES[arrow] for arrow in lane if arrow in _ARROW_SIDES) for lane in lanes]
                    arrows[edge_id] = sides if net.left_hand else sides[::-1]
    return arrows


def _turn_deg(net: LaneNet, from_edge: str, to_edge: str) -> float:
    """The change of direction from one edge into another, in degrees: positive to the left."""
    arriving = _points(net.lanes[from_edge][0].shape)
    leaving = _points(net.lanes[to_edge][0].shape)
    if len(arriving) < 2 or len(leaving) < 2:
        return 0.0
    (x0, y0), (x1, y1) = arriving[-2:]
    (x2, y2), (x3, y3) = leaving[:2]
    a, b, c, d = x1 - x0, y1 - y0, x3 - x2, y3 - y2
    return math.degrees(math.atan2(a * d - b * c, a * c + b * d))


def _ways_on(net: LaneNet, edge_id: str) -> dict[str, float]:
    """The roads a car may take from an approach and their direction; the turn back is none."""
    turn = {to_edge: _turn_deg(net, edge_id, to_edge) for targets in net.car_links(edge_id).values() for to_edge, _ in targets}
    return {to_edge: angle for to_edge, angle in turn.items()
            if net.edges[to_edge][1] != net.edges[edge_id][0] and abs(angle) <= TURN_BACK_DEG}


def lost_painted_turns(net: LaneNet, arrows: Mapping[str, Sequence[Collection[str]]]) -> dict[str, Any]:
    """The lanes painted for two turns or more whose roads are both there, and those of them that lead into fewer.

    Such a lane carries less than on the road, and a street behind it can lose its only lane. The roads are matched with
    the painted sides as the rule for painted lanes does it; approaches without a clear match are counted apart. The count
    does not ask whether the rules could mend the approach: it is the check after them."""
    looked_at, unclear, rows = 0, 0, []
    side, kerb_to_middle = (-1.0, "LTR") if net.left_hand else (1.0, "RTL")
    for edge_id, painted in sorted(arrows.items()):
        links, turn = net.car_links(edge_id), _ways_on(net, edge_id)
        if len(turn) < 2 or len(painted) != len(links) or not any(len(lane) > 1 for lane in painted):
            continue
        ways = sorted(turn, key=lambda to_edge: (side * turn[to_edge], to_edge))
        sides = _match_sides(painted, ways, turn, kerb_to_middle) or _sides_by_direction(painted, ways, turn, kerb_to_middle)
        if sides is None:
            unclear += 1
            continue
        for index, lane in zip(sorted(links), painted):
            there = {name for name in lane if name in sides}
            if len(there) < 2:
                continue
            looked_at += 1
            leads = {name for name, way in zip(sides, ways) if any(to_edge == way for to_edge, _ in links[index])}
            if there - leads:
                rows.append({"edge": edge_id, "lane": index, "painted": "".join(sorted(lane)), "lost": "".join(sorted(there - leads))})
    return {"lane_count": looked_at, "lost_count": len(rows), "rows": rows[:REPORT_ROW_LIMIT], "approaches_without_a_clear_match": unclear}


def _painted_here(net: LaneNet, edge_id: str, arrows: Mapping[str, Sequence[Collection[str]]] | None) -> Sequence[Collection[str]]:
    """The arrows of the car lanes of an approach, empty where only one road goes on at a node without a signal: they
    then speak of a later junction of the same road."""
    ways = {to_edge for targets in net.car_links(edge_id).values() for to_edge, _ in targets
            if net.edges[to_edge][1] != net.edges[edge_id][0]}
    painted = (arrows or {}).get(edge_id)
    signal = net.node_types.get(net.edges[edge_id][1], "").startswith("traffic_light")
    return painted if painted and (signal or len(ways) > 1) else [()] * len(net.car_lanes(edge_id))


def _against_arrows(painted: Sequence[Collection[str]], position: int, turn_deg: float) -> bool:
    """Whether the painted arrows of a lane plainly name other ways than this one. Beside a lane painted straight on, or
    not painted, a left or right arrow means a real turn; without one it may be a fork where both roads bend a little."""
    beside_straight = any("T" in lane or not lane for lane in painted)
    return bool(painted[position]) and not any(_fits(arrow, turn_deg, beside_straight) for arrow in painted[position])


def _fits(arrow: str, turn_deg: float, beside_straight: bool) -> bool:
    if arrow == "T":
        return abs(turn_deg) < STRAIGHT_ON_DEG
    return (turn_deg if arrow == "L" else -turn_deg) > (TURN_BESIDE_STRAIGHT_DEG if beside_straight else -ARROW_TOLERANCE_DEG)


def _match_sides(painted: Sequence[Collection[str]], ways: Sequence[str], turn: Mapping[str, float],
                 kerb_to_middle: str) -> list[str] | None:
    """Match ``ways`` (kerb to middle) uniquely to sides in ``kerb_to_middle``, or None when ambiguous."""
    if not 2 <= len(ways) <= 3:
        return None
    painted_sides = [name for name in kerb_to_middle if any(name in lane for lane in painted)]
    if len(ways) == len(painted_sides):
        candidates = [painted_sides]
    elif all(painted):
        return None
    elif len(ways) == 3:
        candidates = [list(kerb_to_middle)]
    else:
        candidates = [[a, b] for at, a in enumerate(kerb_to_middle) for b in kerb_to_middle[at + 1:]
                      if set(painted_sides) <= {a, b}]
    has_gap = not all(painted)
    matched = [sides for sides in candidates
               if all(_fits(name, turn[to_edge], has_gap or "T" in sides) for name, to_edge in zip(sides, ways))]
    return matched[0] if len(matched) == 1 else None


def _wanted_lanes(net: LaneNet, lanes: Sequence[int], painted: Sequence[Collection[str]],
                  links: Mapping[int, set[tuple[str, int]]], sides: Sequence[str],
                  ways: Sequence[str]) -> dict[str, list[int]] | None:
    """The car lanes wanted for each way on, from kerb to middle, or None when an unpainted lane cannot be fitted."""
    way_of = dict(zip(sides, ways))
    order = {to_edge: at for at, to_edge in enumerate(ways)}
    painted_sides = {name for lane in painted for name in lane}
    painted_count = {to_edge: sum(name in lane for lane in painted) for name, to_edge in zip(sides, ways)}
    wanted: dict[str, list[int]] = {to_edge: [] for to_edge in ways}
    for pos, (index, lane) in enumerate(zip(lanes, painted)):
        if lane:
            chosen = {way_of[name] for name in lane}
        else:
            lo = max((order[way_of[name]] for p in range(pos) for name in painted[p]), default=0)
            hi = min((order[way_of[name]] for p in range(pos + 1, len(lanes)) for name in painted[p]), default=len(ways) - 1)
            had_way = any(to_edge in order for to_edge, _ in links[index])
            kept = {to_edge for to_edge, _ in links[index]
                    if to_edge in order and lo <= order[to_edge] <= hi
                    and painted_count[to_edge] < len(net.car_lanes(to_edge))}
            if kept:
                chosen = kept
            elif not had_way and links[index]:
                chosen = set()
            elif "T" in way_of and "T" not in painted_sides and lo <= order[way_of["T"]] <= hi:
                chosen = {way_of["T"]}
            else:
                return None
        for to_edge in chosen:
            wanted[to_edge].append(index)
    return wanted


def painted_lane_connections(net: LaneNet, arrows: Mapping[str, Sequence[Collection[str]]],
                             banned_turns: Collection[tuple[str, str]] = ()) -> list[dict[str, Any]]:
    """Connect the lanes of an approach as they are painted, taking connections away as well as adding them.

    Only where the paint is plain: at least one car lane has an arrow, and the ways on (a turn back left out) match
    sides across the node uniquely without a way bending another way than its side. Lanes with an arrow are connected as
    painted. A lane without an arrow keeps the ways it has if they fit without crossing or overflowing a painted road;
    otherwise it takes the straight-on way when the approach has one and no painted lane claims it alone. Every way on
    keeps at least one lane: no turn between two edges is opened or lost, and no lane that had a way ends with none. An
    approach is left alone when a road on has fewer lanes than are wanted for it, when a new connection would lead into
    a lane that another road feeds at a node without a signal, when an unpainted lane cannot be fitted without a guess,
    when its connections would cross, and when a lane ahead that no car may change into would lose its last way in. Where the sides do not match one to one, ``_dealt_by_direction`` tries again. The
    new connections replace the old ones in ``net.links``.

    Every approach is judged, not only one with a lane that leads nowhere. On a Hamburg network of December 2026 that changes 27
    approaches. The city states the movements of each lane for 12 of them: none agreed before, 8 agree after.
    """
    banned = set(banned_turns)
    side = -1.0 if net.left_hand else 1.0
    rows: list[dict[str, Any]] = []
    for edge_id, painted in sorted(arrows.items()):
        links = net.car_links(edge_id)
        lanes = sorted(links)
        if len(lanes) < 2 or len(painted) != len(lanes) or not any(painted) or not any(links.values()):
            continue
        turn = {to_edge: _turn_deg(net, edge_id, to_edge) for targets in links.values() for to_edge, _ in targets}
        ways = sorted((to_edge for to_edge, angle in turn.items() if net.edges[to_edge][1] != net.edges[edge_id][0]
                       and abs(angle) <= TURN_BACK_DEG), key=lambda to_edge: (side * turn[to_edge], to_edge))
        kerb_to_middle = "LTR" if net.left_hand else "RTL"
        if any((edge_id, to_edge) in banned for to_edge in ways):
            continue
        sides = _match_sides(painted, ways, turn, kerb_to_middle)
        if sides is None:
            dealt_out = _dealt_by_direction(lanes, painted, links, ways, turn, kerb_to_middle)
            if dealt_out is None:
                continue
            sides, wanted_by_way = dealt_out
        else:
            wanted_by_way = _wanted_lanes(net, lanes, painted, links, sides, ways)
            if wanted_by_way is None:
                continue
        node_id = net.edges[edge_id][1]
        others = set() if net.node_types.get(node_id, "").startswith("traffic_light") else {
            target for other in net.car_edges(net.incoming.get(node_id, ())) if other != edge_id
            for targets in net.car_links(other).values() for target in targets}
        new: dict[str, set[tuple[int, int]]] = {}
        for name, to_edge in zip(sides, ways):
            now = {(index, to_lane) for index, targets in links.items() for target, to_lane in targets if target == to_edge}
            new[to_edge] = _lanes_into(wanted_by_way[to_edge], now, net.car_lanes(to_edge), name == sides[-1] and name != "T")
        old = {to_edge: {(index, to_lane) for index, targets in links.items() for target, to_lane in targets if target == to_edge}
               for to_edge in ways}
        order = {to_edge: at for at, to_edge in enumerate(ways)}
        dealt = [(index, order[to_edge], to_lane) for to_edge, pairs in new.items() for index, to_lane in pairs]
        if (old == new or not all(new.values())
                or any((to_edge, to_lane) in others for to_edge in ways for _, to_lane in new[to_edge] - old[to_edge])
                or any(a[0] < b[0] and a[1:] > b[1:] for a in dealt for b in dealt)):
            continue
        rows += _replace_all(net, edge_id, new)
    return rows


def _sides_by_direction(painted: Sequence[Collection[str]], ways: Sequence[str], turn: Mapping[str, float],
                        kerb_to_middle: str) -> list[str] | None:
    """The painted side nearest to the direction of each way (kerb to middle), the sides in their order across the road; ""
    for a way nobody painted. None when two ways to deal them out are about equally near."""
    present = [name for name in kerb_to_middle if any(name in lane for lane in painted)]
    ideal = {"T": 0.0, "L": 90.0, "R": -90.0}
    found: list[tuple[tuple[int, int, float], tuple[str, ...]]] = []
    for sides in itertools.product([*present, ""], repeat=len(ways)):
        at = [kerb_to_middle.index(name) for name in sides if name]
        if at == sorted(at) and all(not name or (abs(turn[way]) < STRAIGHT_ON_DEG if name == "T" else turn[way] * ideal[name] > 90.0 * ARROW_TOLERANCE_DEG)
                                    for name, way in zip(sides, ways)):
            found.append(((-len(set(sides) - {""}), sides.count(""), sum(abs(turn[way] - ideal[name]) for name, way in zip(sides, ways) if name)), sides))
    found.sort()
    if not found or (len(found) > 1 and found[0][0][:2] == found[1][0][:2] and found[1][0][2] - found[0][0][2] < CLEAR_MATCH_DEG):
        return None
    return list(found[0][1])


def _dealt_by_direction(lanes: Sequence[int], painted: Sequence[Collection[str]], links: Mapping[int, set[tuple[str, int]]],
                        ways: Sequence[str], turn: Mapping[str, float], kerb_to_middle: str) -> tuple[list[str], dict[str, list[int]]] | None:
    """Painted sides and wanted lanes of ``ways`` (kerb to middle) where some painted side has no way on in the network, some
    way no arrow, or two ways one side. Only for an approach whose links contradict its paint; None when it is not clear.

    Each way gets the painted side nearest to its direction (``_sides_by_direction``). A way nobody painted stays with the
    outermost lane that has it ("" is its side). A lane whose painted turn is not in the network keeps the ways
    it has, if any.
    """
    sides = _sides_by_direction(painted, ways, turn, kerb_to_middle) if len(ways) > 1 else None
    if sides is None:
        return None
    now = {index: {to_edge for to_edge, _ in links[index]} for index in lanes}
    if not any(lane and any((name in lane) != (way in now[index]) for name, way in zip(sides, ways) if name)
               for index, lane in zip(lanes, painted)):
        return None
    wanted: dict[str, set[int]] = {way: set() for way in ways}
    middle = len(ways) / 2
    for position, (name, way) in enumerate(zip(sides, ways)):
        holders = [index for index in lanes if way in now[index]]
        if not name:
            wanted[way].add(holders[0] if position < middle else holders[-1])
        elif sides.count(name) > 1 and sum(name in lane for lane in painted) > 1:
            wanted[way].update(index for index, lane in zip(lanes, painted) if name in lane and way in now[index])
        else:
            wanted[way].update(index for index, lane in zip(lanes, painted) if name in lane)
    for index, lane in zip(lanes, painted):
        if not set(lane) & set(sides):
            for way in now[index] & set(ways):
                wanted[way].add(index)
    used = set().union(*wanted.values())
    if not all(wanted.values()) or any(now[index] & set(ways) and index not in used for index in lanes):
        return None
    return sides, {way: sorted(indices) for way, indices in wanted.items()}


def _lanes_into(wanted: Sequence[int], now: Collection[tuple[int, int]], road: Sequence[int], from_the_middle: bool) -> set[tuple[int, int]]:
    """Connections of the ``wanted`` lanes into the car lanes ``road``, or none when it has too few.

    When exactly these lanes lead there already nothing changes. Otherwise the lanes go one to one into neighbouring
    lanes of the road: those they lead into now as far as possible, else from the kerb or ``from_the_middle``."""
    if {index for index, _ in now} == set(wanted):
        return set(now)
    if len(wanted) > len(road):
        return set()
    held = {index: min(to_lane for lane, to_lane in now if lane == index) for index, _ in now}
    starts = range(len(road) - len(wanted) + 1)
    outer = (lambda start: -start) if from_the_middle else (lambda start: start)
    start = min(starts, key=lambda first: (-sum(held.get(index) == road[first + at] for at, index in enumerate(wanted)), outer(first)))
    return {(index, road[start + at]) for at, index in enumerate(wanted)}


def _fed_lanes(net: LaneNet, edge_id: str) -> set[tuple[str, int]]:
    """The lanes a dead lane of an approach may not take: those this approach leads into, and at a node without a
    signal those any road does. At a signal another road has its green at another time."""
    node_id = net.edges[edge_id][1]
    alone = net.node_types.get(node_id, "").startswith("traffic_light")
    return {target for other in ([edge_id] if alone else net.car_edges(net.incoming.get(node_id, ())))
            for targets in net.car_links(other).values() for target in targets}


def _next_lane(net: LaneNet, beside: tuple[str, int], step: int) -> tuple[str, int] | None:
    """The next car lane of a road on one side (``step`` 1 or -1) of a lane, over a lane closed to cars."""
    to_edge, to_lane = beside
    lane = next((lane for lane in net.car_lanes(to_edge)[::step] if (lane - to_lane) * step > 0), None)
    return None if lane is None else (to_edge, lane)


def shared_exit_connections(net: LaneNet, banned_turns: Collection[tuple[str, str]] = (),
                            arrows: Mapping[str, Sequence[Collection[str]]] | None = None) -> list[dict[str, Any]]:
    """Give a car lane that leads nowhere its share where a lane near it has more than one way on.

    netconvert puts one lane into three lanes of a road, or into two roads, beside a lane that leads nowhere. The
    connections of the lanes from that lane to the dead one, in their order across the node, are dealt out again:
    every lane keeps its number, the lane with several gives one away and the dead lane has one. The nearest such lane
    gives, and of two equally near the one that still leads into the road it gives away. So no turn between two edges
    is opened or lost and nothing crosses. netconvert makes the same repair itself, but not on every edge. When the road
    has a free lane beside the way that would be given away, and the giver's paint does not speak against that way, both
    lanes may lead there: ``dead_lane_connections``, which runs next, sees to it.

    An approach whose connections cross already, a turn in ``banned_turns`` and a lane whose painted arrows
    (``arrows``, per edge and car lane from lane 0) name another way are left alone. A turn back stays with the lane next
    to the middle of the road. The new connections replace the old ones in ``net.links``.
    """
    banned = set(banned_turns)
    side = -1.0 if net.left_hand else 1.0
    rows: list[dict[str, Any]] = []
    for edge_id in sorted(net.edges):
        lanes = net.car_lanes(edge_id)
        if len(lanes) < 2:
            continue
        links = net.car_links(edge_id)
        turn = {to_edge: side * _turn_deg(net, edge_id, to_edge) for targets in links.values() for to_edge, _ in targets}
        back = {to_edge for to_edge, angle in turn.items()
                if net.edges[to_edge][1] == net.edges[edge_id][0] or abs(angle) > TURN_BACK_DEG}
        painted = _painted_here(net, edge_id, arrows)
        fed = _fed_lanes(net, edge_id)

        def ways(position: int) -> list[tuple[str, int]]:
            """The connections of a lane from lane 0's side to the middle of the road."""
            return sorted((target for target in links[lanes[position]] if target[0] not in back
                           and (edge_id, target[0]) not in banned), key=lambda target: (turn[target[0]], target[0], target[1]))

        def may_keep(giver: int, given: tuple[str, int], step: int) -> bool:
            """Whether the road has a free lane beside ``given`` for the dead lane and the giver is painted for it, or not
            painted: then both lead there, and ``dead_lane_connections`` makes the connection."""
            free = _next_lane(net, given, step)
            return free is not None and free not in fed and not _against_arrows(painted, giver, side * turn[given[0]])

        def deal(dead: int) -> bool:
            def cost(giver: int) -> tuple[int, bool, int]:
                given, *kept = ways(giver) if giver > dead else ways(giver)[::-1]
                return abs(giver - dead), given[0] not in {to_edge for to_edge, _ in kept}, giver

            for giver in sorted((position for position in range(len(lanes)) if len(ways(position)) > 1), key=cost):
                if abs(giver - dead) == 1 and may_keep(giver, ways(giver)[0 if giver > dead else -1], 1 if dead > giver else -1):
                    return False
                span = range(min(giver, dead), max(giver, dead) + 1)
                dealt = [target for position in span for target in ways(position)]
                if (any(not ways(position) for position in span if position != dead) or len(set(dealt)) < len(dealt)
                        or dealt != sorted(dealt, key=lambda target: (turn[target[0]], target[0], target[1]))):
                    continue
                share = {position: len(ways(position)) for position in span}
                share[giver] -= 1
                share[dead] = 1
                new: dict[int, set[tuple[str, int]]] = {}
                for position in span:
                    new[position], dealt = set(dealt[:share[position]]), dealt[share[position]:]
                if any(_against_arrows(painted, position, side * turn[to_edge]) for position in span
                       for to_edge, _ in new[position] - set(ways(position))):
                    continue
                turning_back = {target for position in span for target in links[lanes[position]]
                                if target[0] in back and (edge_id, target[0]) not in banned}
                for position in span:
                    # The build takes a forbidden turn out where it is: it must not come up at another lane.
                    forbidden = {target for target in links[lanes[position]] if (edge_id, target[0]) in banned}
                    links[lanes[position]] = new[position] | forbidden | (turning_back if position == span[-1] else set())
                return True
            return False

        while any(not links[lanes[position]] and deal(position) for position in range(len(lanes))):
            pass
        rows += _replace_all(net, edge_id, {to_edge: {(index, to_lane) for index, targets in links.items()
                                                      for name, to_lane in targets if name == to_edge} for to_edge in turn})
    return rows


def dead_lane_connections(net: LaneNet, banned_turns: Collection[tuple[str, str]] = (),
                          arrows: Mapping[str, Sequence[Collection[str]]] | None = None) -> list[dict[str, Any]]:
    """Connections for car lanes that lead nowhere beside a lane that goes on.

    The car lane left of a dead lane leads into lane ``t`` of a road: the dead lane gets the next car lane right of ``t``
    when it is free, and with the lane on the right the next one left of ``t``. A lane closed to cars in between is
    passed over: where a bus lane begins between the car lanes, the lane right of it would else be fed by nobody and the
    turn it leads to be out of reach. Free means that no car lane leads into it: none of this approach at a signal, where
    another road has its green at another time, and none at all at a node without one.
    So the order of the lanes across the road stays, no turn between two edges is opened that was not there, and the
    new connection crosses no other of its approach. A turn in ``banned_turns`` (from edge, to edge) is left alone, and
    so are a way the painted ``arrows`` of the lane (per edge and car lane from lane 0) do not name and the turn back
    into the other direction of the same road: a lane beside the one that turns around does not go on.
    The connections are entered in ``net.links``, so a rule that runs afterwards sees them.
    """
    banned = set(banned_turns)
    side = -1.0 if net.left_hand else 1.0
    rows: list[dict[str, Any]] = []
    for node_id in sorted(net.node_types):
        approaches = net.car_edges(net.incoming.get(node_id, ()))
        for edge_id in approaches:
            links = net.car_links(edge_id)
            lanes = sorted(links)
            painted = _painted_here(net, edge_id, arrows)
            fed = _fed_lanes(net, edge_id)

            def place(target: tuple[str, int]) -> tuple[float, str, int]:
                return side * _turn_deg(net, edge_id, target[0]), target[0], target[1]

            for position, dead in enumerate(lanes):
                if links[dead]:
                    continue
                found = None
                for beside, step in ((position + 1, -1), (position - 1, 1)):
                    if not 0 <= beside < len(lanes):
                        continue
                    for to_edge, to_lane in sorted(links[lanes[beside]]):
                        free = _next_lane(net, (to_edge, to_lane), step)
                        if (free is None or free in fed or (edge_id, to_edge) in banned
                                or net.edges[to_edge][1] == net.edges[edge_id][0]
                                or _against_arrows(painted, position, _turn_deg(net, edge_id, to_edge))
                                or _crosses(position, place(free),
                                            {at: [place(target) for target in links[lane] if net.edges[target[0]][1] != net.edges[edge_id][0]]
                                             for at, lane in enumerate(lanes)})):
                            continue
                        found = free
                        break
                    if found:
                        break
                if found is None:
                    continue
                fed.add(found)
                links[dead].add(found)
                net.links.setdefault(edge_id, {}).setdefault(dead, set()).add(found)
                rows.append({"node": node_id, "node_type": net.node_types[node_id], "from": edge_id, "from_lane": dead,
                             "to": found[0], "to_lane": found[1]})
    return rows


def _crosses(position: int, place: tuple[float, str, int], places: Mapping[int, Iterable[tuple[float, str, int]]]) -> bool:
    """Whether a connection from a lane to a place across the node crosses one of another lane of the approach."""
    return any(other > place if at < position else other < place for at, others in places.items() if at != position
               for other in others)


def _carriageway_pairs(net: LaneNet, node_id: str) -> tuple[list[tuple[str, str]], bool]:
    """The (arriving, leaving) car edges of the carriageways that only pass a node, and whether no other edge
    meets them there: one road in one direction, or one road in both directions."""
    arriving = net.car_edges(net.incoming.get(node_id, ()))
    leaving = net.car_edges(net.outgoing.get(node_id, ()))
    alone = (len(net.incoming.get(node_id, ())), len(net.outgoing.get(node_id, ()))) == (len(arriving), len(leaving))
    if len(arriving) == 1 and len(leaving) == 1:
        return [(arriving[0], leaving[0])], alone
    if len(arriving) == 2 and len(leaving) == 2:
        pairs = []
        for edge_id in arriving:
            # The edge back to where this one came from is the other direction of the same road.
            onward = [other for other in leaving if net.edges[other][1] != net.edges[edge_id][0]]
            if len(onward) == 1 and any(to_edge == onward[0] for targets in net.car_links(edge_id).values()
                                        for to_edge, _ in targets):
                pairs.append((edge_id, onward[0]))
        if len(pairs) == 2:
            return pairs, alone
    return [], alone


def lane_count_connections(net: LaneNet, banned_turns: Collection[tuple[str, str]] = ()) -> list[dict[str, Any]]:
    """Connections where one carriageway goes on with another number of car lanes and no other car road joins.

    A lane that ends gets a connection into the lane its neighbour leads into; a lane that begins is fed by the
    lane that feeds the one beside it. ``zipper`` is set on a row when a lane ends at a priority node that no other
    edge (a path, a track) meets: netconvert then lets the two lanes merge by turns, as drivers do at a lane drop,
    in place of one lane that waits for a gap. The lane beside is the next car lane, over a bus lane in between: a turn
    lane that begins on the far side of a bus lane is fed by the cars that cross it there.
    """
    banned = set(banned_turns)
    rows: list[dict[str, Any]] = []
    for node_id in sorted(net.node_types):
        pairs, alone = _carriageway_pairs(net, node_id)
        for arriving, leaving in pairs:
            if len(net.car_lanes(arriving)) == len(net.car_lanes(leaving)) or (arriving, leaving) in banned:
                continue
            links = {index: {to_lane for to_edge, to_lane in targets if to_edge == leaving}
                     for index, targets in net.car_links(arriving).items()}
            ending = sorted(index for index, targets in links.items() if not targets)
            fed = set().union(*links.values()) if links else set()
            beginning = [index for index in net.car_lanes(leaving) if index not in fed]
            merges, feeders = [], []
            # Where two lanes end side by side the outer one has no neighbour that goes on until the inner one has
            # its connection, and likewise for two new lanes: go round until nothing more is found.
            waiting, found = list(ending), True
            while waiting and found:
                found = False
                for index in list(waiting):
                    for beside in _next_car_lanes(net, arriving, index):
                        if links.get(beside):
                            target = max(links[beside]) if beside < index else min(links[beside])
                            merges.append((index, target))
                            links[index] = {target}
                            waiting.remove(index)
                            found = True
                            break
            waiting, found = list(beginning), True
            while waiting and found:
                found = False
                for index in list(waiting):
                    for beside in _next_car_lanes(net, leaving, index):
                        sources = [lane for lane, targets in links.items() if beside in targets]
                        if sources:
                            source = max(sources) if beside < index else min(sources)
                            feeders.append((source, index))
                            links[source] = links[source] | {index}
                            waiting.remove(index)
                            found = True
                            break
            if not (merges or feeders):
                continue
            for from_lane, to_lane in (*merges, *feeders):
                net.links.setdefault(arriving, {}).setdefault(from_lane, set()).add((leaving, to_lane))
            rows.append({"node": node_id, "node_type": net.node_types[node_id], "from": arriving, "to": leaving,
                         "lanes_in": len(net.car_lanes(arriving)), "lanes_out": len(net.car_lanes(leaving)),
                         "merges": [list(pair) for pair in merges], "feeders": [list(pair) for pair in feeders],
                         "zipper": bool(merges) and alone and net.node_types[node_id] == "priority"})
    return rows


def parted_road_connections(net: LaneNet, banned_turns: Collection[tuple[str, str]] = ()) -> list[dict[str, Any]]:
    """Connections across a lane closed to cars, where a turn behind it cannot be driven (``undrivable_paths``).

    A road that is fed on one side of a bus lane only has turns on the other side that no car reaches; drivers cross the
    bus lane there. For three roads in a row the lane of the first that leads nearest to a car lane from which the
    third is reached leads into that lane as well. Nothing is taken away, no turn between two edges is opened that was not
    there, and the order of the lanes across the road stays. A turn in ``banned_turns`` needs no way to it. Longer paths
    are left to the review. The connections are entered in ``net.links``.
    """
    banned = set(banned_turns)
    rows: list[dict[str, Any]] = []
    for path in undrivable_paths(net):
        if len(path) != 3 or banned & {path[:2], path[1:]}:
            continue
        first, road, onward = path
        groups = _car_lane_groups(net, road)
        leading = {groups[lane] for lane, targets in net.car_links(road).items() if any(to_edge == onward for to_edge, _ in targets)}
        fed = [(lane, to_lane) for lane, targets in net.car_links(first).items() for to_edge, to_lane in targets if to_edge == road]
        if leading & {groups[to_lane] for _, to_lane in fed}:
            continue  # An earlier row of the same road leads there.
        _, from_lane, to_lane = min((abs(target - to_lane), lane if target < to_lane else -lane, target)
                                    for lane, to_lane in fed for target in groups if groups[target] in leading)
        from_lane = abs(from_lane)
        net.links[first][from_lane].add((road, to_lane))
        node_id = net.edges[first][1]
        rows.append({"node": node_id, "node_type": net.node_types.get(node_id, ""), "from": first, "from_lane": from_lane,
                     "to": road, "to_lane": to_lane, "reaches": onward})
    return rows


def _points(shape: str) -> list[tuple[float, float]]:
    return [(float(x), float(y)) for x, y, *_ in (point.split(",") for point in shape.split())]


def thin_node_shapes(net: LaneNet, *, min_area_m: float = THIN_NODE_MIN_AREA_M,
                     depth_m: float = THIN_NODE_DEPTH_M) -> list[dict[str, Any]]:
    """Shapes for the nodes where one carriageway splits in two or two merge into one over a long junction area.

    The shape is a band ``depth_m`` deep across the end of the single edge, as wide as all its lanes. A node that
    any other edge meets (a path with its crossing, a track) keeps the shape netconvert gave it.
    """
    rows: list[dict[str, Any]] = []
    for node_id in sorted(net.node_types):
        arriving = net.car_edges(net.incoming.get(node_id, ()))
        leaving = net.car_edges(net.outgoing.get(node_id, ()))
        if (len(arriving), len(leaving)) not in {(1, 2), (2, 1)} or net.area_m.get(node_id, 0.0) < min_area_m:
            continue
        if (len(net.incoming.get(node_id, ())), len(net.outgoing.get(node_id, ()))) != (len(arriving), len(leaving)):
            continue
        split = len(leaving) == 2
        single = arriving[0] if split else leaving[0]
        lanes = net.lanes[single]
        ends = []
        for lane in (lanes[0], lanes[-1]):
            points = _points(lane.shape)
            if len(points) < 2:
                break
            ends.append((points[-1], points[-2]) if split else (points[0], points[1]))
        if len(ends) != 2:
            continue
        (first, before), (last, _) = ends
        towards = (first[0] - before[0], first[1] - before[1])  # along the single edge, towards the node
        length = math.hypot(*towards)
        if length == 0:
            continue
        towards = (towards[0] / length, towards[1] / length)
        across = (last[0] - first[0], last[1] - first[1])  # from the first lane to the last
        span = math.hypot(*across)
        across = (across[0] / span, across[1] / span) if span > 0.1 else (-towards[1], towards[0])
        outer_first = (first[0] - across[0] * lanes[0].width / 2, first[1] - across[1] * lanes[0].width / 2)
        outer_last = (last[0] + across[0] * lanes[-1].width / 2, last[1] + across[1] * lanes[-1].width / 2)
        corners = [outer_last, outer_first,
                   (outer_first[0] + depth_m * towards[0], outer_first[1] + depth_m * towards[1]),
                   (outer_last[0] + depth_m * towards[0], outer_last[1] + depth_m * towards[1])]
        rows.append({"node": node_id, "node_type": net.node_types[node_id], "kind": "split" if split else "merge",
                     "area_m": round(net.area_m[node_id], 1), "single_edge": single,
                     "shape": " ".join(f"{x:.2f},{y:.2f}" for x, y in corners)})
    return rows


def lanes_without_a_way(net: LaneNet, arrows: Mapping[str, Sequence[Collection[str]]]) -> list[dict[str, Any]]:
    """The car lanes that still lead nowhere beside lanes that go on, with their painted arrows. An arrow without a way
    often points at a road that the network lacks."""
    rows = []
    for edge_id in sorted(net.edges):
        links = net.car_links(edge_id)
        for position, index in enumerate(sorted(links)):
            if not links[index] and any(links.values()):
                painted = arrows.get(edge_id)
                rows.append({"edge": edge_id, "lane": index, "arrows": "".join(sorted(painted[position])) if painted else ""})
    return sorted(rows, key=lambda row: (not row["arrows"], row["edge"], row["lane"]))


def _car_connections(net: LaneNet) -> set[tuple[str, int, str, int]]:
    return {(edge_id, lane, *target) for edge_id, lanes in net.links.items() for lane, targets in lanes.items() for target in targets}


def lane_joins(net_file: Path, *, banned_turns: Collection[tuple[str, str]] = (),
               osm_file: Path | None = None, reference_connections: Path | None = None,
               ways_back: Collection[tuple[str, int, str, int]] = ()) -> dict[str, Any]:
    """Run the rules on a net, with the painted arrows of ``osm_file`` where it has them. ``connections`` and
    ``nodes`` are the rows for netconvert's plain files and ``removed_connections`` the rows of the plain connection
    file that they replace. The build takes the ``banned_turns`` out of that file: the rules see the net without them, or
    a lane that only a forbidden turn leaves would count as one that goes on.

    ``ways_back`` are the links (from edge, lane, to edge, lane) of ways that a join of junctions took from cars
    (split_junctions.lost_ways). A way that no car lane of the road has any more comes back after the two rules that give a road
    a way on at all, and before the others. One that the road still has on the other side of a bus or cycle lane is no loss where
    cars choose their side on a road before: a right-turn lane beyond a cycle lane leads to the right only. Where they cannot choose
    and no other rule helps, it comes back at the end."""
    net = read_lane_net(Path(net_file))
    banned = set(banned_turns)
    for edge_id, lanes in net.links.items():
        for targets in lanes.values():
            targets.difference_update([target for target in targets if (edge_id, target[0]) in banned])
    unread: list[dict[str, Any]] = []
    arrows = {} if osm_file is None else painted_arrows(osm_file, net, unread)
    before = _car_connections(net)

    def put_back(turns: Collection[tuple[str, str]]) -> list[tuple[str, int, str, int]]:
        links = [link for link in ways_back if (link[0], link[2]) in turns]
        for edge_id, lane, *target in links:
            net.links.setdefault(edge_id, {}).setdefault(lane, set()).add(tuple(target))
        return links

    kept_shut = set(banned_turns) | (set() if osm_file is None else turns_against_osm(net, osm_file))
    # These two act only where cars cannot leave a road or cannot enter the next one. One way put back before them would hide that.
    held = held_turn_connections(net, kept_shut, osm_file)
    given_back = [] if reference_connections is None else reference_connections_for(net, reference_connections, kept_shut)
    back = put_back({(link[0], link[2]) for link in ways_back} - {(link[0], link[2]) for link in _car_connections(net)})
    crossed = crossed_lane_connections(net, banned_turns)
    painted = painted_lane_connections(net, arrows, banned_turns)
    shared = shared_exit_connections(net, banned_turns, arrows)
    after = _car_connections(net)
    dead = dead_lane_connections(net, banned_turns, arrows)
    counts = lane_count_connections(net, banned_turns)
    reached = parted_road_connections(net, banned_turns)
    for_one_side = put_back({path[-2:] for path in undrivable_paths(net)}) if len(back) < len(ways_back) else []
    shapes = thin_node_shapes(net)
    left = lanes_without_a_way(net, arrows)
    lost = lost_painted_turns(net, arrows)

    def rows_of(links: Iterable[tuple[str, int, str, int]]) -> list[dict[str, str]]:
        return [{"from": from_edge, "to": to_edge, "fromLane": str(from_lane), "toLane": str(to_lane)}
                for from_edge, from_lane, to_edge, to_lane in sorted(links)]

    connections = rows_of(after - before) + rows_of(for_one_side)
    connections += [{"from": row["from"], "to": row["to"], "fromLane": str(row["from_lane"]), "toLane": str(row["to_lane"])}
                    for row in (*dead, *reached)]
    connections += [{"from": row["from"], "to": row["to"], "fromLane": str(from_lane), "toLane": str(to_lane)}
                    for row in counts for from_lane, to_lane in (*row["merges"], *row["feeders"])]
    zipper = sorted({row["node"] for row in counts if row["zipper"]})
    nodes = [{"id": node_id, "type": "zipper"} for node_id in zipper]
    nodes += [{"id": row["node"], "shape": row["shape"]} for row in shapes]
    return {
        "status": "measured" if connections or nodes else "no_effect",
        "ways_back": {"connection_count": len(back) + len(for_one_side), "rows": rows_of([*back, *for_one_side])[:REPORT_ROW_LIMIT]},
        "held_turns": {"connection_count": len(held), "rows": held[:REPORT_ROW_LIMIT]},
        "ways_from_the_vehicle_build": {"approach_count": len({row["from"] for row in given_back}),
                                        "connection_count": sum(len(row["added"]) for row in given_back),
                                        "rows": given_back[:REPORT_ROW_LIMIT]},
        "crossed_lanes": {"approach_count": len(crossed), "connection_count": sum(len(row["added"]) for row in crossed),
                          "rows": crossed[:REPORT_ROW_LIMIT]},
        "painted_lanes": {"approach_count": len({row["from"] for row in painted}),
                          "added_connection_count": sum(len(row["added"]) for row in painted),
                          "removed_connection_count": sum(len(row["removed"]) for row in painted),
                          "rows": painted[:REPORT_ROW_LIMIT]},
        "painted_for_two_turns": lost,
        "arrows_not_read": {"approach_count": len(unread), "rows": unread[:REPORT_ROW_LIMIT]},
        "shared_exits": {"approach_count": len({row["from"] for row in shared}),
                         "connection_count": sum(len(row["added"]) for row in shared), "rows": shared[:REPORT_ROW_LIMIT]},
        "dead_lanes": {"connection_count": len(dead), "node_count": len({row["node"] for row in dead}),
                       "rows": dead[:REPORT_ROW_LIMIT]},
        "lane_counts": {"connection_count": sum(len(row["merges"]) + len(row["feeders"]) for row in counts),
                        "node_count": len({row["node"] for row in counts}), "zipper_node_count": len(zipper),
                        "ending_lane_count": sum(len(row["merges"]) for row in counts),
                        "beginning_lane_count": sum(len(row["feeders"]) for row in counts),
                        "rows": counts[:REPORT_ROW_LIMIT]},
        "parted_roads": {"connection_count": len(reached), "rows": reached[:REPORT_ROW_LIMIT]},
        "lanes_without_a_way": {"lane_count": len(left), "painted_lane_count": sum(bool(row["arrows"]) for row in left),
                                "rows": left[:REPORT_ROW_LIMIT]},
        "undone": {"approach_count": len(set(net.undone)), "approaches": sorted(set(net.undone))[:REPORT_ROW_LIMIT]},
        "thin_nodes": {"node_count": len(shapes), "min_area_m": THIN_NODE_MIN_AREA_M, "depth_m": THIN_NODE_DEPTH_M,
                       "rows": shapes[:REPORT_ROW_LIMIT]},
        "connections": connections, "removed_connections": rows_of(before - after), "nodes": nodes,
    }


def missing_connections(net_file: Path, connections: Iterable[dict[str, str]]) -> list[dict[str, str]]:
    """The stated connections a compiled net does not hold between two car lanes."""
    net = read_lane_net(Path(net_file))
    return [row for row in connections
            if (row["to"], int(row["toLane"])) not in net.links.get(row["from"], {}).get(int(row["fromLane"]), ())]


def _row_key(line: str, keys: Iterable[str]) -> tuple[str | None, ...] | None:
    """The values of a line of a plain file that holds one whole connection row."""
    if not line.lstrip().startswith("<connection "):
        return None
    try:
        row = ET.fromstring(line)
    except ET.ParseError:
        return None
    return tuple(row.get(key) for key in keys)


def add_connection_rows(connection_file: Path, connections: Iterable[dict[str, str]],
                        removed: Iterable[dict[str, str]] = ()) -> None:
    """Add rows to a plain connection file that the caller wrote and take out the ``removed`` ones. The file states
    the connections of every edge already, so a row here is one connection more."""
    path = Path(connection_file)
    text = path.read_text(encoding="utf-8")
    keys = ("from", "to", "fromLane", "toLane")
    gone = {tuple(row[key] for key in keys) for row in removed}
    if gone:
        text = "".join(line for line in text.splitlines(keepends=True) if _row_key(line, keys) not in gone)
    rows = "".join("    " + ET.tostring(ET.Element("connection", row), encoding="unicode") + "\n" for row in connections)
    head, tag, tail = text.rpartition("</connections>")
    if not tag:
        raise ValueError(f"{path} is not a plain connection file.")
    path.write_text(head + rows + tag + tail, encoding="utf-8")


def write_node_patch(path: Path, nodes: Iterable[dict[str, str]]) -> None:
    """A node file that changes the type or the shape of nodes the plain node file holds."""
    root = ET.Element("nodes")
    for row in nodes:
        ET.SubElement(root, "node", row)
    ET.indent(root)
    Path(path).write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
