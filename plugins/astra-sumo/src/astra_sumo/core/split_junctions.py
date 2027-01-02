"""Split junctions of an OSM-built SUMO net: the node groups to join and the turn restrictions a join changes.

OSM often maps one intersection as several nodes a few metres apart, for example the two carriageways of a dual
road. netconvert gives each node its own junction polygon; when the polygons cover the edge between two nodes, that
edge keeps a lane length of 0.1-1 m and holds no vehicle. A vehicle that turns into it stops inside the first
junction, and the foe rules of two separate junctions do not see each other's links: in central Dresden these edges
carried lane traps, a turning deadlock and the collisions of multi-node signal centres. Joining such a group into
one junction (a <join> row in the node file) gives it one polygon and one set of foe relations.
"""
from __future__ import annotations

import gzip
import itertools
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import shapely

from .lane_joins import DEFAULT_LANE_WIDTH_M, _points

# A vehicle edge whose every lane is shorter than SPLIT_EDGE_M after netconvert cut the junction polygons links two
# parts of one junction (central Dresden: 0.1-1.34 m, median edges of Koenneritzstrasse 1.02 and 1.27 m). Between
# two junctions of one signal controller the limit is CONTROLLER_SPLIT_EDGE_M, one passenger car with its gap
# (5 m + 2.5 m): a shorter median edge stores no vehicle, so a car that turns into it stands across the first half
# until the second half gets green and blocks the lane behind it. A group that had to take in the rest of a
# multi-node controller and is then wider than SPLIT_SPAN_M is left alone.
# One junction per real intersection (2026-12): SUMO stores no vehicle on an edge shorter than a car with its gap,
# so a car entering it stands in the junction behind, and netconvert only pairs opposing approaches into one phase
# inside one junction. The human references of the exam have 0-3 edges under 7.5 m between two signalised junctions
# per case (14 on Brunswick, 46 on Dublin) and signal junctions 17-42 m across at the median, 28-74 m at the 90th
# percentile; with SPLIT_EDGE_M 1, SPLIT_SPAN_M 30 and JOIN_SPAN_M 40 ASTRA left 5-207 such edges and junctions
# 9-17 m across. With 7.5, 75 and 75 and JOIN_SIGNAL_SATELLITES, on seven cases the short edges fell (Hanover 41
# to 11, Brunswick 80 to 45, InTAS 44 to 16, Bad Hersfeld 8 to 1), join recall rose 3-12 points and precision
# fell 2-5; with the reference's trips over ten seeds, InTAS went from 78.5 to 93.7 % arrived and the median of
# teleports fell on every case (Hanover 84 to 20, Brunswick 654 to 285).
SPLIT_EDGE_M = 7.5
CONTROLLER_SPLIT_EDGE_M = 7.5
SPLIT_SPAN_M = 75.0
# Whether two signals closer together than SPLIT_EDGE_M are joined whatever stands there: a stop line before its
# junction, a crossing behind it, or a stop line and a crossing in a row. A signal next to an unsignalised junction
# stays apart. See SPLIT_EDGE_M for the measurements.
JOIN_SIGNAL_SATELLITES = True
# Link lengths at which a group wider than the span is cut into parts, longest first. On the Hamburg twin network a
# chain of nine nodes 115 m across was left apart as a whole and kept three edges of 0.2-0.3 m between signals.
WIDE_GROUP_LINK_STEPS_M = (5.0, 3.0, 1.5, 0.75, 0.3)
# Whether a join takes in the nodes where one of its approaches splits into parallel edges (or its exits merge)
# within APPROACH_SPLIT_M. The human references build a large signalised junction with 3-4 approaches (5 or more at
# 0-6 % of the junctions over 40 m, 17 % on InTAS); ASTRA had 5 or more at 8-23 %, and on the Hamburg twin network
# every one of those nine junctions had two or more edges arriving from one direction.
ABSORB_APPROACH_SPLITS = True
APPROACH_SPLIT_M = 20.0
APPROACH_SPLIT_SPAN_M = 110.0
# The widest group joined without a controller closure or a controller or median edge (geometry clusters, road
# links, short edges). Without a limit such chains made joins of 54-118 m in the human-reference exam. At 30 m the
# TUM Ingolstadt build lost 27 of its human joins, 10 of them 30-42 m wide; 9 were 30-40 m.
JOIN_SPAN_M = 75.0
# Whether an unsignalised node with two neighbours inside a junction polygon joins that junction. Off: on central
# Dresden it joined 759 groups instead of 106 and removed the first or last edge of 105 of 2,265 boundary trips. With
# it, a 1.5 m edge limit, _WIDEN_BEFORE_JOINS, two join rounds and _STOP_LINE_SUB_CLUSTERS together, 92.9-98.8 % of the
# remaining 1x boundary load arrived and up to 136 vehicles stood still, against 98.4-99.7 % and up to 9 without them.
# The five were measured together, not one by one. The 1.5 m limit did not keep the Koenneritzstrasse join either:
# the turn-restriction check dropped it.
SPLIT_ATTACH_TWO_NEIGHBOUR_NODES = False
# The median crossing between the two carriageways of an unsignalised junction: two opposite edges, each shorter
# than a car (CONTROLLER_SPLIT_EDGE_M) and each left only by giving way. A car waits on each with its tail in the
# junction the other has to cross, and neither moves again. Such a pair of junctions is joined. On central Dresden
# (10 pairs, Koenneritzstrasse/Friedrichstrasse among them) nine seeds of the 1x boundary load then left no standing
# vehicle, against 57 in four of the seeds before. 98.5 % arrived within the hour against 98.8 %: with these joins
# and the ones the plain finish keeps, more traffic reaches a centre downstream that gives each approach 12 s of
# green. The joins need the master finished on its plain files: some open turns that OSM restrictions forbid.
SPLIT_JOIN_YIELDING_MEDIANS = True
# The join distance of netconvert's own junction join (--junctions.join-dist), whose node clusters are joined as
# well; None leaves them out. The rules above join what stores no vehicle; a person who cleans a network joins what
# is one intersection on the ground. Against the manually cleaned TUM Ingolstadt network (912 joined junctions) the
# joins of the whole city went from 172 to 2,019 and the share of its joins that are one junction here from 5 % to
# 61 %, which is what netconvert's join has alone; 83 % of the joins that can be judged hold nodes of one of its
# junctions (85 % before). 15, 20 and 30 m found 64-66 % and agreed in 81, 79 and 72 %. On central Dresden 99.3,
# 99.4 and 98.7 % of the 1x boundary load arrived (98.4, 97.8 and 99.0 % before) with 5-7 collisions a run
# instead of 1-3, most of them at one joined junction of 23 nodes. A limit of 14 nodes, the largest join of the
# reference, would cost 1.6 points of that share.
GEOMETRY_JOIN_DISTANCE_M: float | None = 10.0
# Where a service road meets a public road, OSM often splits the service road again a few metres in (a car park
# entrance, a house access). netconvert's join leaves that second node out: it counts only the neighbours a car can
# reach, and a service road is closed to cars by default. A service-road junction linked to a junction on a public
# road by a service road shorter than this is joined to it; None leaves these pairs out. Among the neighbouring
# junction pairs of Ingolstadt that netconvert does not join, the TUM reference has 77-80 % of these in one junction
# (west and east half alike), against 43 % of two service-road junctions and 5 % of two path junctions. In the build
# of the whole city the share of its joins found went from 61.2 to 66.7 %, the joins that agree stayed at 83 %.
# Off by default (10.0 turns it on): added to netconvert's clusters it cost 11 joins net over eight cases of the
# human-reference exam (found minus joins over two human junctions).
ACCESS_JOIN_DISTANCE_M: float | None = None
# The rules at the top read the net as cars see it: a service road is closed to them by default, so a junction with
# a service road counts as fewer arms and a service edge as no link. A person who joins junctions in netedit sees the
# shapes: two junctions whose shapes leave nothing of the road between them look like one. An edge of a public or
# service road (not a path) that the junction shapes cut to under this length links its two nodes when each has three
# or more neighbours over every road class; None leaves this out. Among the neighbouring junction pairs of
# Ingolstadt that netconvert's join and the access pairs leave apart, the TUM reference has 71 % of the service
# links, 64 % of the major and 51 % of the minor road links under 0.5 m in one junction, and 18 % of the paths; at
# 12 m and more it is under 1 %. In the build of the whole city the share of its joins found went from 66.7 to
# 76.5 % and the joins that agree with it from 83.2 to 81.5 %; the two halves of the city gave the same shares.
# At 1 m the shares were 78 and 80 % (netconvert's clusters with the pairs, not a build), with paths 79 and 76 %.
# Off by default (0.5 turns it on): those people join more than others. Added to netconvert's clusters it cost 229
# joins net over eight cases of the human-reference exam and gained only on TUM Ingolstadt (+46); over 17 cases
# netconvert's clusters with the safety joins alone scored 513 against 393 with this and the access pairs.
ROAD_SPLIT_EDGE_M: float | None = None
# Whether the three neighbours of ROAD_SPLIT_EDGE_M count footway, cycleway and path edges. In the multimodal master a
# footway stub or a kerb node then makes a third arm: in the human-reference exam (Hamburg TAVF, Berlin
# Doerpfeldstrasse) seven joins the people kept apart came from road edges cut to 0.2-0.26 m between such nodes.
# False counts the neighbours over public and service roads only. Measured with False: exam over-joins 15/4/13 ->
# 12/3/9 (TAVF, Doerpfeldstrasse 2023 and 2026), but the TUM Ingolstadt build found 540 instead of 588 of its human
# joins (69.0 % against 75.1 %) at 83.3 % instead of 82.6 % agreement: those people join across footway stubs.
ROAD_SPLIT_COUNT_PATHS = True
_PUBLIC_ROAD_CLASSES = frozenset({
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link",
    "tertiary", "tertiary_link", "unclassified", "residential", "living_street", "road"})
