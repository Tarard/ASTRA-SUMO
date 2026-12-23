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
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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
# None leaves pockets alone.
POCKET_EDGE_M: float | None = 1.0
# A junction without a signal that lies inside a signalised intersection: every car road into it comes from the stop lines
# of one signalised junction over at most INSIDE_SIGNAL_ARRIVE_M, and a way on comes back to that junction within
# INSIDE_SIGNAL_RETURN_M. The signal then does not know the conflict it causes there: at Kennedybruecke in Hamburg one
# stream had 78 of 90 s of green up to such a merge and the right of way in it, and the other starved behind it (97 of 490
# vehicles an hour). The junction is joined to the signal, and where a neighbour makes the group too wide, without it.
# Both lengths were chosen with this case in view (9.9 m and 10.2 m there). Among 18 built networks only Hamburg has such
# places. A merge whose way on leaves the intersection is no such place: joining one unsignalised approach to a signal
# centre took Hanover from 99.9 to 88.5 % arrived (2026-12-11).
# Stop lines, foot crossings and small merges around a signalised junction are part of it: a node belongs to the junction
# when no car passes it without coming from or going into the junction, over at most AROUND_SIGNAL_M (summed over the pieces).
# As signals of their own they stop a car twice, each with its own program. Limits from 60 junctions in Hamburg that AI
# agents joined from aerial photos (36 of them found whole, 15 with the rules above) and from the hand-made networks of the
# exam: of the new groups that can be judged there, 90 are one junction or one signal and 6 are more (10 m: 66 and 5, 20 m: 99 and 10). A
# joined junction may be AROUND_SIGNAL_SPAN_M wide; at 75 m four of the 36 fall away.
AROUND_SIGNAL_M = 15.0
AROUND_SIGNAL_SPAN_M = 85.0
INSIDE_SIGNAL_ARRIVE_M = 10.0
INSIDE_SIGNAL_RETURN_M = 16.0
# SUMO does not load a net with a junction of more links than this ("Junction logic ... is larger than allowed").
JUNCTION_LINK_LIMIT = 256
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
    incoming: dict[str, list[str]] = field(default_factory=dict)
    outgoing: dict[str, list[str]] = field(default_factory=dict)
    roundabouts: list[frozenset[str]] = field(default_factory=list)  # the junctions of each roundabout ring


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


def read_net(net_file: Path) -> NetView:
    from .network.network_layers import VEHICLE_LAYER_CLASSES
    from .osm_access import _permission_set

    vehicle_classes = frozenset(VEHICLE_LAYER_CLASSES)
    view = NetView()
    lane_classes: dict[str, frozenset[str]] = {}
    link_states: dict[str, set[str]] = {}
    for element in _elements(Path(net_file)):
        if element.tag == "edge" and not element.get("function"):
            lengths, passenger, vehicle = [], False, False
            for lane in element.findall("lane"):
                attributes = lane.attrib if "allow" in lane.attrib or "disallow" in lane.attrib else element.attrib
                classes = frozenset(_permission_set(attributes))
                lane_classes[lane.get("id")] = classes
                lengths.append(float(lane.get("length", "0")))
                passenger |= "passenger" in classes
                vehicle |= bool(classes & vehicle_classes)
            view.edges[element.get("id")] = (element.get("from"), element.get("to"), lengths, passenger, vehicle)
            road = (element.get("type") or "").split("|")[0].removeprefix("highway.")
            if road == "service" or road in _PUBLIC_ROAD_CLASSES:
                view.road_edges.add(element.get("id"))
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
    """The nodes of ``view`` whose every edge runs to or from ``junction``, with an edge each way and one of them
    shorter than ``edge_m`` on every lane (see POCKET_EDGE_M). Only nodes that vehicles reach count: nobody stops inside
    the junction for the end of a footway or a cycle path."""
    neighbours = {view.edges[edge_id][1] for edge_id in view.outgoing.get(junction, ())}         | {view.edges[edge_id][0] for edge_id in view.incoming.get(junction, ())}
    found = set()
    for node_id in neighbours - {junction}:
        incoming, outgoing = view.incoming.get(node_id, []), view.outgoing.get(node_id, [])
        if (all(view.edges[edge_id][0] == junction for edge_id in incoming)
                and all(view.edges[edge_id][1] == junction for edge_id in outgoing)):
            incoming, outgoing = ([edge_id for edge_id in edges if view.edges[edge_id][4]] for edges in (incoming, outgoing))
            if incoming and outgoing and any(max(view.edges[edge_id][2], default=0.0) < edge_m for edge_id in incoming + outgoing):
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


