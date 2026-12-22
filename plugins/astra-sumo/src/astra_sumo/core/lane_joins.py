"""Lanes that cross, lead nowhere, end or begin at a node, and the form of a node where a carriageway splits or merges.

OpenStreetMap gives the number of lanes of a way, not what each lane does where the number changes, and netconvert
connects the lanes of an approach by rules of its own. Five things then come out in a way no road is built:

- Two lanes of one approach lead into one road in crossed order: the right lane into its left lanes, the left lane
  into one on the right. The two streams conflict inside the node, and one of them waits for every gap in the other
  (``crossed_lane_connections``). The same lanes are connected in their order across the road.
- A turn gets fewer lanes than the arrows painted on the road (``turn:lanes``). On a short approach vehicles cannot
  sort into the one lane that is left (``painted_lane_connections``). The painted lane gets its connection.
- A car lane keeps no connection while the lane beside it goes on into a road that has a car lane nobody feeds.
  Every vehicle of the approach then queues in the lanes that do go on (``dead_lane_connections``).
- One carriageway goes on with fewer or more car lanes and nothing else joins. The ending lane keeps no connection
  and vehicles in it stand until they are let into the neighbour lane, or the new lane is fed by nobody
  (``lane_count_connections``). The ending lane gets a connection into its neighbour's lane and the node
  becomes a ``zipper`` node; the new lane is fed by the lane that feeds the one beside it.
- One carriageway splits in two or two merge into one, and because the two edges run side by side for a while
  netconvert makes the whole overlap one junction: an area tens of metres long with edge stubs under a metre
  (``thin_node_shapes``). The node gets a band a few metres deep across the single edge, so the two edges keep
  their length.

Each function reads a streamed view of a built net (``read_lane_net``) and returns rows; ``lane_joins`` runs the
five and gives the connection rows and node rows for netconvert's plain files. Nothing is written to the net read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import gzip
import math
import re
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping
import xml.etree.ElementTree as ET

DEFAULT_LANE_WIDTH_M = 3.2
# A split or merge node is given the band when a car lane inside it is this long or longer.
THIN_NODE_MIN_AREA_M = 20.0
THIN_NODE_DEPTH_M = 2.0
# A painted lane is added only on an approach up to this long: on a longer one vehicles have room to change lane.
PAINTED_MAX_APPROACH_M = 50.0
REPORT_ROW_LIMIT = 20


@dataclass(frozen=True)
class Lane:
    index: int
    car: bool
    width: float
    shape: str
    length: float = 0.0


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

    def car_lanes(self, edge_id: str) -> list[int]:
        return [lane.index for lane in self.lanes.get(edge_id, ()) if lane.car]

    def car_edges(self, edge_ids: Iterable[str]) -> list[str]:
        return sorted(edge_id for edge_id in edge_ids if self.car_lanes(edge_id))

    def car_links(self, edge_id: str) -> dict[int, set[tuple[str, int]]]:
        """The car lanes of an edge with the car lanes each leads into."""
        stated = self.links.get(edge_id, {})
        return {index: set(stated.get(index, ())) for index in self.car_lanes(edge_id)}


def read_lane_net(net_file: Path) -> LaneNet:
    from .osm_access import _permission_set
    from .split_junctions import _elements

    net = LaneNet()
    car: set[tuple[str, int]] = set()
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
                                     float(lane.get("width", DEFAULT_LANE_WIDTH_M)), lane.get("shape", ""), float(lane.get("length", "0"))))
                rows.sort(key=lambda lane: lane.index)
                net.edges[edge_id] = (element.get("from", ""), element.get("to", ""))
                net.lanes[edge_id] = rows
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
    return net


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
            rows.append(_replace(net, edge_id, to_edge, set(pairs), ordered))
    return rows


def _replace(net: LaneNet, edge_id: str, to_edge: str, old: set[tuple[int, int]], new: set[tuple[int, int]]) -> dict[str, Any]:
    """Put the connections ``new`` between two edges in place of ``old`` and say what changed."""
    removed, added = sorted(old - new), sorted(new - old)
    for from_lane, to_lane in removed:
        net.links[edge_id][from_lane].discard((to_edge, to_lane))
    for from_lane, to_lane in added:
        net.links[edge_id].setdefault(from_lane, set()).add((to_edge, to_lane))
    node_id = net.edges[edge_id][1]
    return {"node": node_id, "node_type": net.node_types.get(node_id, ""), "from": edge_id, "to": to_edge,
            "removed": [list(pair) for pair in removed], "added": [list(pair) for pair in added]}


_WAY_OF_EDGE = re.compile(r"(-?)(\d+)(?:#\d+)?$")
_SIDES = {"left": "L", "slight_left": "L", "sharp_left": "L", "through": "T", "right": "R", "slight_right": "R",
          "sharp_right": "R"}


def painted_arrows(osm_file: Path, edge_ids: Iterable[str]) -> dict[str, list[set[str]]]:
    """The painted arrows of each edge, lane by lane from the left: ``L``, ``T`` and ``R``. An edge with a lane that has
    no arrow, or one this reading does not know (a reverse arrow, a merge arrow), is left out."""
    from .split_junctions import _elements

    tags: dict[str, dict[str, str]] = {}
    with (gzip.open(osm_file) if Path(osm_file).suffix == ".gz" else Path(osm_file).open("rb")) as stream:
        for element in _elements(stream):
            if element.tag == "way":
                found = {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag") if tag.get("k", "").startswith("turn:lanes")}
                if found:
                    tags[element.get("id", "")] = found
    arrows = {}
    for edge_id in edge_ids:
        match = _WAY_OF_EDGE.match(edge_id)
        found = tags.get(match[2], {}) if match else {}
        text = found.get("turn:lanes:backward") if match and match[1] else (
            found.get("turn:lanes") or found.get("turn:lanes:forward"))
        if not text:
            continue
        lanes = [{_SIDES.get(arrow, "?") for arrow in lane.split(";")} for lane in text.split("|")]
        if all(lane and "?" not in lane for lane in lanes):
            arrows[edge_id] = lanes
    return arrows


def painted_lane_connections(net: LaneNet, arrows: Mapping[str, list[set[str]]],
                             banned_turns: Collection[tuple[str, str]] = ()) -> list[dict[str, Any]]:
    """Connections for lanes whose painted arrow names a turn that the network gives to fewer lanes.

    Only where the reading is plain: as many car lanes as painted ones, and as many exits (without the turn back) as
    sides the arrows name, matched from left to right. A missing lane gets the free car lane of the exit beside the one
    its neighbour in the same turn leads into, so the order stays. Free means that no car lane leads into it: none of
    this approach at a signal, none at all at a node without one. No connection is taken away.
    """
    banned = set(banned_turns)
    rows: list[dict[str, Any]] = []
    for edge_id, lanes in sorted(arrows.items()):
        links = net.car_links(edge_id)
        order = sorted(links, reverse=True)  # from the left
        if len(order) < 2 or len(order) != len(lanes) or net.lanes[edge_id][0].length > PAINTED_MAX_APPROACH_M:
            continue
        exits = {to_edge for targets in links.values() for to_edge, _ in targets
                 if net.edges[to_edge][1] != net.edges[edge_id][0]}
        sides = [side for side in "LTR" if any(side in lane for lane in lanes)]
        if len(exits) < 2 or len(exits) != len(sides):
            continue
        arriving = _direction(net.lanes[edge_id][0].shape, True)
        leaving = {to_edge: _direction(net.lanes[to_edge][0].shape, False) for to_edge in exits}
        if arriving is None or None in leaving.values():
            continue
        turned = {to_edge: math.atan2(arriving[0] * way[1] - arriving[1] * way[0], arriving[0] * way[0] + arriving[1] * way[1])
                  for to_edge, way in leaving.items() if way is not None}
        node_id = net.edges[edge_id][1]
        # At a signal another approach may lead into the same lane: it has its green at another time.
        beside_it = [edge_id] if net.node_types.get(node_id, "").startswith("traffic_light") else net.car_edges(
            net.incoming.get(node_id, ()))
        fed = {target for other in beside_it
               for targets in net.car_links(other).values() for target in targets}
        for side, to_edge in zip(sides, sorted(exits, key=lambda name: -turned[name])):
            if (edge_id, to_edge) in banned:
                continue
            waiting = [index for index, lane in zip(order, lanes) if side in lane
                       and not any(target == to_edge for target, _ in links[index])]
            found = True
            while waiting and found:
                found = False
                for index in list(waiting):
                    for beside, step in ((index + 1, -1), (index - 1, 1)):
                        taken = [to_lane for target, to_lane in net.car_links(edge_id).get(beside, ()) if target == to_edge]
                        free = (min(taken) if step < 0 else max(taken)) + step if taken else None
                        if free is None or free not in net.car_lanes(to_edge) or (to_edge, free) in fed:
                            continue
                        net.links.setdefault(edge_id, {}).setdefault(index, set()).add((to_edge, free))
                        fed.add((to_edge, free))
                        rows.append({"node": node_id, "node_type": net.node_types.get(node_id, ""), "from": edge_id,
                                     "from_lane": index, "to": to_edge, "to_lane": free, "arrow": side})
                        waiting.remove(index)
                        found = True
                        break
    return rows


def _direction(shape: str, end: bool) -> tuple[float, float] | None:
    points = _points(shape)
    if len(points) < 2:
        return None
    (x0, y0), (x1, y1) = points[-2:] if end else points[:2]
    return (x1 - x0, y1 - y0)


def dead_lane_connections(net: LaneNet, banned_turns: Collection[tuple[str, str]] = ()) -> list[dict[str, Any]]:
    """Connections for car lanes that lead nowhere beside a lane that goes on.

    The lane left of a dead lane leads into lane ``t`` of a road: the dead lane gets lane ``t - 1`` of that road
    when it is a car lane no car lane of the node leads into. With the lane on the right it is lane ``t + 1``. So
    the order of the lanes across the road stays, no turn between two edges is opened that was not there, and a
    lane that is already fed gets no second feeder. A turn in ``banned_turns`` (from edge, to edge) is left alone,
    and so is the turn back into the other direction of the same road: a lane beside the one that turns around
    does not go on.
    The connections are entered in ``net.links``, so a rule that runs afterwards sees them.
    """
    banned = set(banned_turns)
    rows: list[dict[str, Any]] = []
    for node_id in sorted(net.node_types):
        approaches = net.car_edges(net.incoming.get(node_id, ()))
        fed: dict[str, set[int]] = {}
        for edge_id in approaches:
            for targets in net.car_links(edge_id).values():
                for to_edge, to_lane in targets:
                    fed.setdefault(to_edge, set()).add(to_lane)
        for edge_id in approaches:
            links = net.car_links(edge_id)
            for dead in sorted(index for index, targets in links.items() if not targets):
                found = None
                for beside, step in ((dead + 1, -1), (dead - 1, 1)):
                    for to_edge, to_lane in sorted(links.get(beside, ())):
                        free = to_lane + step
                        turns_around = net.edges[to_edge][1] == net.edges[edge_id][0]
                        if (not turns_around and (edge_id, to_edge) not in banned and free in net.car_lanes(to_edge)
                                and free not in fed.get(to_edge, ())):
                            found = (to_edge, free)
                            break
                    if found:
                        break
                if found is None:
                    continue
                fed.setdefault(found[0], set()).add(found[1])
                net.links.setdefault(edge_id, {}).setdefault(dead, set()).add(found)
                rows.append({"node": node_id, "node_type": net.node_types[node_id], "from": edge_id, "from_lane": dead,
                             "to": found[0], "to_lane": found[1]})
    return rows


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
    in place of one lane that waits for a gap.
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
                    for beside in (index - 1, index + 1):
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
                    for beside in (index - 1, index + 1):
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


def lane_joins(net_file: Path, *, banned_turns: Collection[tuple[str, str]] = (),
               osm_file: Path | None = None) -> dict[str, Any]:
    """Run the five rules on a net. ``connections`` and ``nodes`` are the rows for netconvert's plain files and
    ``removed_connections`` the rows of the plain connection file that they replace."""
    net = read_lane_net(Path(net_file))
    crossed = crossed_lane_connections(net, banned_turns)
    painted = [] if osm_file is None else painted_lane_connections(net, painted_arrows(osm_file, net.edges), banned_turns)
    dead = dead_lane_connections(net, banned_turns)
    counts = lane_count_connections(net, banned_turns)
    shapes = thin_node_shapes(net)

    def pairs(key: str) -> list[dict[str, str]]:
        return [{"from": row["from"], "to": row["to"], "fromLane": str(from_lane), "toLane": str(to_lane)}
                for row in crossed for from_lane, to_lane in row[key]]

    connections = pairs("added")
    connections += [{"from": row["from"], "to": row["to"], "fromLane": str(row["from_lane"]), "toLane": str(row["to_lane"])}
                    for row in (*painted, *dead)]
    connections += [{"from": row["from"], "to": row["to"], "fromLane": str(from_lane), "toLane": str(to_lane)}
                    for row in counts for from_lane, to_lane in (*row["merges"], *row["feeders"])]
    zipper = sorted({row["node"] for row in counts if row["zipper"]})
    nodes = [{"id": node_id, "type": "zipper"} for node_id in zipper]
    nodes += [{"id": row["node"], "shape": row["shape"]} for row in shapes]
    return {
        "status": "measured" if connections or nodes else "no_effect",
        "crossed_lanes": {"approach_count": len(crossed), "connection_count": sum(len(row["added"]) for row in crossed),
                          "rows": crossed[:REPORT_ROW_LIMIT]},
        "painted_lanes": {"connection_count": len(painted), "approach_count": len({row["from"] for row in painted}),
                          "rows": painted[:REPORT_ROW_LIMIT]},
        "dead_lanes": {"connection_count": len(dead), "node_count": len({row["node"] for row in dead}),
                       "rows": dead[:REPORT_ROW_LIMIT]},
        "lane_counts": {"connection_count": sum(len(row["merges"]) + len(row["feeders"]) for row in counts),
                        "node_count": len({row["node"] for row in counts}), "zipper_node_count": len(zipper),
                        "ending_lane_count": sum(len(row["merges"]) for row in counts),
                        "beginning_lane_count": sum(len(row["feeders"]) for row in counts),
                        "rows": counts[:REPORT_ROW_LIMIT]},
        "thin_nodes": {"node_count": len(shapes), "min_area_m": THIN_NODE_MIN_AREA_M, "depth_m": THIN_NODE_DEPTH_M,
                       "rows": shapes[:REPORT_ROW_LIMIT]},
        "connections": connections, "removed_connections": pairs("removed"), "nodes": nodes,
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