# Whether a group holding two or more junctions of one roundabout ring is left unjoined. netconvert 1.27.1 crashes
# (0xC0000005) when <join> rows merge nodes of a ring it loaded as a roundabout from OSM (junction=roundabout): the
# roundabout keeps edges the join deleted. Monaco: two such joins on a 58 m ring crashed a 33 KB extract 10 of 10
# times; without the ring joins the full master built 100 of 100 times. The exam also had small roundabouts joined
# into one junction that the people kept as rings (Dublin, Luxembourg).
SKIP_ROUNDABOUT_RING_JOINS = True
# A join can leave a node outside it that only the joined junction reaches: each of its edges runs to or from the
# joined junction, one each way, and one of them is cut by the new junction polygon to under POCKET_EDGE_M (a U-turn
# pocket). The rules above read the net before the join, where these edges are still metres long. A vehicle bound
# for the pocket stops inside the joined junction and the next green runs into it. Brunswick, Willy-Brandt-Platz
# (netconvert's clusters with the safety joins only): a 0.2 m edge to the turn-around node 28007025 left 11 of 300
# vehicles running and 3 collisions, the same in two builds. A pocket node that netconvert's own cluster holds with
# the group is taken into the join (netconvert and the human net join it); otherwise the join is dropped.
# None leaves pockets alone. Until January 2027 the stub of a footway or of a service road closed to cars counted as a
# pocket: in Hamburg, Zurich and Ingolstadt 88 joins of whole junctions were given up, 46 of them for a foot or cycle path.
POCKET_EDGE_M: float | None = 1.0
# SUMO does not load a net with a junction of more links than this ("Junction logic ... is larger than allowed").
JUNCTION_LINK_LIMIT = 256
# A way through a junction that bends this far leads back to where the car came from. Looked at over so many metres of
# both roads: the two carriageways of a street part at any angle and run side by side only after that. Of the ways that
# joins took away in Hamburg, Zurich and Ingolstadt (January 2027) 17 turned round the end of an island: they bend
# 90-150 degrees over the first 7.5 m and 150-169 over 30 m, the other ways 92 at most.
TURN_BACK_DEG = 120.0
TURN_BACK_LOOK_M = 30.0
# A road that parts before its stop lines is left out of the junction when two cars with their gaps have room between the
# place and every stop line (leave_forks_out); where it does not part and only gets more car lanes, one car is enough. The
# stop lines of two branches of one junction lie 16 and 26 m apart where one of them passes beside it (Hamburg, Budapester
# Strasse and Neuer Pferdemarkt, January 2027).
FORK_ROOM_M = 2 * SPLIT_EDGE_M
FORK_LIGHTS_M = 30.0
FORK_COSTS_A_STAGE = "the lights would take too long"
# A free slip road: it leaves a road with no light in the SLIP_BEFORE_M before the place, has none itself, and the junction's
# light stands within SLIP_AHEAD_M on the other way (_slip_road). Of the places of Hamburg, Zurich and Ingolstadt where a
# branch meets no light, 31 have the last light of their road 0 to 20 m before them, none 20 to 40 m, and 11 farther away:
# the first leave behind the stop line. 69 slip roads are free by it; with 30 or 50 m it is the same 69, with 60 m ahead 64.
# No road is left shorter than SLIP_ROOM_M. Where a slip road is farthest from the way round the corner, SLIP_GROUND_M of ground
# or more lie between their lanes: 3.2 m and more at 49 of the 50 that come into an exit, none at a turning lane that the map
# draws as a way of its own (Hamburg, Theodor-Heuss-Platz; January 2027). It is no longer than SLIP_M and its exit no longer than
# SLIP_AHEAD_M: 86 and 35 m are the most at the slip roads that joins had taken, 195 and 182 m at streets that only look like one.
SLIP_BEFORE_M = 40.0
SLIP_AHEAD_M = 80.0
SLIP_M = 150.0
SLIP_ROOM_M = 10.0
SLIP_GROUND_M = 2.0
# Ways of cars that joins took away: joined junction: (from road, to road): (lane of the first, lane of the second).
LostWays = dict[str, dict[tuple[str, str], set[tuple[int, int]]]]
_WAY_ID = re.compile(r"-?(\d+)")


@dataclass
class NetView:
    """The parts of a SUMO net the split-junction rules read."""

    edges: dict[str, tuple[str, str, list[float], bool, bool]] = field(default_factory=dict)  # from, to, lengths, passenger, vehicle
    junctions: dict[str, tuple[str, float, float]] = field(default_factory=dict)  # type, x, y
    passenger_links: dict[str, set[str]] = field(default_factory=dict)  # from edge: to edges
    controller_nodes: dict[str, set[str]] = field(default_factory=dict)  # tl: junctions it signals
    cycles: dict[str, float] = field(default_factory=dict)
    yielding_edges: set[str] = field(default_factory=set)  # edges whose every link onto another edge gives way
    link_counts: dict[str, int] = field(default_factory=dict)  # junction: links in its right-of-way logic
    road_edges: set[str] = field(default_factory=set)  # edges whose OSM class is a public or a service road
    link_roads: set[str] = field(default_factory=set)  # edges of a class "*_link"
    incoming: dict[str, list[str]] = field(default_factory=dict)
    outgoing: dict[str, list[str]] = field(default_factory=dict)
    roundabouts: list[frozenset[str]] = field(default_factory=list)  # the junctions of each roundabout ring
    car_lanes: dict[str, dict[int, frozenset[int]]] = field(default_factory=dict)  # edge: car lane: lanes within reach
    car_links: dict[str, set[tuple[int, str, int]]] = field(default_factory=dict)  # from edge: lane, to edge, its lane
    lines: dict[str, list[tuple[float, float]]] = field(default_factory=dict)  # car edge: line of its first car lane
    sides: dict[str, list[list[tuple[float, float]]]] = field(default_factory=dict)  # car edge: lines of its outermost lanes


def _elements(path: Path) -> Iterator[ET.Element]:
    """Top-level children of a net, each complete, cleared after use."""
    context = ET.iterparse(path, events=("start", "end"))
    _, root = next(context)
    depth = 0
    for event, element in context:
        if event == "start":
            depth += 1
            continue
        depth -= 1
        if depth == 0:
            yield element
            root.remove(element)


def _within_reach(car_lanes: Mapping[int, ET.Element], index: int) -> frozenset[int]:
    """The lanes a car on lane ``index`` can change to, itself included: those side by side with it. A lane closed to
    cars parts them, and so does a line that cars may not cross (``changeLeft``, ``changeRight``)."""
    reach = {index}
    for step, key in ((1, "changeLeft"), (-1, "changeRight")):
        at = index
        while at + step in car_lanes and {"passenger", "all"} & set(car_lanes[at].get(key, "all").split()):
            at += step
            reach.add(at)
    return frozenset(reach)


def read_net(net_file: Path) -> NetView:
    from .network.network_layers import VEHICLE_LAYER_CLASSES
    from .osm_access import _permission_set

    vehicle_classes = frozenset(VEHICLE_LAYER_CLASSES)
    view = NetView()
    lane_classes: dict[str, frozenset[str]] = {}
    link_states: dict[str, set[str]] = {}
    for element in _elements(Path(net_file)):
        if element.tag == "edge" and not element.get("function"):
            lengths, passenger, roadway = [], False, []
            car_lanes: dict[int, ET.Element] = {}
            for lane in element.findall("lane"):
                attributes = lane.attrib if "allow" in lane.attrib or "disallow" in lane.attrib else element.attrib
                classes = frozenset(_permission_set(attributes))
                lane_classes[lane.get("id")] = classes
                lengths.append(float(lane.get("length", "0")))
                if classes & vehicle_classes:
                    roadway.append(lane)
                if "passenger" in classes:
                    passenger = True
                    car_lanes[int(lane.get("index", "0"))] = lane
            view.edges[element.get("id")] = (element.get("from"), element.get("to"), lengths, passenger, bool(roadway))
            if passenger:
                view.car_lanes[element.get("id")] = {index: _within_reach(car_lanes, index) for index in car_lanes}
                view.lines[element.get("id")] = _points(next(iter(car_lanes.values())).get("shape", ""))
                view.sides[element.get("id")] = [_points(lane.get("shape", "")) for lane in (roadway[0], roadway[-1])]
            road = (element.get("type") or "").split("|")[0].removeprefix("highway.")
            if road == "service" or road in _PUBLIC_ROAD_CLASSES:
                view.road_edges.add(element.get("id"))
            if road.endswith("_link"):
                view.link_roads.add(element.get("id"))
            view.incoming.setdefault(element.get("to"), []).append(element.get("id"))
            view.outgoing.setdefault(element.get("from"), []).append(element.get("id"))
        elif element.tag == "junction" and element.get("type") != "internal":
            view.junctions[element.get("id")] = (element.get("type") or "", float(element.get("x", "0")),
                                                 float(element.get("y", "0")))
            view.link_counts[element.get("id")] = len(element.findall("request"))
        elif element.tag == "roundabout":
            view.roundabouts.append(frozenset((element.get("nodes") or "").split()))
        elif element.tag == "tlLogic" and element.get("id") not in view.cycles:
            view.cycles[element.get("id")] = round(sum(float(phase.get("duration", "0"))
                                                       for phase in element.findall("phase")), 6)
        elif element.tag == "connection" and element.get("from") in view.edges:
            from_edge, to_edge = element.get("from"), element.get("to")
            if element.get("tl"):
                view.controller_nodes.setdefault(element.get("tl"), set()).add(view.edges[from_edge][1])
            if to_edge in view.edges:
                link_states.setdefault(from_edge, set()).add(element.get("state") or "")
            # A connection with its own permissions (a turn only buses may take) is open to those classes only.
            own = "passenger" in _permission_set(element.attrib) if {"allow", "disallow"} & element.attrib.keys() else True
            if own and to_edge in view.edges \
                    and "passenger" in lane_classes.get(f"{from_edge}_{element.get('fromLane')}", ()) \
                    and "passenger" in lane_classes.get(f"{to_edge}_{element.get('toLane')}", ()):
                view.passenger_links.setdefault(from_edge, set()).add(to_edge)
                view.car_links.setdefault(from_edge, set()).add(
                    (int(element.get("fromLane", "0")), to_edge, int(element.get("toLane", "0"))))
    view.yielding_edges = {edge_id for edge_id, states in link_states.items() if states == {"m"}}
    return view