def _signalised(view: NetView, node_id: str) -> bool:
    return view.junctions.get(node_id, ("",))[0].startswith("traffic_light")


def _signals_before(view: NetView) -> Callable[[str, float], tuple[set[str | None], set[str]]]:
    """A function of a car edge and a length: the signalised junctions its cars come from within that length (None: from
    elsewhere), and the nodes on the way."""
    before: dict[str, set[str]] = {}  # car edge: the car edges that lead into it
    for edge_id, onward in view.passenger_links.items():
        for to_edge in onward:
            if view.edges[to_edge][1] != view.edges[edge_id][0]:  # a turn back is no way
                before.setdefault(to_edge, set()).add(edge_id)

    def origins(edge_id: str, rest_m: float, seen: frozenset[str] = frozenset()) -> tuple[set[str | None], set[str]]:
        start, rest_m = view.edges[edge_id][0], rest_m - max(view.edges[edge_id][2], default=math.inf)
        if rest_m < 0 or edge_id in seen or not before.get(edge_id):
            return {None}, set()
        if _signalised(view, start):
            return {start}, set()
        found, between = set(), {start}
        for earlier in before[edge_id]:
            more, nodes = origins(earlier, rest_m, seen | {edge_id})
            found |= more
            between |= nodes
        return found, between

    return origins


def junctions_inside_a_signal(view: NetView, apart: Collection[str] = ()) -> list[set[str]]:
    """The signalised junctions with the junctions without a signal that lie inside their intersection (see
    INSIDE_SIGNAL_ARRIVE_M) and the nodes between the two. A node in ``apart`` is part of none."""
    origins = _signals_before(view)

    def signalised(node_id: str) -> bool:
        return _signalised(view, node_id)

    def length(edge_id: str) -> float:
        return max(view.edges[edge_id][2], default=math.inf)

    def returns(edge_id: str, signal: str, rest_m: float, seen: frozenset[str]) -> bool:
        rest_m -= length(edge_id)
        if rest_m < 0 or edge_id in seen:
            return False
        return view.edges[edge_id][1] == signal or not signalised(view.edges[edge_id][1]) and any(
            returns(onward, signal, rest_m, seen | {edge_id}) for onward in view.passenger_links.get(edge_id, ()))

    groups: dict[str, set[str]] = {}
    for node_id in sorted(view.junctions):
        arriving = [edge_id for edge_id in view.incoming.get(node_id, ()) if edge_id in view.passenger_links]
        if signalised(node_id) or len(arriving) < 2:
            continue
        ways = [origins(edge_id, INSIDE_SIGNAL_ARRIVE_M) for edge_id in arriving]
        signals = set().union(*(found for found, _ in ways))
        if len(signals) != 1 or None in signals:
            continue
        signal = signals.pop()
        nodes = {node_id, signal}.union(*(between for _, between in ways))
        leaving = set().union(*(view.passenger_links[edge_id] for edge_id in arriving))
        if not nodes & set(apart) and any(returns(edge_id, signal, INSIDE_SIGNAL_RETURN_M, frozenset()) for edge_id in leaving):
            groups.setdefault(signal, set()).update(nodes)
    return [nodes for _, nodes in sorted(groups.items())]


