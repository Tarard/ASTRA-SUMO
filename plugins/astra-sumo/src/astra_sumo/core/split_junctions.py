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
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# A vehicle edge whose every lane is shorter than SPLIT_EDGE_M after netconvert cut the junction polygons links two
# parts of one junction (central Dresden: 0.1-1.34 m, median edges of Koenneritzstrasse 1.02 and 1.27 m). Between
# two junctions of one signal controller the limit is CONTROLLER_SPLIT_EDGE_M, one passenger car with its gap
# (5 m + 2.5 m): a shorter median edge stores no vehicle, so a car that turns into it stands across the first half
# until the second half gets green and blocks the lane behind it. A group that had to take in the rest of a
# multi-node controller and is then wider than SPLIT_SPAN_M is left alone.
SPLIT_EDGE_M = 1.0
CONTROLLER_SPLIT_EDGE_M = 7.5
SPLIT_SPAN_M = 30.0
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
    incoming: dict[str, list[str]] = field(default_factory=dict)
    outgoing: dict[str, list[str]] = field(default_factory=dict)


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
    from .network_layers import VEHICLE_LAYER_CLASSES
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
            view.incoming.setdefault(element.get("to"), []).append(element.get("id"))
            view.outgoing.setdefault(element.get("from"), []).append(element.get("id"))
        elif element.tag == "junction" and element.get("type") != "internal":
            view.junctions[element.get("id")] = (element.get("type") or "", float(element.get("x", "0")),
                                                 float(element.get("y", "0")))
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


def split_junction_groups(
    view: NetView, *, edge_m: float | None = None, span_m: float | None = None, excluded: Iterable[str] = (),
    controller_edge_m: float | None = None,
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
    """
    edge_m = SPLIT_EDGE_M if edge_m is None else edge_m
    span_m = SPLIT_SPAN_M if span_m is None else span_m
    controller_edge_m = CONTROLLER_SPLIT_EDGE_M if controller_edge_m is None else controller_edge_m
    excluded = set(excluded)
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
        return count >= 3 or (SPLIT_ATTACH_TWO_NEIGHBOUR_NODES and count == 2 and len(neighbours.get(other, ())) >= 3
                              and node_id not in signalled_by
                              and not view.junctions.get(node_id, ("",))[0].startswith("traffic_light"))

    multi = {tl_id: nodes for tl_id, nodes in view.controller_nodes.items() if len(nodes) > 1}
    node_controllers: dict[str, set[str]] = {}
    for tl_id, nodes in multi.items():
        for node_id in nodes:
            node_controllers.setdefault(node_id, set()).add(tl_id)
    plain, by_controller, yielding = [], [], set()
    for edge_id, (start, end, lengths, _, vehicle) in sorted(view.edges.items()):
        if not (vehicle and start != end and lengths):
            continue
        junctions = len(neighbours.get(start, ())) >= 3 and len(neighbours.get(end, ())) >= 3
        if max(lengths) < edge_m and joinable(start, end) and joinable(end, start):
            plain.append((start, end))
        elif max(lengths) < controller_edge_m and junctions and signalled_by.get(start, set()) & signalled_by.get(end, set()):
            by_controller.append((start, end))
        elif (SPLIT_JOIN_YIELDING_MEDIANS and max(lengths) < controller_edge_m and junctions
              and edge_id in view.yielding_edges and not signalled_by.get(start) and not signalled_by.get(end)):
            yielding.add((start, end))
    by_median = sorted(pair for pair in yielding if pair[::-1] in yielding)

    def grouping(pairs: list[tuple[str, str]]) -> tuple[list[set[str]], set[str]]:
        """The node groups the linked pairs form, each closed over its multi-node controllers, and the linked nodes."""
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
        return groups, seeded

    def span(nodes: set[str]) -> float:
        points = [view.junctions[node_id][1:] for node_id in nodes if node_id in view.junctions]
        return max((math.dist(a, b) for a in points for b in points), default=0.0)

    kept, skipped = [], []

    def judge(nodes: set[str], seeded: set[str]) -> None:
        row = {"nodes": sorted(nodes), "span_m": round(span(nodes), 2), "added_controller_nodes": sorted(nodes - seeded)}
        if nodes & excluded:
            skipped.append({**row, "reason": "excluded_after_check"})
        elif row["added_controller_nodes"] and row["span_m"] > span_m:
            skipped.append({**row, "reason": "controller_closure_too_wide"})
        else:
            kept.append(row)

    plain_groups, plain_seeded = grouping(plain)
    wider = by_controller + by_median
    groups, seeded = grouping(plain + wider) if wider else (plain_groups, plain_seeded)
    controller_linked = {node_id for pair in by_controller for node_id in pair}
    wider_linked = {node_id for pair in wider for node_id in pair}
    for nodes in sorted(groups, key=lambda rows: sorted(rows)):
        if nodes & wider_linked and span(nodes) > span_m:
            reason = "controller_group_too_wide" if nodes & controller_linked else "median_group_too_wide"
            skipped.append({"nodes": sorted(nodes), "span_m": round(span(nodes), 2),
                            "added_controller_nodes": sorted(nodes - seeded), "reason": reason})
            for part in sorted((group for group in plain_groups if group <= nodes), key=lambda rows: sorted(rows)):
                judge(part, plain_seeded)
        else:
            judge(nodes, seeded)
    return {"edge_m": edge_m, "controller_edge_m": controller_edge_m, "span_m": span_m,
            "linker_edge_count": len(plain) + len(wider), "controller_linker_edge_count": len(by_controller),
            "median_linker_edge_count": len(by_median),
            "groups": kept, "skipped": skipped}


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