def cluster_id(nodes: Iterable[str]) -> str:
    """The id netconvert 1.27.1 gives a joined node group: the first four sorted ids and a count of the rest."""
    ordered = sorted(nodes)
    return "cluster_" + "_".join(ordered[:4]) + (f"_#{len(ordered) - 4}more" if len(ordered) > 4 else "")


def merge_with_earlier_joins(
    groups: Iterable[Iterable[str]], joins: list[list[str]], dropped_groups: Collection[frozenset[str]] = (),
) -> tuple[list[list[str]], list[list[str]], dict[str, list[list[str]]]]:
    """Groups of a later join round that contain junctions joined earlier, as one join with those joins.

    ``groups`` are node lists read from a network in which ``joins`` are built, so an earlier join appears in them
    as its ``cluster_`` junction. Returns the joins without the ones taken up, the merged joins as lists of the
    original nodes, and per merged cluster id the earlier joins it replaces. A group without a cluster is left to
    the caller; one with a cluster no join made, one that an earlier group of the same call already took a join
    of, and one whose merged nodes were dropped before stay out.
    """
    earlier = {cluster_id(nodes): list(nodes) for nodes in joins}
    wholes: list[list[str]] = []
    parts: dict[str, list[list[str]]] = {}
    for group in groups:
        nodes = list(group)
        clusters = [node_id for node_id in nodes if node_id.startswith("cluster_")]
        if not clusters or any(cluster not in earlier for cluster in clusters):
            continue
        whole = sorted({node_id for node_id in nodes if node_id not in clusters}.union(
            *(earlier[cluster] for cluster in clusters)))
        if frozenset(whole) in dropped_groups:
            continue
        parts[cluster_id(whole)] = [earlier.pop(cluster) for cluster in clusters]
        wholes.append(whole)
    return list(earlier.values()), wholes, parts


def pocket_nodes(view: NetView, junction: str, edge_m: float) -> set[str]:
    """The nodes of ``view`` whose every car edge runs to or from ``junction``, with a car edge each way and one of them
    shorter than ``edge_m`` on every lane (see POCKET_EDGE_M). Only edges open to passenger cars count: nobody drives
    into the stub of a footway or of a service road that is closed to cars, so it cannot hold a car in the junction."""
    def cars(edge_ids: Iterable[str]) -> list[str]:
        return [edge_id for edge_id in edge_ids if view.edges[edge_id][3]]

    neighbours = ({view.edges[edge_id][1] for edge_id in cars(view.outgoing.get(junction, ()))}
                  | {view.edges[edge_id][0] for edge_id in cars(view.incoming.get(junction, ()))})
    found = set()
    for node_id in neighbours - {junction}:
        incoming, outgoing = cars(view.incoming.get(node_id, ())), cars(view.outgoing.get(node_id, ()))
        if (incoming and outgoing and all(view.edges[edge_id][0] == junction for edge_id in incoming)
                and all(view.edges[edge_id][1] == junction for edge_id in outgoing)
                and any(max(view.edges[edge_id][2], default=0.0) < edge_m for edge_id in incoming + outgoing)):
            found.add(node_id)
    return found


def cluster_groups(node_ids: Iterable[str]) -> list[list[str]]:
    """The node groups that the joined-node ids of a netconvert run name (``cluster_a_b_c``).

    The run needs a --max-join-ids above its largest cluster: an id cut to ``..._#3more`` names no group here.
    """
    groups = []
    for node_id in node_ids:
        parts = node_id[len("cluster_"):].split("_") if node_id.startswith("cluster_") else []
        if len(parts) > 1 and not any(part.startswith("#") or not part for part in parts):
            groups.append(sorted(parts))
    return sorted(groups)


def access_junction_pairs(node_file: Path, edge_file: Path, *, distance_m: float) -> list[list[str]]:
    """Pairs of a junction on a public road and a service-road junction that a short service road links.

    Read from the plain node and edge files of an import without joins. Both nodes have three or more neighbours.
    The edges between them are service roads, the shortest under ``distance_m`` (along its shape, or the straight
    line between the nodes). One node has an edge of a public road class, the other has none.
    """
    position = {element.get("id"): (float(element.get("x", "0")), float(element.get("y", "0")))
                for element in _elements(Path(node_file)) if element.tag == "node"}
    neighbours: dict[str, set[str]] = {}
    public: set[str] = set()
    links: dict[tuple[str, str], tuple[bool, float]] = {}  # node pair: only service roads between them, shortest
    for element in _elements(Path(edge_file)):
        start, end = element.get("from"), element.get("to")
        if element.tag != "edge" or start == end or start not in position or end not in position:
            continue
        road = (element.get("type") or "").split("|")[0].removeprefix("highway.")
        neighbours.setdefault(start, set()).add(end)
        neighbours.setdefault(end, set()).add(start)
        if road in _PUBLIC_ROAD_CLASSES:
            public.update((start, end))
        shape = [tuple(float(value) for value in point.split(",")[:2]) for point in (element.get("shape") or "").split()]
        shape = shape if len(shape) > 1 else [position[start], position[end]]
        length = sum(math.dist(a, b) for a, b in zip(shape, shape[1:]))
        key = (start, end) if start < end else (end, start)
        service, shortest = links.get(key, (True, length))
        links[key] = (service and road == "service", min(shortest, length))
    return sorted([a, b] for (a, b), (service, length) in links.items()
                  if service and length < distance_m and (a in public) != (b in public)
                  and len(neighbours[a]) >= 3 and len(neighbours[b]) >= 3)