def junctions_around_signals(view: NetView, positions: Mapping[str, Collection[tuple[float, float]]] | None = None, *,
                             reach_m: float = AROUND_SIGNAL_M, span_m: float = AROUND_SIGNAL_SPAN_M,
                             apart: Collection[str] = ()) -> list[list[str]]:
    """The signalised junctions of ``view`` with the signals around them that belong to them (see AROUND_SIGNAL_M) and the
    nodes between, as node lists. ``positions`` gives the places of the original nodes of a junction joined earlier; a group
    takes its nearest signals first and stays within ``span_m``. The larger junction takes first, and a signalised junction with
    more than three arms and streams of its own is not taken by a smaller one. A node in ``apart`` is part of none.

    A controller that signals several nodes is taken whole or not at all: a join never splits one. A node whose every road for
    vehicles comes from and leads to the group is taken in as well (a bus lane that crosses a cycle path inside the junction).
    So are the nodes on a car way that leaves
    the group and comes straight back into it. Signals with a road under SPLIT_EDGE_M between them are one signal, whoever passes the second one. A junction that is wider than ``span_m``
    already takes what does not make it wider still.

    A junction without a signal is such a centre as well when every car road into it comes from a signal within ``reach_m``, from
    two or more of them: the stop lines stand around it, and it is their junction.
    """
    edges = view.edges
    incoming: dict[str, list[str]] = {}
    outgoing: dict[str, list[str]] = {}
    for edge_id, (start, end, _, car, _) in edges.items():
        if car:
            incoming.setdefault(end, []).append(edge_id)
            outgoing.setdefault(start, []).append(edge_id)
    ways: dict[str, list[tuple[str, str]]] = {}  # node: the car ways through it, a turn back left out
    for edge_id, onward in view.passenger_links.items():
        ways.setdefault(edges[edge_id][1], []).extend(
            (edge_id, to_edge) for to_edge in onward if edges[to_edge][1] != edges[edge_id][0])

    def signalised(node_id: str) -> bool:
        return _signalised(view, node_id)

    def own_streams(node_id: str) -> bool:
        """Whether streams part or meet at a node: cars do more than drive straight through."""
        starts, ends = ([way[side] for way in ways[node_id]] for side in (0, 1))
        return len(set(starts)) < len(starts) or len(set(ends)) < len(ends)

    def arms(node_id: str) -> int:
        return len({edges[edge_id][0] for edge_id in incoming.get(node_id, ())} | {edges[edge_id][1] for edge_id in outgoing.get(node_id, ())})

    def beside(node_id: str) -> Iterator[tuple[str, float]]:
        for edge_id in incoming.get(node_id, ()):
            yield edges[edge_id][0], max(edges[edge_id][2], default=math.inf)
        for edge_id in outgoing.get(node_id, ()):
            yield edges[edge_id][1], max(edges[edge_id][2], default=math.inf)

    def span(nodes: Iterable[str]) -> float:
        points = [point for node_id in nodes for point in ((positions or {}).get(node_id) or [view.junctions[node_id][1:]])]
        return max((math.dist(a, b) for a in points for b in points), default=0.0)

    vehicles_from: dict[str, list[str]] = {}
    vehicles_to: dict[str, list[str]] = {}
    for edge_id, (start, end, _, _, vehicle) in edges.items():
        if vehicle:
            vehicles_from.setdefault(start, []).append(edge_id)
            vehicles_to.setdefault(end, []).append(edge_id)

    def enclosed(group: set[str]) -> set[str]:
        """The nodes whose every road for vehicles comes from and leads to the group, at most ``reach_m`` long: left
        out, cars would stop there inside the junction (see pocket_nodes). A junction that nothing else joins keeps its short dead
        ends, unless a signal stands there or no car has room (POCKET_EDGE_M)."""
        found: set[str] = set()
        while True:
            inside = group | found
            fresh = set()
            for node_id in {edges[edge_id][1] for member in inside for edge_id in vehicles_from.get(member, ())} - inside - taken - set(apart):
                roads = vehicles_from.get(node_id, []) + vehicles_to.get(node_id, [])
                if (vehicles_from.get(node_id) and not partners.get(node_id) and all({edges[edge_id][0], edges[edge_id][1]} - {node_id} <= inside for edge_id in roads)
                        and min(max(edges[edge_id][2], default=math.inf) for edge_id in roads) <= (reach_m if len(group) > 1 or signalised(node_id) else POCKET_EDGE_M or 0.0)):
                    fresh.add(node_id)
            if not fresh or span(inside | fresh) > max(span_m, span(group)):
                return found
            found |= fresh

    def left_and_entered_again(group: set[str], around: Collection[str]) -> set[str]:
        """The nodes of ``around`` on car ways that leave the group and come back into it within twice ``reach_m``, without turning
        back: with them outside, one stream passes the junction twice and waits for two greens."""
        found: set[str] = set()
        todo = [(edge_id, frozenset(), 0.0) for member in group for edge_id in outgoing.get(member, ())]
        while todo:
            edge_id, passed, length = todo.pop()
            start, end, lengths, _, _ = edges[edge_id]
            length += max(lengths, default=math.inf)
            if length > 2 * reach_m:
                continue
            if end in group:
                found |= passed
            elif end in around and end not in passed and not partners.get(end):
                todo += [(onward, passed | {end}, length) for onward in view.passenger_links.get(edge_id, ()) if edges[onward][1] != start]
        return found

    origins = _signals_before(view)

    def stop_lines(node_id: str) -> set[str | None]:
        """The signals every car road into a node comes from; None among them where one comes from elsewhere."""
        return set().union(*(origins(edge_id, reach_m)[0] for edge_id in {start for start, _ in ways[node_id]}))

    usable = {node_id for node_id in view.junctions if ways.get(node_id)} - set(apart)
    partners: dict[str, set[str]] = {}  # node: the nodes that share a controller with it
    for nodes in view.controller_nodes.values():
        for node_id in nodes if len(nodes) > 1 else ():
            partners.setdefault(node_id, set()).update(nodes)
    open_centres = {node_id: signals for node_id in usable if not signalised(node_id) and own_streams(node_id)
                    if len(signals := stop_lines(node_id)) > 1 and None not in signals}
    taken: set[str] = set()
    groups: list[list[str]] = []
    for centre in sorted((node_id for node_id in usable if signalised(node_id) or node_id in open_centres), key=lambda node_id: (-own_streams(node_id), -arms(node_id), node_id)):
        if centre in taken:
            continue
        distance = {centre: 0.0}
        grown = True
        while grown:
            grown = False
            near: dict[str, float] = {}
            for node_id, so_far in distance.items():
                for other, length in beside(node_id):
                    near[other] = min(near.get(other, math.inf), so_far + length)
            for node_id, length in sorted(near.items(), key=lambda row: (row[1], row[0])):
                if node_id in distance or node_id in taken or node_id not in usable or length > reach_m:
                    continue
                # Two signals with a road between them that is shorter than one car are one signal, as in the rounds before.
                close = signalised(node_id) and any(other in distance and signalised(other) and piece < SPLIT_EDGE_M for other, piece in beside(node_id))
                if not close and signalised(node_id) and own_streams(node_id) and arms(node_id) > 3 and arms(node_id) >= arms(centre):
                    continue
                if close or all(edges[start][0] in distance or edges[end][1] in distance for start, end in ways[node_id]):
                    distance[node_id] = length
                    grown = True

        def reached(start: str, stop: str, roads: Mapping[str, list[str]], end: int) -> set[str]:
            """The nodes of the surroundings that cars reach from ``start`` (or come from, with the roads that arrive) before ``stop``."""
            found, todo = {start}, [start]
            while todo:
                for edge_id in roads.get(todo.pop(), ()):
                    other = edges[edge_id][end]
                    if other in distance and other not in found:
                        found.add(other)
                        if other != stop:
                            todo.append(other)
            return found

        def on_the_way(node_id: str) -> set[str]:
            """The nodes on the car ways between a signal and the centre, in either direction."""
            return {node_id} | (reached(node_id, centre, outgoing, 1) & reached(centre, node_id, incoming, 0)) | (
                reached(centre, node_id, outgoing, 1) & reached(node_id, centre, incoming, 0))

        group = {centre}
        widest = max(span_m, span(group))
        for node_id in sorted((node_id for node_id in distance if node_id != centre and signalised(node_id)), key=lambda node_id: (node_id not in open_centres.get(centre, ()), distance[node_id], node_id)):
            wider = group | on_the_way(node_id)
            for partner in set().union(*(partners.get(member, ()) for member in wider)) - wider:
                wider |= on_the_way(partner) if partner in distance else {partner}
            if wider <= distance.keys() and span(wider) <= widest:
                group = wider
        if not set().union(*(partners.get(member, ()) for member in group)) <= group:
            continue
        if centre in open_centres and not open_centres[centre] <= group:
            continue
        passed_twice = left_and_entered_again(group, distance.keys())
        if span(group | passed_twice) <= widest:
            group |= passed_twice
        group |= enclosed(group)
        taken |= group
        if len(group) > 1:
            groups.append(sorted(group))
    return groups