def split_junction_groups(
    view: NetView, *, edge_m: float | None = None, span_m: float | None = None, excluded: Iterable[str] = (),
    controller_edge_m: float | None = None, geometry_groups: Iterable[Iterable[str]] = (), exits: Iterable[str] = (),
    centre_signals: Mapping[str, Iterable[str]] | None = None,
) -> dict[str, Any]:
    """Node groups linked by vehicle edges shorter than ``edge_m`` that start or end at a node with 3+ neighbours.

    The other end has 3+ vehicle-road neighbours too, or it is an unsignalised node with two (a way split or
    crossing node inside the junction polygon); a signalised two-neighbour node is a stop line and stays apart, so
    that a join never signalises a whole junction. An edge between two junctions with 3+ neighbours that one
    controller signals links them when it is shorter than ``controller_edge_m``. A group takes in every node of a
    controller that signals two or more junctions and has a node in the group, so that a join never splits a
    controller; a group that grew that way to more than ``span_m`` across is skipped, and so is every group with a
    node in ``excluded``. Two unsignalised junctions with 3+ neighbours are linked as well when the two edges
    between them are both shorter than ``controller_edge_m`` and both in ``view.yielding_edges``
    (SPLIT_JOIN_YIELDING_MEDIANS). A group that the controller or median edges made wider than ``span_m`` is not
    joined as a whole: one junction that wide gridlocks. Its parts linked by the edges under ``edge_m`` are judged
    on their own instead.

    An edge in ``view.road_edges`` shorter than ROAD_SPLIT_EDGE_M links its nodes as well when each has 3+
    neighbours over the edges of every class, whether or not cars may use the edge.

    ``geometry_groups`` are node groups found elsewhere (cluster_groups of a --junctions.join run). A group whose
    nodes are all junctions of the view links them like the edges under ``edge_m`` do; any other is counted in
    ``geometry_groups_not_in_net`` and left out. The stop-line signals of a cluster stay in it: without them the
    joined junction has no signal between the signals of its approaches (central Dresden: 51-60 % of the 1x
    boundary load arrived, against 99 % with them).

    ``exits`` are nodes where a road leaves the network. Nothing links them, and the rest of their group is joined
    without them: a junction near the border would else swallow the last piece of the road and nobody could leave there.

    ``centre_signals`` names, per stop-line controller, the signals it took over from its own signal group
    (_take_in_centre_signals).
    """
    edge_m = SPLIT_EDGE_M if edge_m is None else edge_m
    span_m = SPLIT_SPAN_M if span_m is None else span_m
    controller_edge_m = CONTROLLER_SPLIT_EDGE_M if controller_edge_m is None else controller_edge_m
    excluded, exits = set(excluded), set(exits)
    neighbours: dict[str, set[str]] = {}
    for start, end, _, _, vehicle in view.edges.values():
        if vehicle and start != end:
            neighbours.setdefault(start, set()).add(end)
            neighbours.setdefault(end, set()).add(start)
    signalled_by: dict[str, set[str]] = {}
    for tl_id, nodes in view.controller_nodes.items():
        for node_id in nodes:
            signalled_by.setdefault(node_id, set()).add(tl_id)

    def joinable(node_id: str, other: str) -> bool:
        count = len(neighbours.get(node_id, ()))

        def signalised(junction_id: str) -> bool:
            return (junction_id in signalled_by
                    or view.junctions.get(junction_id, ("",))[0].startswith("traffic_light"))

        if count >= 3:
            return True
        # Two signals closer together than one car is long are one signal, whatever stands there: a stop line
        # before its junction, a crossing behind it, or a stop line and a crossing in a row. Next to an
        # unsignalised junction a signal stays apart, so a join never signalises a junction.
        if JOIN_SIGNAL_SATELLITES and signalised(node_id) and signalised(other):
            return True
        if not (count == 2 and len(neighbours.get(other, ())) >= 3):
            return False
        return SPLIT_ATTACH_TWO_NEIGHBOUR_NODES and not signalised(node_id)

    multi = {tl_id: nodes for tl_id, nodes in view.controller_nodes.items() if len(nodes) > 1}
    node_controllers: dict[str, set[str]] = {}
    for tl_id, nodes in multi.items():
        for node_id in nodes:
            node_controllers.setdefault(node_id, set()).add(tl_id)
    every_neighbour: dict[str, set[str]] = {}
    for edge_id, (start, end, *_) in view.edges.items():
        if start != end and (ROAD_SPLIT_COUNT_PATHS or edge_id in view.road_edges):
            every_neighbour.setdefault(start, set()).add(end)
            every_neighbour.setdefault(end, set()).add(start)
    plain, by_controller, yielding, by_road = [], [], set(), []
    plain_length: dict[tuple[str, str], float] = {}
    for edge_id, (start, end, lengths, _, vehicle) in sorted(view.edges.items()):
        if start == end or not lengths or start in exits or end in exits:
            continue
        if (ROAD_SPLIT_EDGE_M is not None and edge_id in view.road_edges and max(lengths) < ROAD_SPLIT_EDGE_M
                and len(every_neighbour[start]) >= 3 and len(every_neighbour[end]) >= 3):
            by_road.append((start, end))
        if not vehicle:
            continue
        junctions = len(neighbours.get(start, ())) >= 3 and len(neighbours.get(end, ())) >= 3
        if max(lengths) < edge_m and joinable(start, end) and joinable(end, start):
            plain.append((start, end))
            # Two edges between the same junctions link them at the shorter one, whichever id comes last.
            plain_length[(start, end)] = min(max(lengths), plain_length.get((start, end), math.inf))
        elif max(lengths) < controller_edge_m and junctions and signalled_by.get(start, set()) & signalled_by.get(end, set()):
            by_controller.append((start, end))
        elif (SPLIT_JOIN_YIELDING_MEDIANS and max(lengths) < controller_edge_m and junctions
              and edge_id in view.yielding_edges and not signalled_by.get(start) and not signalled_by.get(end)):
            yielding.add((start, end))
    by_median = sorted(pair for pair in yielding if pair[::-1] in yielding)
    by_geometry, geometry_count, geometry_unknown = [], 0, 0
    for nodes in geometry_groups:
        nodes = sorted(set(nodes) - exits)
        if len(nodes) < 2 or any(node_id not in view.junctions for node_id in nodes):
            geometry_unknown += 1
            continue
        geometry_count += 1
        by_geometry += [(nodes[0], other) for other in nodes[1:]]
    links = plain + by_road + by_geometry

    def grouping(pairs: list[tuple[str, str]]) -> tuple[list[set[str]], set[str], set[frozenset[str]]]:
        """The node groups the linked pairs form, each closed over its multi-node controllers, the linked nodes, and
        the groups in which a controller closure merged two or more separately linked parts."""
        parent: dict[str, str] = {}

        def find(node_id: str) -> str:
            parent.setdefault(node_id, node_id)
            while parent[node_id] != node_id:
                parent[node_id] = parent[parent[node_id]]
                node_id = parent[node_id]
            return node_id

        for start, end in pairs:
            parent[find(start)] = find(end)
        grouped: dict[str, set[str]] = {}
        for node_id in parent:
            grouped.setdefault(find(node_id), set()).add(node_id)
        groups = [set(nodes) for nodes in grouped.values() if len(nodes) > 1]
        seeded = set().union(*groups) if groups else set()
        origins = [frozenset(nodes) for nodes in groups]
        changed = True
        while changed:
            changed = False
            for index, nodes in enumerate(groups):
                need = set().union(*(multi[tl_id] for node_id in nodes for tl_id in node_controllers.get(node_id, ())))
                if not need <= nodes:
                    nodes |= need
                    changed = True
                for other in range(len(groups) - 1, index, -1):
                    if groups[other] & nodes:
                        nodes |= groups.pop(other)
                        changed = True
        # The linked parts are disjoint, so a group holding two of them was merged by a controller closure.
        merged = {frozenset(nodes) for nodes in groups if sum(1 for origin in origins if origin <= nodes) > 1}
        return groups, seeded, merged

    def span(nodes: set[str]) -> float:
        points = [view.junctions[node_id][1:] for node_id in nodes if node_id in view.junctions]
        return max((math.dist(a, b) for a in points for b in points), default=0.0)

    kept, skipped = [], []

    def tighter_parts(nodes: set[str]) -> list[set[str]]:
        """The parts of a too-wide group under the largest link length at which every part fits the span."""
        for limit_m in WIDE_GROUP_LINK_STEPS_M:
            parts: list[set[str]] = []
            for (start, end), length in plain_length.items():
                if length < limit_m and start in nodes and end in nodes:
                    touching = [part for part in parts if start in part or end in part]
                    parts = [part for part in parts if part not in touching] + [{start, end}.union(*touching)]
            parts = [part for part in parts if not part & excluded]
            if parts and all(span(part) <= max(span_m, JOIN_SPAN_M) for part in parts):
                return sorted(parts, key=lambda rows: sorted(rows))
        return []

    wider = by_controller + by_median
    wider_linked = {node_id for pair in wider for node_id in pair}

    def limit(nodes: set[str], seeded: set[str], merged: set[frozenset[str]], level: int) -> float:
        """span_m for a group a controller closure grew or merged, or a controller or median edge made;
        JOIN_SPAN_M otherwise. A closure that merges two linked parts adds no node, yet it makes one junction of
        two (human-reference exam, LuST: two signal junctions 27-30 m apart passed the 40 m limit)."""
        if nodes - seeded or frozenset(nodes) in merged or (level == 0 and nodes & wider_linked):
            return span_m
        return max(span_m, JOIN_SPAN_M)

    def judge(nodes: set[str], seeded: set[str], merged: set[frozenset[str]], level: int) -> None:
        row = {"nodes": sorted(nodes), "span_m": round(span(nodes), 2), "added_controller_nodes": sorted(nodes - seeded)}
        if nodes & excluded:
            skipped.append({**row, "reason": "excluded_after_check"})
        elif SKIP_ROUNDABOUT_RING_JOINS and any(len(ring & nodes) > 1 for ring in view.roundabouts):
            skipped.append({**row, "reason": "roundabout_ring_join"})
        elif row["span_m"] > limit(nodes, seeded, merged, level):
            reason = ("controller_closure_too_wide" if row["added_controller_nodes"] or frozenset(nodes) in merged
                      else "group_too_wide")
            skipped.append({**row, "reason": reason})
            # A group that is too wide is cut at its longest links first, so that the nodes its shortest edges
            # link still become junctions: an edge of 0.2 m stores no car whatever the width of the group.
            for part in tighter_parts(nodes):
                kept.append({"nodes": sorted(part), "span_m": round(span(part), 2), "added_controller_nodes": [],
                             "part_of_wide_group": True})
        else:
            kept.append(row)

    # Every joined group stays within its limit, whatever linked it: chained geometry clusters and road links made
    # joins of 54-118 m in the human-reference exam (Bologna, Hamburg TAVF, Berlin), each one junction in SUMO. A
    # group that is too wide falls back to the parts that stronger links make: without the controller and median
    # edges, then without the road links, then each geometry cluster on its own (with the edges under ``edge_m``
    # among the nodes no cluster holds), and inside a cluster that is still too wide, the edges under ``edge_m``.
    # Going from a chain straight to the short edges dropped every cluster of the chain, also the clusters that fit
    # (human-reference exam: Dublin, HaTS, InTAS and Bad Hersfeld lost signal junctions netconvert's join has).
    layers: list[tuple[list[tuple[str, str]], str]] = []
    for pairs, reason in ((links + wider, ""), (links, "controller_or_median_group_too_wide"),
                          (plain + by_geometry, "road_linked_group_too_wide"),
                          (by_geometry, "geometry_chain_too_wide"),
                          (plain, "geometry_group_too_wide")):
        if not layers or (pairs and set(pairs) != set(layers[-1][0])):
            layers.append((pairs, reason))
    controller_linked = {node_id for pair in by_controller for node_id in pair}

    def settle(nodes: set[str], seeded: set[str], merged: set[frozenset[str]], level: int) -> None:
        if span(nodes) <= limit(nodes, seeded, merged, level) or level + 1 >= len(layers) or nodes & excluded:
            judge(nodes, seeded, merged, level)
            return
        reason = layers[level + 1][1]
        if level == 0 and reason == "controller_or_median_group_too_wide":
            reason = "controller_group_too_wide" if nodes & controller_linked else "median_group_too_wide"
        skipped.append({"nodes": sorted(nodes), "span_m": round(span(nodes), 2),
                        "added_controller_nodes": sorted(nodes - seeded), "reason": reason})
        inside = [pair for pair in layers[level + 1][0] if pair[0] in nodes and pair[1] in nodes]
        parts, part_seeded, part_merged = grouping(inside)
        if reason == "geometry_chain_too_wide" and level + 2 < len(layers):
            # Each cluster that fits is judged on its own; the nodes of the others and the nodes no cluster holds
            # keep the short edges among them.
            fitting = [part for part in parts if span(part) <= limit(part, part_seeded, part_merged, level + 1)]
            for part in sorted(fitting, key=lambda rows: sorted(rows)):
                judge(part, part_seeded, part_merged, level + 1)
            left = nodes - set().union(*fitting) if fitting else set(nodes)
            rest = [pair for pair in layers[level + 2][0] if pair[0] in left and pair[1] in left]
            rest_parts, rest_seeded, rest_merged = grouping(rest)
            for part in sorted(rest_parts, key=lambda rows: sorted(rows)):
                settle(part, rest_seeded, rest_merged, level + 2)
            return
        for part in sorted(parts, key=lambda rows: sorted(rows)):
            settle(part, part_seeded, part_merged, level + 1)

    groups, seeded, merged = grouping(layers[0][0])
    for nodes in sorted(groups, key=lambda rows: sorted(rows)):
        settle(nodes, seeded, merged, 0)
    left_out = _take_in_centre_signals(view, kept, centre_signals or {}, excluded | exits, span, span_m)
    if ABSORB_APPROACH_SPLITS:
        _absorb_approach_splits(view, kept, excluded | exits, span)
    return {"edge_m": edge_m, "controller_edge_m": controller_edge_m, "span_m": span_m,
            "linker_edge_count": len(plain) + len(wider), "controller_linker_edge_count": len(by_controller),
            "road_linker_edge_count": len(by_road),
            "median_linker_edge_count": len(by_median),
            "geometry_group_count": geometry_count, "geometry_groups_not_in_net": geometry_unknown,
            "centre_signals_left_out": left_out, "groups": kept, "skipped": skipped}


def _take_in_centre_signals(view: NetView, kept: list[dict[str, Any]], centre_signals: Mapping[str, Iterable[str]],
                            blocked: set[str], span: Any, span_m: float) -> list[dict[str, Any]]:
    """Take into a join that holds a whole stop-line centre the signals this centre took over from its own group.

    A signal of a joined controller belongs to the junction, and a group takes in every node of its controller. A
    stop-line centre demotes the signals of its approaches to plain nodes, so the join no longer saw them: whether
    one intersection became one junction then hung on the centre's cycle, because a centre above the cycle limit is
    taken apart and its signals stay in the group. This step leaves no join wider than ``span_m``; the approach splits
    are looked for after it, from the wider join and with their own limit. Returns the signals that stay outside the
    junction of their centre, with the reason.
    """
    left_out: list[dict[str, Any]] = []
    taken = {node_id for row in kept for node_id in row["nodes"]}
    for tl_id, signals in sorted(centre_signals.items()):
        centre = view.controller_nodes.get(tl_id, set())
        row = next((row for row in kept if centre and centre <= set(row["nodes"])), None)
        outside = {node_id for node_id in signals if node_id in view.junctions}
        if row is None:
            left_out.append({"tl": tl_id, "nodes": sorted(outside), "reason": "centre_not_joined"})
            continue
        outside -= set(row["nodes"])
        added = outside - taken - blocked
        width = span(set(row["nodes"]) | added)
        if added and width > span_m:
            left_out.append({"tl": tl_id, "nodes": sorted(added), "reason": "group_too_wide", "span_m": round(width, 2)})
        elif added:
            row.update(nodes=sorted({*row["nodes"], *added}), span_m=round(width, 2),
                       centre_signal_nodes=sorted({*row.get("centre_signal_nodes", ()), *added}))
            taken |= added
        if outside - added:
            left_out.append({"tl": tl_id, "nodes": sorted(outside - added), "reason": "excluded_or_in_another_join"})
    return left_out


def _absorb_approach_splits(view: NetView, kept: list[dict[str, Any]], excluded: set[str], span: Any) -> None:
    """Take into each join the nodes where one of its approaches splits into parallel edges, or its exits merge.

    A road often reaches a large junction as two parallel edges (the through lanes and a separately mapped turn
    lane) that part a few metres before it. netconvert pairs opposing approaches into one phase only when each is
    one edge; every further edge gets a phase of its own. A node whose vehicle edges all lead into the join, two or
    more of them and none longer than APPROACH_SPLIT_M, is that split: with it inside, the approach is one edge
    again. The same holds for a node that only the join feeds.
    """
    leaving: dict[str, list[tuple[str, float]]] = {}
    entering: dict[str, list[tuple[str, float]]] = {}
    for start, end, lengths, _, vehicle in view.edges.values():
        if vehicle and start != end and lengths:
            leaving.setdefault(start, []).append((end, max(lengths)))
            entering.setdefault(end, []).append((start, max(lengths)))
    taken = {node_id for row in kept for node_id in row["nodes"]}

    def splits_of(nodes: set[str]) -> set[str]:
        added: set[str] = set()
        # Every test below needs an edge between the node and the join, so only the join's neighbours are tried.
        before = {start for node_id in nodes for start, _ in entering.get(node_id, ())}
        after = {end for node_id in nodes for end, _ in leaving.get(node_id, ())}
        for links, neighbours in ((leaving, before), (entering, after)):
            for node_id in neighbours:
                edges = links[node_id]
                if node_id in taken or node_id in excluded or node_id in added or len(edges) < 2:
                    continue
                if all(other in nodes and length < APPROACH_SPLIT_M for other, length in edges):
                    added.add(node_id)
        # A node that only the join reaches and that an edge too short for a car links to it (a loop road that
        # leaves the junction and comes straight back) is inside the junction as well.
        for node_id in before | after:
            edges = leaving.get(node_id, []) + entering.get(node_id, [])
            if (node_id not in taken and node_id not in excluded and node_id not in added
                    and all(other in nodes for other, _ in edges)
                    and any(length < SPLIT_EDGE_M for _, length in edges)):
                added.add(node_id)
        return added if added and span(nodes | added) <= APPROACH_SPLIT_SPAN_M else set()

    for row in kept:
        nodes = set(row["nodes"])
        added = splits_of(nodes)
        if added:
            row.update(nodes=sorted(nodes | added), span_m=round(span(nodes | added), 2),
                       approach_split_nodes=sorted(added))
            taken |= added
    # A junction that is one node already (joined in an earlier round, or mapped as one) takes its splits too.
    for junction_id in sorted(view.junctions):
        neighbours = {other for other, _ in leaving.get(junction_id, [])} | {
            other for other, _ in entering.get(junction_id, [])}
        if junction_id in taken or junction_id in excluded or len(neighbours) < 3:
            continue
        added = splits_of({junction_id})
        if added:
            kept.append({"nodes": sorted({junction_id} | added), "span_m": round(span({junction_id} | added), 2),
                         "added_controller_nodes": [], "approach_split_nodes": sorted(added)})
            taken |= added | {junction_id}


def _says_to_cars(tags: Mapping[str, str]) -> str:
    """What a restriction of the map says to cars. One for them alone comes before the general one, and ``except`` takes them out of that."""
    own = tags.get("restriction:motorcar") or tags.get("restriction:motor_vehicle", "")
    spared = {"motorcar", "motor_vehicle"} & set(tags.get("except", "").replace(" ", "").split(";"))
    return own or ("" if spared else tags.get("restriction", ""))


def _restrictions(osm_file: Path) -> Iterator[tuple[dict[str, Any], dict[str, list[str]]]]:
    """Turn restriction relations for cars with one from way and one to way, each with its via members by kind. ``no_entry`` holds for
    several from ways and ``no_exit`` for several to ways: a row for each pair."""
    opener = gzip.open if str(osm_file).endswith(".gz") else open
    with opener(osm_file, "rb") as handle:
        for _, element in ET.iterparse(handle, events=("end",)):
            if element.tag == "relation":
                tags = {tag.get("k"): tag.get("v") for tag in element.findall("tag")}
                value = _says_to_cars(tags)
                several = {"no_entry": "from", "no_exit": "to"}.get(value)
                members = [(member.get("type"), member.get("ref"), member.get("role")) for member in element.findall("member")]
                ways = {role: [ref for kind, ref, member_role in members if kind == "way" and member_role == role]
                        for role in ("from", "to")}
                if tags.get("type") == "restriction" and value.split("_")[0] in {"no", "only"} \
                        and all(len(refs) == 1 or role == several for role, refs in ways.items()):
                    via = {kind: [ref for member_kind, ref, role in members if (member_kind, role) == (kind, "via")] for kind in ("node", "way")}
                    for start, end in itertools.product(ways["from"], ways["to"]):
                        yield {"id": element.get("id"), "restriction": value, "from": start, "to": end}, via
                element.clear()
            elif element.tag in {"node", "way"}:
                element.clear()


def map_lights(osm_file: Path) -> dict[str, str]:
    """The nodes of the map where cars wait for a light, with the direction of the way it is for (``forward``,
    ``backward`` or ``both``): signal nodes and foot crossings with a light."""
    lights = {}
    opener = gzip.open if str(osm_file).endswith(".gz") else open
    with opener(osm_file, "rb") as handle:
        for _, element in ET.iterparse(handle, events=("end",)):
            if element.tag == "node":
                tags = {tag.get("k"): tag.get("v") for tag in element.findall("tag")}
                lit = (tags.get("crossing:signals") == "yes"
                       or "traffic_signals" in (tags.get("crossing"), tags.get("traffic_signals")))
                if tags.get("highway") == "traffic_signals" or (tags.get("highway") == "crossing" and lit):
                    side = tags.get("traffic_signals:direction") or tags.get("direction")
                    lights[element.get("id")] = side if side in {"forward", "backward"} else "both"
            if element.tag in {"node", "way", "relation"}:
                element.clear()
    return lights