def split_junction_groups(
    view: NetView, *, edge_m: float | None = None, span_m: float | None = None, excluded: Iterable[str] = (),
    controller_edge_m: float | None = None, geometry_groups: Iterable[Iterable[str]] = (), exits: Iterable[str] = (),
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

    A junction without a signal inside a signalised intersection (``junctions_inside_a_signal``) is linked to it. Where the
    group is too wide, these are joined first and the rest of the group is judged without them.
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
    inside_signal = [nodes for nodes in junctions_inside_a_signal(view, excluded | exits)
                     if all(multi[tl_id] <= nodes for node_id in nodes for tl_id in node_controllers.get(node_id, ()))]
    by_inside = [(sorted(nodes)[0], other) for nodes in inside_signal for other in sorted(nodes)[1:]]
    links = plain + by_road + by_geometry + by_inside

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
        first = [part for part in inside_signal if part <= nodes and span(part) <= max(span_m, JOIN_SPAN_M)]
        if first:
            for part in first:
                judge(part, part, set(), level)
            left = nodes - set().union(*first)
            rest_parts, rest_seeded, rest_merged = grouping([pair for pair in layers[level][0] if pair[0] in left and pair[1] in left])
            for part in sorted(rest_parts, key=lambda rows: sorted(rows)):
                if part <= left:  # else a controller reaches into the joined junction, and a join never splits one
                    settle(part, rest_seeded, rest_merged, level)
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
    if ABSORB_APPROACH_SPLITS:
        _absorb_approach_splits(view, kept, excluded | exits, span)
    return {"edge_m": edge_m, "controller_edge_m": controller_edge_m, "span_m": span_m,
            "linker_edge_count": len(plain) + len(wider), "controller_linker_edge_count": len(by_controller),
            "road_linker_edge_count": len(by_road),
            "median_linker_edge_count": len(by_median),
            "inside_signal_groups": [sorted(nodes) for nodes in inside_signal],
            "geometry_group_count": geometry_count, "geometry_groups_not_in_net": geometry_unknown,
            "groups": kept, "skipped": skipped}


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


def osm_turn_restrictions(osm_file: Path) -> list[dict[str, Any]]:
    """Turn restriction relations with one from way, one via node and one to way."""
    opener = gzip.open if str(osm_file).endswith(".gz") else open
    rows = []
    with opener(osm_file, "rb") as handle:
        for _, element in ET.iterparse(handle, events=("end",)):
            if element.tag == "relation":
                tags = {tag.get("k"): tag.get("v") for tag in element.findall("tag")}
                value = tags.get("restriction", "")
                members = [(member.get("type"), member.get("ref"), member.get("role")) for member in element.findall("member")]
                ways = {role: [ref for kind, ref, member_role in members if kind == "way" and member_role == role]
                        for role in ("from", "to")}
                via = [ref for kind, ref, role in members if kind == "node" and role == "via"]
                if tags.get("type") == "restriction" and value.split("_")[0] in {"no", "only"} \
                        and len(ways["from"]) == 1 and len(ways["to"]) == 1 and len(via) == 1:
                    rows.append({"id": element.get("id"), "restriction": value, "from": ways["from"][0],
                                 "via": via[0], "to": ways["to"][0]})
                element.clear()
            elif element.tag in {"node", "way"}:
                element.clear()
    return rows


def _way(edge_id: str) -> str:
    match = _WAY_ID.match(edge_id)
    return match.group(1) if match else edge_id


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


def _segments_cross(
    a: tuple[float, float], b: tuple[float, float], c: tuple[float, float], d: tuple[float, float],
) -> bool:
    """True when open segments ab and cd cross properly."""
    def ccw(p1: tuple[float, float], p2: tuple[float, float], p3: tuple[float, float]) -> float:
        return (p3[1] - p1[1]) * (p2[0] - p1[0]) - (p2[1] - p1[1]) * (p3[0] - p1[0])

    d1, d2 = ccw(c, d, a), ccw(c, d, b)
    d3, d4 = ccw(a, b, c), ccw(a, b, d)
    return (((d1 > 0.0 and d2 < 0.0) or (d1 < 0.0 and d2 > 0.0))
            and ((d3 > 0.0 and d4 < 0.0) or (d3 < 0.0 and d4 > 0.0)))


def _lanes_cross(first: list[tuple[float, float]], second: list[tuple[float, float]]) -> bool:
    xs1, ys1 = [p[0] for p in first], [p[1] for p in first]
    xs2, ys2 = [p[0] for p in second], [p[1] for p in second]
    if max(xs1) < min(xs2) or max(xs2) < min(xs1) or max(ys1) < min(ys2) or max(ys2) < min(ys1):
        return False
    return any(_segments_cross(first[i], first[i + 1], second[j], second[j + 1])
               for i in range(len(first) - 1) for j in range(len(second) - 1))


def crossing_green_joins(net_file: Path, clusters: Collection[str]) -> dict[str, list[list[int]]]:
    """Joined junctions in ``net_file`` where two crossing car streams get full green ('G') together.

    When a join collapses an acute-angle loop into a two-arm bend whose centroid sits behind the remaining road
    endpoints, netconvert routes both internal lanes around that side so they cross while giving both 'G' and
    ``foes="00"``. Returns ``{cluster_id: [[link_a, link_b], ...]}`` for pairs from different incoming edges.

    The build names these joins and keeps them. Undoing the join took whole intersections apart for one pair of streams
    (12 nodes into 7 and 5 in Hamburg, 13 nodes into none in Zurich), and more signals then stood behind one another.
    """
    from .osm_access import _permission_set

    target = set(clusters)
    path = Path(net_file)
    if not target or not path.is_file():
        return {}
    internal_shapes: dict[str, tuple[str, list[tuple[float, float]]]] = {}
    phases: dict[str, list[str]] = {}
    conns_by_cluster: dict[str, list[tuple[str, int, str, str]]] = {}
    for element in _elements(path):
        if element.tag == "edge" and element.get("function") == "internal":
            edge_id = element.get("id") or ""
            cluster = edge_id[1:].rsplit("_", 1)[0] if edge_id.startswith(":") else ""
            if cluster not in target:
                continue
            for lane in element.findall("lane"):
                attributes = lane.attrib if "allow" in lane.attrib or "disallow" in lane.attrib else element.attrib
                if "passenger" not in _permission_set(attributes):
                    continue
                points = [tuple(float(v) for v in pt.split(",")[:2]) for pt in (lane.get("shape") or "").split()]
                if len(points) >= 2:
                    internal_shapes[lane.get("id") or ""] = (cluster, points)
        elif element.tag == "tlLogic":
            tl_id = element.get("id") or ""
            if tl_id:
                phases.setdefault(tl_id, []).extend(phase.get("state") or "" for phase in element.findall("phase"))
        elif element.tag == "connection" and not (element.get("from") or "").startswith(":"):
            via = element.get("via") or ""
            tl_id, link_index = element.get("tl"), element.get("linkIndex")
            if via in internal_shapes and tl_id and link_index is not None:
                cluster = internal_shapes[via][0]
                conns_by_cluster.setdefault(cluster, []).append(
                    (element.get("from") or "", int(link_index), tl_id, via))

    found: dict[str, list[list[int]]] = {}
    for cluster, conns in sorted(conns_by_cluster.items()):
        pairs: set[tuple[int, int]] = set()
        for i in range(len(conns)):
            from1, idx1, tl1, via1 = conns[i]
            pts1 = internal_shapes[via1][1]
            for j in range(i + 1, len(conns)):
                from2, idx2, tl2, via2 = conns[j]
                if from1 == from2 or tl1 != tl2:
                    continue
                pair = (min(idx1, idx2), max(idx1, idx2))
                if pair in pairs:
                    continue
                tl_states = phases.get(tl1, ())
                if any(idx1 < len(state) and idx2 < len(state) and state[idx1] == "G" and state[idx2] == "G"
                       for state in tl_states) and _lanes_cross(pts1, internal_shapes[via2][1]):
                    pairs.add(pair)
        if pairs:
            found[cluster] = [list(pair) for pair in sorted(pairs)]
    return found