def leave_forks_out(view: NetView, groups: list[list[str]], joins: Iterable[Iterable[str]], osm_file: Path,
                    stay: Collection[str] = (), gone: Collection[str] = ()) -> list[dict[str, Any]]:
    """Take out of each group of nodes those where a road only parts, or gets more car lanes, before its stop lines; the
    lists are changed.

    The map draws a road before a junction as one way up to the place where its lanes part, and every branch has a stop
    line of its own behind it. Joined with the junction, the cars wait where the road parts, and the metres from there to
    the stop lines are lost for queueing. Where the road does not part but has a lane more from there on, the stop line
    loses this lane. The node is left out when

    - the first light on every branch that leads to the junction stands FORK_ROOM_M or more behind the last place where
      the road parts (``map_lights``, read from ``osm_file``), or SPLIT_EDGE_M behind the place where lanes begin. A branch
      that meets no light before another road comes in must not touch the group: a slip road that leaves the junction to
      its side;
    - no other road comes in at the node or on the branches before their lights, the cars do not wait for a light at the node
      or before it in the group, and the road does not begin in the group;
    - the rest of the group does not fall into two places where roads meet.

    With it go the nodes of the group on the branches before the lights and on the road before it. Lanes that pass beside
    the junction to a light of their own stay part of it, light and foot crossing (``_light_beside``).

    A free slip road goes out with both its ends, the place where it leaves and the one where it comes into an exit
    (``_slip_road``): its cars wait for no light, but for a gap at its end.

    ``view`` is the net before any join and ``joins`` are the joins that stand already. Nodes in ``stay`` are not looked at,
    and those in ``gone``, the slip roads of an earlier round, are taken out at once.
    Returns a row for every such node, with the reason when it stays in its group.
    """
    for nodes in groups:
        nodes[:] = [node for node in nodes if node not in gone]
    parting = {node: roads for nodes in groups for node in nodes if node not in stay and (roads := _roads_that_part(view, node))}
    merging = {node: roads for nodes in groups for node in nodes if node not in stay and (roads := _roads_that_merge(view, node))}
    lights = map_lights(osm_file) if parting or merging else {}
    joined = {node for nodes in joins for node in nodes}
    rows, slips = [], []
    for node, road in ((node, road) for node in sorted(merging) for road in merging[node]):
        home = next((nodes for nodes in groups if node in nodes), None)
        if home is not None and (slip := _slip_road(view, road, groups, joined, lights)):
            slips.append((slip, home))
            for nodes in groups if not slip["reason"] else ():
                nodes[:] = [name for name in nodes if name not in slip["nodes"]]
    for nodes in groups:
        found = []
        for node in sorted(parting.keys() & set(nodes)):
            forks = [fork for road in parting[node] if (fork := _fork(view, road, set(nodes), lights))] if node in nodes else []
            if not forks:
                continue
            fork = min(forks, key=lambda fork: bool(fork["reason"]))
            found.append(fork)
            if not fork["reason"]:
                nodes[:] = [name for name in nodes if name not in fork["nodes"]]
                for light in sorted(fork["lights"].keys() - set(nodes) - joined):
                    beside = _light_beside(view, light, nodes, groups)
                    nodes += beside
                    for other in groups:
                        if other is not nodes and beside and light in other:
                            other.clear()
        for fork in found:
            fork["join"] = cluster_id(nodes)
        rows += [fork for fork in found if not fork["reason"] or fork["node"] in nodes]  # not one that went with another
    return rows + [{**slip, "join": cluster_id(nodes)} for slip, nodes in slips]


def _light_beside(view: NetView, light: str, nodes: list[str], groups: Iterable[list[str]]) -> list[str]:
    """The light of lanes that pass beside a junction with the nodes it is joined with, stop line and foot crossing, when it
    is part of the junction: no farther than FORK_LIGHTS_M from it, and no place where roads meet."""
    beside = next((list(other) for other in groups if light in other), [light])
    near = min((math.dist(view.junctions[light][1:], view.junctions[node][1:]) for node in nodes), default=math.inf)
    return beside if near <= FORK_LIGHTS_M and all(len(_car_neighbours(view, node)) < 3 for node in beside) else []


def _leads_to(view: NetView, edge_id: str) -> set[str]:
    """The roads that cars take from the end of a road; a turn back is none."""
    return {onward for onward in view.passenger_links.get(edge_id, ()) if not _turns_back(view, edge_id, onward)}


def _others_come_in(view: NetView, edge_id: str) -> bool:
    """Whether cars from elsewhere drive over the end of a road, into the roads it leads to or across them. Those of the other
    direction do not: they go back to where the road comes from."""
    return any(not _turns_back(view, edge_id, onward) for other in view.incoming[view.edges[edge_id][1]] if other != edge_id
               for onward in _leads_to(view, other))


def _roads_that_part(view: NetView, node: str) -> list[str]:
    """The roads that part at a node, or get more car lanes there, where nothing else happens to their cars. It can be both directions of one."""
    def parts(road: str) -> bool:
        onward = _leads_to(view, road)
        return len(onward) > 1 or any(len(view.car_lanes[other]) > len(view.car_lanes[road]) for other in onward)

    return sorted(road for road in view.incoming.get(node, ()) if parts(road) and not _others_come_in(view, road))


def _fork(view: NetView, road: str, group: set[str], lights: Mapping[str, str]) -> dict[str, Any] | None:
    """What lies behind the end of a road that parts, and why its node stays in the group; None when no light of the group
    lies there."""
    onward = sorted(_leads_to(view, road))
    ends = [end for branch in onward for end in _first_lights(view, branch, lights)]
    if not any(light in group for light, _, _ in ends):
        return None
    out = {view.edges[road][1]} | {node for light, _, passed in ends if light for node in passed} & group
    room = FORK_ROOM_M if len(ends) > 1 else SPLIT_EDGE_M
    if reason := _before_the_place(view, road, group, out, lights):
        pass
    elif any(light and metres < room for light, metres, _ in ends):
        reason = "a light is too near"
    elif any(not light and group & set(passed) for light, _, passed in ends):
        reason = "a branch leads into the junction without a light of its own"
    elif _falls_apart(view, group - out):
        reason = "the rest would fall apart"
    return {"node": view.edges[road][1], "nodes": sorted(out), "road": road, "reason": reason,
            "car_lanes": [len(view.car_lanes[road]), sum(len(view.car_lanes[branch]) for branch in onward)],
            "lights": {light: round(metres, 1) for light, metres, _ in ends if light}}


def _before_the_place(view: NetView, road: str, group: set[str], out: set[str], lights: Mapping[str, str]) -> str:
    """Why a place cannot be left out for the road that leads to it, or "". ``out`` takes up the nodes of the group on this road."""
    before, lit = road, _stops_cars(view, road, lights)
    while view.edges[before][0] in group - out and len(into := [
            other for other in view.incoming.get(view.edges[before][0], ()) if _leads_to(view, other) == {before}]) == 1:
        out.add(view.edges[before][0])
        before = into[0]
        lit = lit or _stops_cars(view, before, lights)
    return "its road has a light before" if lit else "its road begins in the junction" if view.edges[before][0] in group else ""


def _roads_that_merge(view: NetView, node: str) -> list[str]:
    """The roads that come into another one at a node where nothing else happens: the cars of both go on along one road, and
    those of its other direction come past on the far side."""
    found = []
    for road in sorted(view.incoming.get(node, ())):
        onward = _leads_to(view, road)
        others = [other for other in view.incoming[node] if other != road and _leads_to(view, other)]
        beside = [other for other in others if _leads_to(view, other) == onward]
        if len(onward) == len(beside) == 1 and all(
                view.edges[other][0] == view.edges[next(iter(onward))][1] and not _same_side(view, road, other, next(iter(onward)))
                for other in others if other not in beside):
            found.append(road)
    return found


def _same_side(view: NetView, road: str, oncoming: str, onward: str) -> bool:
    """Whether a road comes into ``onward`` from the side on which its other direction drives, and crosses that."""
    course, (x, y) = math.radians(_course(view, onward, forward=True)), view.lines[onward][0]
    left = [math.cos(course) * (v - y) - math.sin(course) * (u - x) > 0.0 for u, v in (view.lines[road][0], view.lines[oncoming][-1])]
    return left[0] == left[1]


def _slip_road(view: NetView, last: str, groups: Iterable[list[str]], joined: Collection[str],
               lights: Mapping[str, str]) -> dict[str, Any] | None:
    """A free slip road that comes into an exit of a junction with the road ``last``, and why it stays in its groups. None if it is none.

    Free: no light in the SLIP_BEFORE_M before the place where it leaves a road, none on it, and the junction's light within
    SLIP_AHEAD_M on the other way; and it comes into an exit as near to the junction. The place where it leaves and the one where it comes in go out together: at the end of a slip
    road that only begins outside cars would wait for the light. So it stays as a whole where a road that is left would be
    too short: itself, the one to the light, or the exit between the junction and its end. SLIP_ROOM_M is the least. A one-way
    exit needs FORK_ROOM_M: where the road behind it is full, two cars stand on it and not in the junction. Where cars also come
    the other way, to a stop line, the car network gives both directions that room (``car_network.room``).
    """
    pieces, slip_m, before = _back_to_a_place(view, last, lights)
    road = next((road for road in before if _parts_before_a_light(view, road, pieces[-1], lights)), "")
    if not road or _stops_cars(view, last, lights):
        return None
    place, merge = view.edges[pieces[-1]][0], view.edges[last][1]
    (exit_road,) = onward = _leads_to(view, last)
    behind, exit_m, _ = _back_to_a_place(
        view, next(other for other in view.incoming[merge] if other != last and _leads_to(view, other) == onward), lights)
    back = [_on_to_a_place(view, way, lights) for other in view.incoming[merge] if _leads_to(view, other) != onward
            for way in sorted(_leads_to(view, other))]
    ahead = [_on_to_a_place(view, branch, lights) for branch in sorted(_leads_to(view, road) - {pieces[-1]})]
    exit_least, exit_m = SLIP_ROOM_M if back else FORK_ROOM_M, min([exit_m, *(metres for _, metres in back)])
    if slip_m > SLIP_M or exit_m > SLIP_AHEAD_M:
        return None

    out = {merge, *(view.edges[piece][0] for piece in (*pieces[:-1], *behind[:-1])),
           *(view.edges[piece][1] for roads, _ in back for piece in roads[:-1])}
    mine = [set(nodes) for nodes in groups if {place, *out} & set(nodes)]
    group = set().union(*mine)
    reason = "it leaves in another junction" if place in joined else ""
    if place in group:
        out |= {place, *(view.edges[piece][1] for roads, _ in ahead for piece in roads[:-1])}
        reason = _before_the_place(view, road, group, out, lights)
    if reason:
        pass
    elif _ground_between(view, pieces, [[*roads, *reversed(behind)] for roads, _ in ahead]) < SLIP_GROUND_M:
        reason = "no ground lies beside it: it is a lane"
    elif slip_m < SLIP_ROOM_M or (place in group and any(metres < SLIP_ROOM_M for _, metres in ahead)):
        reason = "it leaves too near to the junction"
    elif exit_m < exit_least:
        reason = "it comes in too near to the junction"
    elif any(view.edges[piece][1] in group for piece in _on_to_a_place(view, exit_road, lights)[0]):
        reason = "the road that it comes into leads back into the junction"
    elif any(_falls_apart(view, nodes - out) for nodes in mine):
        reason = "the rest would fall apart"
    return {"node": merge, "from": place, "nodes": sorted(out & group), "road": pieces[-1], "reason": reason,
            "slip_road_m": round(slip_m, 1), "exit_m": round(exit_m, 1),
            "lights": {light: round(metres, 1) for roads, _ in ahead for light, metres, _ in _first_lights(view, roads[0], lights, SLIP_AHEAD_M) if light}}


def _parts_before_a_light(view: NetView, road: str, slip_road: str, lights: Mapping[str, str]) -> bool:
    """Whether a slip road leaves a road before the light of a junction, and nothing else happens there: one other road at most
    comes in, the other direction, whose cars may turn onto the slip road, too."""
    others = _leads_to(view, road) - {slip_road}
    oncoming = {view.edges[branch][1] for branch in others}
    others_in = [other for other in view.incoming[view.edges[road][1]] if other != road and _leads_to(view, other)]
    return (len(others_in) < 2 and any(light and metres <= SLIP_AHEAD_M for branch in others for light, metres, _ in _first_lights(view, branch, lights, SLIP_AHEAD_M))
            and not _light_before(view, road, lights)
            and all(view.edges[other][0] in oncoming or all(_turns_back(view, road, way) for way in _leads_to(view, other))
                    for other in others_in))


def _ground_between(view: NetView, slip_road: list[str], corners: list[list[str]]) -> float:
    """The ground between a slip road and the ways round the corner where they are farthest apart, in metres: from lane to lane,
    less the width of one. From the stop line to the exit the way is straight, as a car turns: a lane drawn round the corner has
    no ground beside it."""
    def line(pieces: list[str], side: int) -> shapely.LineString:
        return shapely.LineString([point for piece in pieces for point in view.sides[piece][side]])

    ways = shapely.union_all([line(corner, side) for corner in corners for side in (0, 1)])
    return min(max(ways.distance(shapely.Point(point)) for point in line(slip_road[::-1], side).segmentize(1.0).coords)
               for side in (0, 1)) - DEFAULT_LANE_WIDTH_M


def _metres(view: NetView, pieces: Iterable[str]) -> float:
    return sum(math.dist(*(view.junctions[node][1:] for node in view.edges[piece][:2])) for piece in pieces)


def _back_to_a_place(view: NetView, road: str, lights: Mapping[str, str]) -> tuple[list[str], float, list[str]]:
    """A road back to where roads meet or its cars pass a light: its pieces, its metres, and the roads that lead into it there."""
    pieces = [road]
    while True:
        start = view.edges[pieces[-1]][0]
        before = [other for other in view.incoming.get(start, ()) if pieces[-1] in _leads_to(view, other)]
        if len(before) != 1 or before[0] in pieces or len(_car_neighbours(view, start)) > 2 or _stops_cars(view, before[0], lights):
            return pieces, _metres(view, pieces), before
        pieces += before


def _on_to_a_place(view: NetView, road: str, lights: Mapping[str, str]) -> tuple[list[str], float]:
    """A road on to where roads meet or its cars have a light: its pieces and its metres."""
    pieces = [road]
    while (len(_car_neighbours(view, view.edges[pieces[-1]][1])) < 3 and not _stops_cars(view, pieces[-1], lights)
           and len(onward := _leads_to(view, pieces[-1])) == 1 and not onward & set(pieces)):
        pieces += onward
    return pieces, _metres(view, pieces)


def _light_before(view: NetView, road: str, lights: Mapping[str, str]) -> bool:
    """Whether cars have passed a light in the last SLIP_BEFORE_M of a road, looked at along the road that runs straightest into it."""
    metres = 0.0
    while metres <= SLIP_BEFORE_M:
        if _stops_cars(view, road, lights):
            return True
        metres += _metres(view, [road])
        before = [other for other in view.incoming.get(view.edges[road][0], ()) if road in _leads_to(view, other)]
        if not before:
            return False
        way = _course(view, road, forward=True)
        road = max(before, key=lambda other: abs((way - _course(view, other, forward=False) + 180.0) % 360.0 - 180.0))
    return False


def _stops_cars(view: NetView, edge_id: str, lights: Mapping[str, str]) -> bool:
    """Whether the map has a light at the end of a road for the cars that come on it."""
    return lights.get(view.edges[edge_id][1]) in {"both", "backward" if edge_id.startswith("-") else "forward"}


def _first_lights(view: NetView, branch: str, lights: Mapping[str, str],
                  most_m: float = SPLIT_SPAN_M) -> Iterator[tuple[str, float, list[str]]]:
    """The first light on every way that a branch leads on to, its metres behind the last place where the road parts, and
    the nodes before it. Without a light ("") the way ends where another road comes in, at its end or after ``most_m``."""
    todo: list[tuple[str, float, list[str]]] = [(branch, 0.0, [])]
    while todo:
        road, metres, passed = todo.pop()
        start, node = view.edges[road][:2]
        metres += math.dist(view.junctions[start][1:], view.junctions[node][1:])
        onward = _leads_to(view, road)
        if _stops_cars(view, road, lights):
            yield node, metres, passed
        elif not onward or node in passed or _others_come_in(view, road) or metres > most_m:
            yield "", metres, [*passed, node]
        else:
            todo += [(other, metres if len(onward) == 1 else 0.0, [*passed, node]) for other in sorted(onward)]


def _car_neighbours(view: NetView, node: str) -> set[str]:
    ends = [view.edges[edge_id] for edge_id in (*view.incoming.get(node, ()), *view.outgoing.get(node, ()))]
    return {end for start, stop, _, passenger, _ in ends if passenger for end in (start, stop)} - {node}


def _falls_apart(view: NetView, nodes: set[str]) -> bool:
    """Whether the nodes lie in pieces of which two or more hold a place where roads meet."""
    left, places = set(nodes), 0
    while left:
        todo = [left.pop()]
        meet = False
        while todo:
            node = todo.pop()
            meet |= len(_car_neighbours(view, node)) > 2
            ends = (view.edges[edge_id][:2] for edge_id in (*view.incoming.get(node, ()), *view.outgoing.get(node, ())))
            beside = {end for pair in ends for end in pair} & left
            todo += beside
            left -= beside
        places += meet
    return places > 1


def osm_turn_restrictions(osm_file: Path) -> list[dict[str, Any]]:
    """Turn restriction relations with one from way, one via node and one to way."""
    return [{**row, "via": via["node"][0]} for row, via in _restrictions(osm_file) if len(via["node"]) == 1]


def osm_restrictions_over_ways(osm_file: Path) -> list[dict[str, Any]]:
    """Turn restriction relations that name the ways between the from way and the to way (``over``) in place of a node.
    netconvert 1.27.1 does not read them, so its networks have ways that they forbid."""
    return [{**row, "over": set(via["way"])} for row, via in _restrictions(osm_file) if via["way"]]


_STRAIGHT_ARROWS = frozenset({"through", "merge_to_left", "merge_to_right"})


def _painted_turn_arrows(osm_file: Path) -> tuple[set[str], dict[str, bool]]:
    """Ways with a ``reverse`` arrow, and for every way with ``turn:lanes`` whether every lane is painted straight-on only."""
    from .osm_lanes import lane_arrows

    reverse_roads: set[str] = set()
    straight_only: dict[str, bool] = {}
    opener = gzip.open if str(osm_file).endswith(".gz") else open
    with opener(osm_file, "rb") as handle:
        for _, element in ET.iterparse(handle, events=("end",)):
            if element.tag == "way":
                tags = {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag")}
                way_id = element.get("id", "")
                for side in ("", "-"):
                    arrows = lane_arrows(tags, side == "-")
                    if arrows:
                        if any("reverse" in lane for lane in arrows):
                            reverse_roads.add(side + way_id)
                        straight_only[side + way_id] = all(lane and set(lane) <= _STRAIGHT_ARROWS for lane in arrows)
            if element.tag in {"node", "way", "relation"}:
                element.clear()
    return reverse_roads, straight_only


def roads_painted_to_turn_back(osm_file: Path) -> set[str]:
    """The ways of the map with a lane whose arrow leads back (``reverse``), with "-" where that is against the way."""
    return _painted_turn_arrows(osm_file)[0]


def _way(edge_id: str) -> str:
    match = _WAY_ID.match(edge_id)
    return match.group(1) if match else edge_id


def _driven_way(edge_id: str) -> str:
    """The way of the map that an edge is a piece of, with "-" where cars drive against it."""
    return ("-" if edge_id.startswith("-") else "") + _way(edge_id)


def restriction_changes(
    base: NetView, joined: NetView, groups: Iterable[Iterable[str]], restrictions: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """OSM turn restrictions whose via node was joined and that the joined junction no longer keeps.

    In the base net, each entry edge of a group reaches a set of exits through the group's inner edges; the joined
    junction connects the entry to its exits directly. A ``no_*`` restriction breaks when the joined junction adds
    an exit on the to way, an ``only_*`` restriction when it adds an exit off the to way or drops one on it.
    ``links`` lists the entry and exit edges of the turns a row newly allows; removing those connections restores
    the restriction, so it stays empty when the row also lost its mandatory turn.
    """
    member = {node_id: frozenset(nodes) for nodes in map(frozenset, groups) for node_id in nodes}
    reach: dict[frozenset[str], dict[str, tuple[set[str], set[str]]]] = {}

    def group_reach(nodes: frozenset[str]) -> dict[str, tuple[set[str], set[str]]]:
        if nodes not in reach:
            out = {}
            entries = [edge_id for node_id in nodes for edge_id in base.incoming.get(node_id, ())
                       if base.edges[edge_id][0] not in nodes and base.edges[edge_id][3]]
            for entry in entries:
                stack, seen, exits = [entry], {entry}, set()
                while stack:
                    for following in base.passenger_links.get(stack.pop(), ()):
                        start, end = base.edges[following][:2]
                        if start in nodes and end in nodes:
                            if following not in seen:
                                seen.add(following)
                                stack.append(following)
                        elif start in nodes:
                            exits.add(following)
                out[entry] = (seen, exits)
            reach[nodes] = out
        return reach[nodes]

    def exits_from(edge_id: str, nodes: frozenset[str]) -> set[str]:
        if base.edges[edge_id][1] not in nodes:
            return {edge_id}
        stack, seen, exits = [edge_id], {edge_id}, set()
        while stack:
            for following in base.passenger_links.get(stack.pop(), ()):
                if base.edges[following][1] in nodes:
                    if following not in seen:
                        seen.add(following)
                        stack.append(following)
                else:
                    exits.add(following)
        return exits

    changes = []
    for row in restrictions:
        nodes = member.get(row["via"])
        if nodes is None:
            continue
        from_edges = [edge_id for edge_id in base.incoming.get(row["via"], ()) if _way(edge_id) == row["from"]]
        to_edges = [edge_id for edge_id in base.outgoing.get(row["via"], ()) if _way(edge_id) == row["to"]]
        if not from_edges or not to_edges:
            continue
        entries = [entry for entry, (seen, _) in group_reach(nodes).items() if seen & set(from_edges)]
        entries = [entry for entry in entries if _way(entry) == row["from"]] or entries
        to_exits = set().union(*(exits_from(edge_id, nodes) for edge_id in to_edges))
        to_exits = {edge_id for edge_id in to_exits if _way(edge_id) == row["to"]} or to_exits
        status, links, lost = None, set(), False
        ban = row["restriction"].startswith("no_")
        for entry in entries:
            before = group_reach(nodes)[entry][1]
            after = joined.passenger_links.get(entry, set())
            opened = ((after & to_exits) if ban else (after - to_exits)) - before
            if opened:
                status = "newly_allowed"
                links.update((entry, exit_edge) for exit_edge in opened)
            if not ban and (to_exits & before) - after:
                lost = True
                status = status or "mandatory_turn_lost"
        if status:
            changes.append({**row, "status": status, "group": sorted(nodes),
                            "links": [] if lost else [list(link) for link in sorted(links)]})
    return changes


def lost_ways(base: NetView, joined: NetView, groups: Iterable[Iterable[str]],
              restrictions: Iterable[Mapping[str, Any]], osm_file: Path) -> LostWays:
    """The ways of cars that a join took away: by joined junction, the road a car comes from and the road it no longer
    gets to, with the links that led there.

    netconvert guesses the lane links of a joined junction anew, and a way can go missing that nobody forbids: straight
    on over an offset of a few metres, or a turn that only the cycle lane keeps. Lists of turns do not show it: from
    road to road that way is still there. ``restrictions`` are those of the map at its nodes; those over ways are read
    from ``osm_file`` once a way is missing.

    netconvert makes no way back at a junction, and most of those before a join are an accident of its pieces. One is a
    way like any other where the map has a road for it (``_made_for_turning_back``) or an arrow (``roads_painted_to_turn_back``).
    """
    lost: LostWays = {}
    bans: list[Mapping[str, Any]] | None = None
    painted: set[str] = set()
    straight_only: dict[str, bool] = {}
    for nodes in map(frozenset, groups):
        cluster = cluster_id(nodes)
        for way, links in _missing_ways(base, joined, nodes) if cluster in joined.junctions else ():
            if bans is None:
                bans = [*restrictions, *osm_restrictions_over_ways(osm_file)]
                painted, straight_only = _painted_turn_arrows(osm_file)
            if _turns_back(base, way[0], way[-1]) and painted.isdisjoint(map(_driven_way, way[:-1])) and not any(
                    _made_for_turning_back(base, road) and not _painted_straight_before(way[:index], straight_only)
                    for index, road in enumerate(way)):
                continue
            if not any(_forbids(row, base, way) for row in bans):
                lost.setdefault(cluster, {}).setdefault((way[0], way[-1]), set()).update(links)
    return lost


def _painted_straight_before(way: tuple[str, ...], straight_only: Mapping[str, bool]) -> bool:
    """Whether the last painted piece along ``way`` before a link road paints every lane straight-on only."""
    for road in reversed(way):
        driven = _driven_way(road)
        if driven in straight_only:
            return straight_only[driven]
    return False


def _missing_ways(base: NetView, joined: NetView,
                  nodes: frozenset[str]) -> Iterator[tuple[tuple[str, ...], set[tuple[int, int]]]]:
    """The ways of cars through a group of nodes (``_ways_of_cars``) that the joined junction does not have.

    Asked for the lanes of a road that a car can change between, not for the road: when a bus lane parts its car lanes,
    each side needs a link of its own, for a car that came in on the other side would stand there for good.
    """
    entries = [edge_id for node_id in nodes for edge_id in base.incoming.get(node_id, ())
               if edge_id in base.car_lanes and base.edges[edge_id][0] not in nodes]
    for entry in entries:
        for lanes in set(base.car_lanes[entry].values()):
            kept = {to_edge for lane, to_edge, _ in joined.car_links.get(entry, ()) if lane in lanes}
            for way, links in _ways_of_cars(base, entry, lanes, nodes):
                if way[-1] not in kept:
                    yield way, links


def _ways_of_cars(view: NetView, entry: str, lanes: frozenset[int],
                  nodes: frozenset[str]) -> Iterator[tuple[tuple[str, ...], set[tuple[int, int]]]]:
    """The ways from some lanes of ``entry`` over the pieces between ``nodes`` to the roads that leave them: the edges
    in a row, and which lanes of the first lead to which of the last with the fewest lane changes on the pieces.

    No way passes a node twice: a turn that is forbidden at one node is not made legal by driving on to the next one
    and back.
    """
    todo = [((entry,), {(lane, lane): 0 for lane in lanes})]  # the way so far; first lane, lane now: lane changes
    while todo:
        way, here = todo.pop()
        onward: dict[str, dict[tuple[int, int], int]] = {}
        for lane, to_edge, to_lane in view.car_links.get(way[-1], ()):
            inside = view.edges[to_edge][1] in nodes
            for (first, at), changes in here.items():
                for beside in (view.car_lanes[to_edge][to_lane] if inside else (to_lane,)) if at == lane else ():
                    there, count = onward.setdefault(to_edge, {}), changes + abs(beside - to_lane)
                    there[first, beside] = min(count, there.get((first, beside), count))
        for to_edge, there in onward.items():
            if view.edges[to_edge][1] not in nodes:
                yield (*way, to_edge), {link for link, changes in there.items() if changes == min(there.values())}
            elif all(view.edges[to_edge][1] != view.edges[passed][1] for passed in way):
                todo.append(((*way, to_edge), there))


def _turns_back(view: NetView, entry: str, exit_edge: str) -> bool:
    """Whether a road leads back to where a car came from: to the same node, or in the direction it came from."""
    apart = _course(view, exit_edge, forward=True) - _course(view, entry, forward=False)
    return (view.edges[exit_edge][1] == view.edges[entry][0]
            or abs((apart + 180.0) % 360.0 - 180.0) < 180.0 - TURN_BACK_DEG)


def _made_for_turning_back(view: NetView, road: str) -> bool:
    """Whether a road is a link road of the map (``*_link``) that serves nothing else: whoever drives onto it turns back by
    it, wherever it leads. A link for a turn to the left that a car could also leave for the way back is none."""
    def feeders(piece: str) -> set[str]:
        return {other for other in view.incoming.get(view.edges[piece][0], ()) if piece in view.passenger_links.get(other, ())}

    ends = []
    for step in (feeders, lambda piece: view.passenger_links.get(piece, set())):
        pieces, beyond = {road}, step(road)
        while len(beyond) == 1 and _way(*beyond) == _way(road) and not beyond <= pieces:
            pieces |= beyond
            beyond = step(*beyond)
        ends.append(beyond)
    return road in view.link_roads and all(ends) and all(_turns_back(view, *turn) for turn in itertools.product(*ends))


def _course(view: NetView, edge_id: str, *, forward: bool) -> float:
    """Where a road leads from its start, or from its end back to where cars come from, in degrees: to its point
    TURN_BACK_LOOK_M away. A path that crosses a road cuts it, so a short piece is followed while there is one way on."""
    step = 1 if forward else -1
    line = shapely.LineString(view.lines[edge_id][::step])
    while line.length < TURN_BACK_LOOK_M:
        onward = (sorted(view.passenger_links.get(edge_id, ())) if forward else
                  [other for other in view.incoming.get(view.edges[edge_id][0], ())
                   if edge_id in view.passenger_links.get(other, ())])
        if len(onward) != 1:
            break
        edge_id = onward[0]
        line = shapely.LineString([*line.coords, *view.lines[edge_id][::step]])
    (x, y), (u, v) = line.coords[0], line.interpolate(TURN_BACK_LOOK_M).coords[0]
    return math.degrees(math.atan2(v - y, u - x))


def _forbids(row: Mapping[str, Any], view: NetView, way: tuple[str, ...]) -> bool:
    """Whether a restriction forbids these edges in a row. The links of a net do not tell it for sure: beside a
    restriction with an exception netconvert leaves a lane open to cars, and it does not read one over ways."""
    only = row["restriction"].startswith("only_")
    if "over" not in row:
        return any(_way(edge_id) == row["from"] and view.edges[edge_id][1] == row["via"]
                   and (_way(following) == row["to"]) != only for edge_id, following in itertools.pairwise(way))
    names = [name for name, _ in itertools.groupby(map(_way, way))]
    return any(name == row["from"] and set(names[at + 1:to]) == row["over"] and (names[to] == row["to"]) != only
               for at, name in enumerate(names) if (to := at + 1 + len(row["over"])) < len(names))
