"""Roads that end at the signal node of the map: an option of the build, off by default.

A signalled road of a built net often ends some metres before or behind the place where the map has the signal, because
netconvert ends a road where the junction polygon begins. The rule moves the end to the signal node. It follows the way of the middle car lane
from 50 m before the end to 40 m after it and takes the signal node beside that way that is nearest to the end. It is
silent, and the road stays, where three or more car road ends meet at the node, where the node is the nearest one for
approaches from different directions, where the move is over 20 m and where the node is on another OSM way than the road.
A move under 3 m is listed with its metres and not built, because only the longer ones were compared with aerial photos.

The move is built by netconvert from patch files, never by hand:

- back: ``endOffset`` on the road. The lanes inside the junction begin earlier, so a trip keeps its length.
- back beyond the start of a short last piece: the piece and the ones before it become one road, which keeps the id of
  the last piece, and that road gets the ``endOffset``.
- forward: a node shape with the strip of the road taken out, so that netconvert cuts the lanes further in.

netconvert computes a junction polygon again when a road at it changes, which moves the ends of the other roads there.
Those junctions are given the polygon they had. The result is then compared with the net before; a road whose
change does harm elsewhere stays as it was and is listed as not built.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import gzip
import math
import os
import re
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Mapping
import xml.etree.ElementTree as ET

from .artifact_io import write_json_atomic
from .candidate_contracts import file_sha256
from .command_runner import run_command
from .sumo_commands import run_sumo_load_audit

BACK_M, FORWARD_M = 50.0, 40.0
SIDE_M, SIDE_PER_LANE_M = 2.5, 1.7
MAX_MOVE_M = 20.0
APART_RAD = 0.7
CROSSING_ENDS = 3
# The way of a lane goes on, or comes from, a lane that bends less than this.
BACK_BEND_RAD, FORWARD_BEND_RAD = 0.7, 0.9
# An end this near to the node is at the node.
AT_THE_NODE_M = 0.1
# A shorter move, measured to 0.1 m, is listed and not built: only moves from here on were compared with photos.
MIN_MOVE_M = 3.0
# A road that would be shorter than this is joined with the piece before it.
MIN_LEFT_M = 1.0
# What the finished net may differ by: the end from the node, and the length of any other road.
END_TOLERANCE_M, LENGTH_TOLERANCE_M = 0.5, 0.1
# How far the move of one lane may differ from that of the middle lane, and how far the start of a lane may shift.
LANE_TOLERANCE_M, START_TOLERANCE_M = 1.0, 0.1
SHAPE_TOLERANCE_M = 0.01
COMPILE_LIMIT = 20

WHAT_IS_KNOWN = (
    "Passed in two of three cities, both in Lower Saxony (Brunswick, Hanover); Ingolstadt missed the 3 m mark by two "
    "places. In all three the rule's line is nearer to the photo than the road end of the networks of 22 December "
    "2026: 90 of 98 places, 7 worse. Within 3 m at about three of four. Only places the rule moves by 3 m or more; "
    "traffic not tested.")

Point = tuple[float, float]
Link = tuple[str, str, str, str]  # from edge, from lane, to edge, to lane


@dataclass(frozen=True)
class _Lane:
    edge: str
    index: int
    car: bool
    length: float
    shape: tuple[Point, ...]
    rights: tuple[Any, ...]  # classes, width, speed
    end_offset: float
    ways: str  # the OSM ways it comes from


@dataclass
class SignalNet:
    lanes: dict[str, _Lane] = field(default_factory=dict)  # internal lanes, crossings and walking areas as well
    edges: dict[str, list[str]] = field(default_factory=dict)  # normal edge: its lanes by index
    attributes: dict[str, dict[str, str]] = field(default_factory=dict)  # normal edge: its attributes
    links: dict[Link, dict[str, str]] = field(default_factory=dict)  # between normal edges: the other attributes
    onward: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # lane: (lane, first internal lane)
    incoming: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    feeders: dict[str, list[tuple[str, bool]]] = field(default_factory=dict)  # lane: (lane or walking area before, signal)
    inner: set[str] = field(default_factory=set)  # internal lanes of vehicles
    inside: dict[str, str] = field(default_factory=dict)  # internal lane: the internal lane after it
    junctions: dict[str, tuple[str, Point, tuple[Point, ...]]] = field(default_factory=dict)  # type, place, shape
    right_of_way: dict[str, list[dict[str, str]]] = field(default_factory=dict)  # junction: its request rows
    crossings: dict[str, list[str]] = field(default_factory=dict)  # junction: its pedestrian crossings
    programs: dict[tuple[str, str], list[tuple[str, dict[str, str]]]] = field(default_factory=dict)  # tlLogic, then its parts
    projection: str = "!"
    offset: Point = (0.0, 0.0)

    def signalled_car_lanes(self, edge_id: str) -> list[str]:
        return [lane for lane in self.edges[edge_id] if self.lanes[lane].car
                and any("tl" in self.links[self._link(lane, other)] for other, _ in self.onward.get(lane, ()))]

    def _link(self, lane_id: str, to_lane: str) -> Link:
        start, end = self.lanes[lane_id], self.lanes[to_lane]
        return start.edge, str(start.index), end.edge, str(end.index)

    def length(self, edge_id: str) -> float:
        return self.lanes[self.edges[edge_id][0]].length


def _points(shape: str) -> tuple[Point, ...]:
    return tuple((float(x), float(y)) for x, y in (point.split(",")[:2] for point in shape.split()))


def _text(points: Iterable[Point]) -> str:
    return " ".join(f"{x:.6f},{y:.6f}" for x, y in points)


def read_signal_net(net_file: Path) -> SignalNet:
    from .osm_access import _permission_set
    from .split_junctions import _elements

    net = SignalNet()
    classes: dict[tuple[str | None, str | None], frozenset[str]] = {}
    for element in _elements(Path(net_file)):
        if element.tag == "location":
            net.projection = element.get("projParameter", "!")
            net.offset = _points(element.get("netOffset", "0,0"))[0]
        elif element.tag == "edge":
            edge_id, function = element.get("id", ""), element.get("function", "normal")
            rows = sorted(element.findall("lane"), key=lambda lane: int(lane.get("index", "0")))
            for lane in rows:
                key = (lane.get("allow"), lane.get("disallow"))
                if key not in classes:
                    classes[key] = frozenset(_permission_set(lane.attrib))
                net.lanes[lane.get("id", "")] = _Lane(
                    edge_id, int(lane.get("index", "0")), "passenger" in classes[key], float(lane.get("length", "0")),
                    _points(lane.get("shape", "")), (classes[key], float(lane.get("width", "3.2")), float(lane.get("speed", "0"))),
                    float(lane.get("endOffset", "0")),
                    next((param.get("value", "") for param in lane.findall("param") if param.get("key") == "origId"), ""))
            if function == "crossing":
                net.crossings.setdefault(_junction_of(edge_id), []).append(edge_id)
            elif function == "internal":
                net.inner.update(lane.get("id", "") for lane in rows)
            elif function != "walkingarea":
                net.edges[edge_id] = [lane.get("id", "") for lane in rows]
                net.attributes[edge_id] = dict(element.attrib)
        elif element.tag == "junction" and element.get("type") != "internal":
            net.junctions[element.get("id", "")] = (element.get("type", ""), (float(element.get("x", "0")), float(element.get("y", "0"))),
                                                    _points(element.get("shape", "")))
            net.right_of_way[element.get("id", "")] = [dict(row.attrib) for row in element.findall("request")]
        elif element.tag == "tlLogic":
            net.programs[element.get("id", ""), element.get("programID", "")] = [
                (part.tag, dict(part.attrib)) for part in (element, *element)]
        elif element.tag == "connection":
            row = dict(element.attrib)
            link = (row.pop("from"), row.pop("fromLane"), row.pop("to"), row.pop("toLane"))
            via = row.pop("via", "")
            start, end = f"{link[0]}_{link[1]}", f"{link[2]}_{link[3]}"
            net.feeders.setdefault(via or end, []).append((start, "tl" in row))
            if link[0] in net.edges and link[2] in net.edges:
                net.links[link] = row
                net.onward.setdefault(start, []).append((end, via))
                net.incoming.setdefault(end, []).append((start, via))
            elif via:
                net.inside.setdefault(start, via)
    return net


def _junction_of(inner_edge: str) -> str:
    return inner_edge[1:].rpartition("_")[0]


def _heading(start: Point, end: Point) -> float:
    return math.atan2(end[1] - start[1], end[0] - start[0])


def _apart(one: float, other: float) -> float:
    return abs((one - other + math.pi) % (2 * math.pi) - math.pi)


def _inner(net: SignalNet, via: str) -> list[str]:
    lanes = []
    while via:
        lanes.append(via)
        via = net.inside.get(via, "")
    return lanes


def _way(net: SignalNet, lane_id: str) -> tuple[list[tuple[float, Point]], list[tuple[float, str]]]:
    """The way of a lane from ``BACK_M`` before its end to ``FORWARD_M`` after it: points with their distance from the end
    (minus = before it), and the lanes before it with the distance at which each starts, the lane itself first."""
    way: list[tuple[float, Point]] = [(0.0, net.lanes[lane_id].shape[-1])]

    def before(shape: Iterable[Point]) -> None:
        for point in shape:
            way.insert(0, (way[0][0] - math.dist(point, way[0][1]), point))

    before(net.lanes[lane_id].shape[-2::-1])
    pieces = [(way[0][0], lane_id)]
    here, seen = lane_id, {lane_id}
    while way[0][0] > -BACK_M:
        shape = net.lanes[here].shape
        found = []
        for other, via in net.incoming.get(here, ()):
            bend = _apart(_heading(*net.lanes[other].shape[-2:]), _heading(*shape[:2]))
            if net.lanes[other].car and other not in seen and bend < BACK_BEND_RAD:
                found.append((round(bend, 1), abs(net.lanes[other].index - net.lanes[here].index), other, via))
        if not found:
            break
        _, _, other, via = min(found)
        for inner in (*_inner(net, via)[::-1], other):
            before(net.lanes[inner].shape[::-1])
        pieces.append((way[0][0], other))
        seen.add(other)
        here = other
    here, seen = lane_id, {lane_id}
    while way[-1][0] < FORWARD_M:
        shape = net.lanes[here].shape
        found = [(_apart(_heading(*shape[-2:]), _heading(*net.lanes[other].shape[:2])), number, other, via)
                 for number, (other, via) in enumerate(net.onward.get(here, ())) if net.lanes[other].car and other not in seen]
        if not found or min(found)[0] >= FORWARD_BEND_RAD:
            break
        _, _, other, via = min(found)
        for lane in (*_inner(net, via), other):
            for point in net.lanes[lane].shape:
                way.append((way[-1][0] + math.dist(way[-1][1], point), point))
        seen.add(other)
        here = other
    return way, pieces


def _nearest_node(way: list[tuple[float, Point]], nodes: Iterable[tuple[str, Point]], side_m: float) -> tuple[float, str] | None:
    """The node beside the way that is nearest to the end of the road, with its distance along the way."""
    best = None
    nodes = list(nodes)
    for (start, a), (end, b) in zip(way, way[1:]):
        length = end - start
        if length < 0.05 or end < -BACK_M or start > FORWARD_M:
            continue
        dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        for node_id, (x, y) in nodes:
            along = (x - a[0]) * dx + (y - a[1]) * dy
            if (-0.3 <= along <= length + 0.3 and abs((x - a[0]) * dy - (y - a[1]) * dx) < side_m
                    and (best is None or abs(start + along) < abs(best[0]))):
                best = (start + along, node_id)
    return best


def read_signal_nodes(osm_file: Path, net: SignalNet) -> tuple[dict[str, Point], dict[str, int], dict[str, set[str]]]:
    """The signal nodes on car roads in the coordinates of the net, the car road ends that meet at each, and its ways."""
    from pyproj import Transformer

    from .road.road_scope import HIGHWAY_CLASS_PRESETS
    from .split_junctions import _elements

    cars = {*HIGHWAY_CLASS_PRESETS["full_vehicle"], "busway"}
    places: dict[str, tuple[float, float]] = {}
    ends: dict[str, int] = {}
    ways: dict[str, set[str]] = {}
    with (gzip.open(osm_file) if Path(osm_file).suffix == ".gz" else Path(osm_file).open("rb")) as stream:
        for element in _elements(stream):
            tags = {tag.get("k"): tag.get("v") for tag in element.findall("tag")}
            if element.tag == "node" and tags.get("highway") == "traffic_signals":
                places[element.get("id", "")] = (float(element.get("lon", "0")), float(element.get("lat", "0")))
            elif element.tag == "way":
                refs = [nd.get("ref", "") for nd in element.findall("nd")]
                for place, node_id in enumerate(refs):
                    if node_id in places:
                        ways.setdefault(node_id, set()).add(element.get("id", ""))
                        if tags.get("highway") in cars:
                            ends[node_id] = ends.get(node_id, 0) + (place > 0) + (place < len(refs) - 1)
    transform = Transformer.from_crs("EPSG:4326", net.projection, always_xy=True)
    points = {}
    for node_id in ends:
        x, y = transform.transform(*places[node_id])
        points[node_id] = (x + net.offset[0], y + net.offset[1])
    return points, ends, ways


def stop_line_moves(net: SignalNet, osm_file: Path) -> list[dict[str, Any]]:
    """One row for every road with a car light: its signal node, the move to it (minus = back) and why the rule is silent."""
    from shapely import STRtree
    from shapely.geometry import Point as Dot

    points, ends, ways = read_signal_nodes(osm_file, net)
    names = list(points)
    tree = STRtree([Dot(points[name]) for name in names])
    rows: list[dict[str, Any]] = []
    headings: dict[str, list[float]] = {}
    for edge_id in net.edges:
        lanes = net.signalled_car_lanes(edge_id)
        if not lanes:
            continue
        way, _ = _way(net, lanes[len(lanes) // 2])
        end = net.lanes[lanes[len(lanes) // 2]].shape[-1]
        near = [names[int(at)] for at in tree.query(Dot(end).buffer(BACK_M + FORWARD_M))]
        found = _nearest_node(way, [(name, points[name]) for name in near], SIDE_M + SIDE_PER_LANE_M * len(lanes))
        rows.append({"road": edge_id, "node": found and found[1], "move_m": found and found[0]})
        if found:
            headings.setdefault(found[1], []).append(_heading(*net.lanes[lanes[0]].shape[-2:]))
    for row in rows:
        node = row["node"]
        if node is None:
            row["reasons"] = ["no_signal_node_on_the_way"]
            continue
        way_id = re.match(r"-?(\d+)", row["road"])
        row["reasons"] = [reason for reason, silent in (
            ("car_roads_cross_at_the_node", ends[node] >= CROSSING_ENDS),
            ("node_of_several_approaches", any(_apart(one, other) > APART_RAD for one in headings[node] for other in headings[node])),
            ("move_over_20_m", abs(row["move_m"]) > MAX_MOVE_M),
            ("node_on_another_osm_way", way_id is None or way_id[1] not in ways[node])) if silent]
    return rows


@dataclass
class _Move:
    """How one road is moved: back by ``end_offset`` after the pieces ``joined`` became part of it, or forward."""

    road: str
    junctions: set[str]  # where the change may show
    end_offset: float = 0.0
    joined: list[str] = field(default_factory=list)  # nearest piece first
    corrected: bool = False
    strip: Any = None  # the area the road takes from its junction when it moves forward


def _why_pieces_stay_apart(net: SignalNet, before: str, road: str, turns: Mapping[str, Any]) -> str:
    """Why two pieces of a road cannot become one without a loss, or nothing."""
    node = net.attributes[road]["from"]
    links = {link: net.links[link] for link in {*turns["out"].get(before, ()), *turns["in"].get(road, ())}}
    if any("tl" in row for row in links.values()) or net.junctions[node][0].startswith("traffic_light"):
        return "signal_between_the_pieces"
    if net.crossings.get(node):
        return "pedestrian_crossing_between_the_pieces"
    if any((link[0], link[2]) != (before, road) for link in links):
        return "branch_between_the_pieces"
    if ([net.lanes[lane].rights for lane in net.edges[before]] != [net.lanes[lane].rights for lane in net.edges[road]]
            or any(link[1] != link[3] for link in links)
            or net.attributes[before].get("spreadType") != net.attributes[road].get("spreadType")):
        return "other_lanes_on_the_piece_before"
    return ""


def _plan_back(net: SignalNet, road: str, distance: float, turns: Mapping[str, Any]) -> _Move | str:
    lanes = net.signalled_car_lanes(road)
    _, pieces = _way(net, lanes[len(lanes) // 2])
    move = _Move(road, {net.attributes[road]["from"], net.attributes[road]["to"]}, distance + net.lanes[lanes[0]].end_offset)
    last = road
    for start, lane in pieces:
        piece = net.lanes[lane].edge
        if piece != road:
            why = _why_pieces_stay_apart(net, piece, last, turns)
            if why:
                return why
            move.joined.append(piece)
            move.junctions.add(net.attributes[piece]["from"])
            last = piece
        if -start - distance >= MIN_LEFT_M:
            return move
    return "road_begins_after_the_node"


def _plan_forward(net: SignalNet, road: str, distance: float, inner_lanes: Mapping[str, list[str]]) -> _Move | str:
    """Take the strip the road would cover out of its junction. A stream that crosses the strip would be blocked by the
    cars that wait in it, and a pedestrian crossing there would lie behind them: the road stays."""
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    lanes = net.signalled_car_lanes(road)
    middle = lanes[len(lanes) // 2]
    way, _ = _way(net, middle)
    end = net.lanes[middle].shape[-1]
    ahead = [end]
    for (start, a), (stop, b) in zip(way, way[1:]):
        if start < 0 or stop - start < 1e-6:
            continue
        part = min(1.0, (distance - start) / (stop - start))
        ahead.append((a[0] + part * (b[0] - a[0]), a[1] + part * (b[1] - a[1])))
        if stop >= distance:
            break
    else:
        return "no_way_on_to_the_node"
    node = net.attributes[road]["to"]
    own = {inner for lane in net.edges[road] for _, via in net.onward.get(lane, ()) for inner in _inner(net, via)}
    others = [LineString(net.lanes[lane].shape) for lane in inner_lanes.get(node, ())
              if lane not in own and len(net.lanes[lane].shape) > 1]
    strips = []
    for lane in net.edges[road]:
        shape = net.lanes[lane].shape
        dx, dy = shape[-1][0] - end[0], shape[-1][1] - end[1]
        line = [(x + dx, y + dy) for x, y in ahead]
        if any(LineString(line).intersects(other) for other in others):
            return "another_stream_crosses_before_the_node"
        heading = _heading(*shape[-2:])
        # It begins a little before the end, so that the strip cuts through the edge of the junction.
        line.insert(0, (line[0][0] - 2 * math.cos(heading), line[0][1] - 2 * math.sin(heading)))
        strips.append(LineString(line).buffer(net.lanes[lane].rights[1] / 2 + 0.15, cap_style="flat", join_style="mitre"))
    return _Move(road, {net.attributes[road]["from"], node}, strip=unary_union(strips))


def _shape_without(shape: tuple[Point, ...], strips: Iterable[Any]) -> tuple[Point, ...] | None:
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    if len(shape) < 3:
        return None
    left = Polygon(shape).buffer(0).difference(unary_union(list(strips)))
    parts = list(getattr(left, "geoms", [left]))
    # A junction in two parts, or with a hole, is no junction.
    if len(parts) != 1 or left.is_empty or left.interiors:
        return None
    return tuple((x, y) for x, y in left.exterior.coords[:-1])


def _road_shape(net: SignalNet, edge_id: str) -> list[Point]:
    row = net.attributes[edge_id]
    if row.get("shape"):
        return list(_points(row["shape"]))
    return [net.junctions[row[end]][1] for end in ("from", "to")]


def _write_patches(net: SignalNet, moves: Collection[_Move], shapes: Mapping[str, tuple[Point, ...]], prefix: Path) -> list[str]:
    """The patch files for netconvert and the options that load them."""
    edges, links, signals, nodes = (ET.Element(tag) for tag in ("edges", "connections", "tlLogics", "nodes"))
    first_of: dict[str, str] = {}  # first piece of a joined road: the road
    for move in moves:
        if move.joined:
            line = _road_shape(net, move.road)
            for piece in move.joined:
                before = _road_shape(net, piece)
                line = before + line[math.dist(before[-1], line[0]) < SHAPE_TOLERANCE_M:]
                ET.SubElement(edges, "delete", id=piece)
            first_of[move.joined[-1]] = move.road
            road = ET.SubElement(edges, "edge", {"id": move.road, "from": net.attributes[move.joined[-1]]["from"],
                                                 "to": net.attributes[move.road]["to"], "shape": _text(line),
                                                 "endOffset": f"{move.end_offset:.6f}"})
            for index, lanes in enumerate(zip(*(net.edges[piece] for piece in (*move.joined[::-1], move.road)))):
                ways = dict.fromkeys(way for lane in lanes for way in net.lanes[lane].ways.split())
                if len(ways) > 1:
                    lane = ET.SubElement(road, "lane", index=str(index))
                    ET.SubElement(lane, "param", key="origId", value=" ".join(ways))
        elif move.strip is None:
            ET.SubElement(edges, "edge", id=move.road, endOffset=f"{move.end_offset:.6f}")
    # netconvert numbers the links of a signal anew when one of its roads is replaced, unless the signal is stated in full.
    joined = {move.road for move in moves if move.joined}
    stated = {row["tl"] for link, row in net.links.items() if "tl" in row and (link[0] in joined or link[2] in first_of)}
    for (signal, _), (program, *parts) in net.programs.items():
        if signal in stated:
            element = ET.SubElement(signals, *program)
            for part in parts:
                ET.SubElement(element, *part)
    for (start, from_lane, end, to_lane), row in net.links.items():
        link = {"from": start, "to": first_of.get(end, end), "fromLane": from_lane, "toLane": to_lane}
        if end in first_of:
            own = {key: value for key, value in row.items() if key not in {"dir", "state", "tl", "linkIndex", "linkIndex2"}}
            ET.SubElement(links, "connection", {**link, **own})
        if row.get("tl") in stated:
            ET.SubElement(signals, "connection", {**link, "tl": row["tl"], "linkIndex": row["linkIndex"]})
    for node, shape in sorted(shapes.items()):
        ET.SubElement(nodes, "node", id=node, shape=_text(shape))
    options = []
    for option, kind, root in (("--node-files", "nod", nodes), ("--edge-files", "edg", edges),
                               ("--connection-files", "con", links), ("--tllogic-files", "tll", signals)):
        path = prefix.with_name(f"{prefix.name}.{kind}.xml")
        path.unlink(missing_ok=True)
        if len(root):
            ET.indent(root)
            path.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
            options += [option, str(path)]
    return options


def _moved_shapes(before: SignalNet, after: SignalNet) -> set[str]:
    """The junctions of both nets whose polygon netconvert drew anew."""
    def same(one: tuple[Point, ...], other: tuple[Point, ...]) -> bool:
        return len(one) == len(other) and all(math.dist(a, b) <= SHAPE_TOLERANCE_M for a, b in zip(one, other))

    return {node for node, (_, _, shape) in before.junctions.items()
            if node in after.junctions and len(shape) > 2 and not same(shape, after.junctions[node][2])}


def _lanes_part(before: SignalNet, after: SignalNet, move: _Move) -> bool:
    """Whether a lane of a moved road did not make the move, or begins elsewhere. The end is measured on the middle lane, and
    netconvert can cut the other lanes at another edge of the junction."""
    first = move.joined[-1] if move.joined else move.road
    lanes = [[net.lanes[lane].shape for lane in net.edges[edge_id]]
             for net, edge_id in ((before, first), (before, move.road), (after, move.road))]
    made = [math.dist(old[-1], new[-1]) for old, new in zip(lanes[1], lanes[2])]
    signalled = before.signalled_car_lanes(move.road)
    middle = made[before.lanes[signalled[len(signalled) // 2]].index]
    return (any(abs(shift - middle) > LANE_TOLERANCE_M for shift in made)
            or any(math.dist(old[0], new[0]) > START_TOLERANCE_M for old, new in zip(lanes[0], lanes[2])))


def _loop_place(net: SignalNet, lane_id: str) -> tuple[str, float] | None:
    """The lane on which SUMO puts the loop of an actuated signal that serves ``lane_id``, and its place on that lane.

    The rule of MSActuatedTrafficLightLogic::init (SUMO 1.27.1): 2 s of driving before the end of the lane, or less where
    the shortest green is short. A lane that is too short sends it back over the only lane that leads into it, until a
    lane has several or a signal lies between. A walking area counts as such a lane."""
    lane = net.lanes[lane_id]
    rows = [net.links[net._link(lane_id, other)] for other, _ in net.onward.get(lane_id, ())]
    greens = []
    gap, passing = 2.0, 1.9
    for (signal, _), ((_, program), *parts) in net.programs.items():
        numbers = [int(row["linkIndex"]) for row in rows if row.get("tl") == signal]
        if not numbers or program.get("type") != "actuated":
            continue
        for tag, part in parts:
            if tag == "param":
                gap = float(part["value"]) if part.get("key") == "detector-gap" else gap
                passing = float(part["value"]) if part.get("key") == "passing-time" else passing
            elif tag == "phase" and any(part["state"][number] in "Gg" for number in numbers):
                shortest = float(part.get("minDur", part["duration"]))
                if shortest != float(part.get("maxDur", part["duration"])):
                    greens.append(shortest)
    if not greens:
        return None
    bicycles = lane.rights[0] - {"pedestrian"} == {"bicycle"}
    speed, vehicle_m = (20 / 3.6, 2.1) if bicycles else (lane.rights[2], 7.5)
    place = lane.length - min(gap * speed, (min(greens) / passing + 0.5) * vehicle_m)
    while place < 0 and len(net.feeders.get(lane_id, ())) == 1:
        before, signal_between = net.feeders[lane_id][0]
        entry = before
        while entry in net.inner and net.feeders.get(entry):
            entry, signal_between = net.feeders[entry][0]
        if signal_between:
            break
        lane_id = before
        place += net.lanes[lane_id].length
    return lane_id, max(place, 0.0)


def _loses_a_loop(net: SignalNet, road: str) -> bool:
    """Whether a loop for a lane of the road lies where the vehicles of that lane, or cars on a car lane, do not drive."""
    for lane_id in net.edges[road]:
        lane = net.lanes[lane_id]
        vehicles = lane.rights[0] - {"pedestrian", "wheelchair"}
        place = _loop_place(net, lane_id) if vehicles else None
        if place is not None:
            there = net.lanes[place[0]]
            if (lane.car and not there.car) or not vehicles & there.rights[0]:
                return True
    return False


def _harm(before: SignalNet, after: SignalNet, moves: Mapping[str, _Move]) -> list[tuple[str, set[str]]]:
    """What the net after the moves has lost or changed besides them: the reason and the junctions where it shows."""
    piece_of = {piece: move.road for move in moves.values() for piece in move.joined}
    first_of = {move.joined[-1]: move.road for move in moves.values() if move.joined}
    found: list[tuple[str, set[str]]] = []

    def ends(edge_id: str) -> set[str]:
        net = before if edge_id in before.attributes else after
        return {net.attributes[edge_id]["from"], net.attributes[edge_id]["to"]}

    for edge_id in before.edges.keys() - after.edges.keys() - piece_of.keys() | after.edges.keys() - before.edges.keys():
        found.append(("a_road_is_lost_or_new", ends(edge_id)))
    for edge_id in before.edges.keys() & after.edges.keys():
        rights = [[net.lanes[lane].rights for lane in net.edges[edge_id]] for net in (before, after)]
        if rights[0] != rights[1]:
            found.append(("lanes_change", ends(edge_id)))
        if edge_id not in moves and abs(before.length(edge_id) - after.length(edge_id)) > LENGTH_TOLERANCE_M:
            found.append(("another_road_changes_its_length", ends(edge_id)))
    links = {}
    for (start, from_lane, end, to_lane), row in before.links.items():
        # The link between two joined pieces is the only one that may go.
        if start in piece_of and piece_of[start] in (end, piece_of.get(end)):
            continue
        links[start, from_lane, first_of.get(end, end), to_lane] = row
    kept = ("tl", "linkIndex", "state", "allow", "disallow")
    for link in links.keys() | after.links.keys():
        old, new = links.get(link), after.links.get(link)
        if old is None or new is None or any(old.get(key) != new.get(key) for key in kept):
            found.append(("connections_change", ends(link[0]) & ends(link[2]) or ends(link[0])))
    for key in before.programs.keys() | after.programs.keys():
        if before.programs.get(key) != after.programs.get(key):
            found.append(("signal_programs_change", {link_ends for link, row in before.links.items() if row.get("tl") == key[0]
                                                     for link_ends in ends(link[0]) & ends(link[2])}))
    between_pieces = {before.attributes[piece]["to"] for piece in piece_of}
    for node in after.right_of_way.keys() - between_pieces:
        if before.right_of_way.get(node) != after.right_of_way[node]:
            found.append(("right_of_way_changes", {node}))
    for node in before.crossings.keys() | after.crossings.keys():
        if len(before.crossings.get(node, ())) != len(after.crossings.get(node, ())):
            found.append(("pedestrian_crossings_change", {node}))
    return found


def _plan(net: SignalNet, rows: list[dict[str, Any]]) -> dict[str, _Move]:
    """A move for every road the rule speaks for; the rows of the others get their state and reason."""
    turns: dict[str, dict[str, list[Link]]] = {"in": {}, "out": {}}
    for link in net.links:
        turns["out"].setdefault(link[0], []).append(link)
        turns["in"].setdefault(link[2], []).append(link)
    inner_lanes: dict[str, list[str]] = {}
    for lane_id, lane in net.lanes.items():
        if lane_id.startswith(":") and (lane.car or lane.edge in net.crossings.get(_junction_of(lane.edge), ())):
            inner_lanes.setdefault(_junction_of(lane.edge), []).append(lane_id)
    moves = {}
    for row in rows:
        row["length_before_m"] = row["length_after_m"] = round(net.length(row["road"]), 2)
        if row["reasons"]:
            row["state"] = "silent"
        elif abs(row["move_m"]) <= AT_THE_NODE_M:
            row["state"] = "in_place"
        elif round(abs(row["move_m"]), 1) < MIN_MOVE_M:
            row.update(state="not_moved", reasons=["move_under_3_m"])
        else:
            planned = (_plan_back(net, row["road"], -row["move_m"], turns) if row["move_m"] < 0
                       else _plan_forward(net, row["road"], row["move_m"], inner_lanes))
            if isinstance(planned, str):
                row.update(state="not_built", reasons=[planned])
            else:
                row["state"] = "moved"
                moves[row["road"]] = planned
    return moves


def end_roads_at_signal_nodes(
    *, net_file: Path, osm_file: Path, output_dir: Path, netconvert_binary: str = "netconvert", sumo_binary: str = "sumo",
    timeout_seconds: float = 600.0, command_runner: Callable[..., Any] = run_command,
) -> dict[str, Any]:
    """Write a net whose signalled roads end at the signal nodes of ``osm_file``, and a report with a row for each road.

    ``net_file`` in the report is the net to go on with: the new one (``measured``), or the one given where the rule
    has nothing to build (``no_effect``) or where netconvert or a check failed (``blocked``). No input is changed.
    """
    source, osm_file, output = Path(net_file).resolve(strict=True), Path(osm_file).resolve(strict=True), Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "status": "blocked", "net_file": str(source),
        "inputs": {"net_file": {"path": str(source), "sha256": file_sha256(source)},
                   "osm_file": {"path": str(osm_file), "sha256": file_sha256(osm_file)}},
        "compile_count": 0, "claim_boundary": WHAT_IS_KNOWN}
    report_file = output / "stop_lines.json"

    def finish(**result: Any) -> dict[str, Any]:
        report.update(result)
        report["report_file"] = str(report_file)
        write_json_atomic(report_file, report)
        return report

    net = read_signal_net(source)
    if net.projection == "!":
        return finish(reason="network_has_no_projection", roads=[])
    rows = stop_line_moves(net, osm_file)
    moves = _plan(net, rows)
    state_of = {row["road"]: row for row in rows}

    def not_built(road: str, reason: str) -> None:
        moves.pop(road)
        state_of[road].update(state="not_built", reasons=[reason])

    def shapes_for(drawn_anew: set[str]) -> dict[str, tuple[Point, ...]]:
        """The polygons to state: as before, without the strips of the roads that move forward."""
        shapes = {node: net.junctions[node][2] for node in drawn_anew}
        strips: dict[str, list[str]] = {}
        for road, move in moves.items():
            if move.strip is not None:
                strips.setdefault(net.attributes[road]["to"], []).append(road)
        for node, roads in strips.items():
            shape = _shape_without(net.junctions[node][2], [moves[road].strip for road in roads])
            if shape is None:
                for road in roads:
                    not_built(road, "junction_would_fall_apart")
            else:
                shapes[node] = shape
        return shapes

    def result_rows() -> dict[str, Any]:
        for row in rows:
            if row["move_m"] is not None:
                row["move_m"] = round(row["move_m"], 2)
        return {"roads": rows, "counts": dict(sorted(Counter(row["state"] for row in rows).items())),
                "reasons": dict(Counter(reason for row in rows for reason in row["reasons"]).most_common())}

    def blocked(reason: str, **detail: Any) -> dict[str, Any]:
        for road in list(moves):
            not_built(road, reason)
        return finish(reason=reason, **detail, **result_rows())

    staged, target = output / "staged.net.xml", output / f"{source.name.removesuffix('.net.xml')}_stop_lines.net.xml"
    drawn_anew: set[str] = set()
    while moves:
        if report["compile_count"] == COMPILE_LIMIT:
            staged.unlink(missing_ok=True)
            return blocked("checks_still_fail_after_the_last_compile")
        shapes = shapes_for(drawn_anew)
        if not moves:
            break
        command = [netconvert_binary, "--sumo-net-file", str(source), *_write_patches(net, moves.values(), shapes, output / "stop_lines"),
                   "--offset.disable-normalization", "true", "--precision", "6", "--output-file", str(staged)]
        staged.unlink(missing_ok=True)
        done = command_runner(command, cwd=output, timeout_seconds=timeout_seconds)
        done = done.to_dict() if hasattr(done, "to_dict") else dict(done)
        report.update(command=command, compile_count=report["compile_count"] + 1)
        if done.get("returncode") != 0 or not staged.is_file():
            staged.unlink(missing_ok=True)
            return blocked("netconvert_did_not_write_the_net", returncode=done.get("returncode"),
                           stderr_tail=str(done.get("stderr") or done.get("error") or "")[-800:])
        built = read_signal_net(staged)
        new = _moved_shapes(net, built) - shapes.keys()
        if new:
            drawn_anew |= new
            continue
        failed: dict[str, str] = {}
        corrected = False
        after = {row["road"]: row for row in stop_line_moves(built, osm_file)}
        for road, move in moves.items():
            left = after.get(road)
            if left is not None and left["node"] == state_of[road]["node"] and abs(left["move_m"]) <= END_TOLERANCE_M:
                if _lanes_part(net, built, move):
                    failed[road] = "lanes_do_not_move_together"
                elif _loses_a_loop(built, road):
                    failed[road] = "signal_loop_where_no_car_drives"
                continue
            # Short pieces that overlap measure longer than the one road they become.
            if (left is not None and left["node"] == state_of[road]["node"] and move.joined and not move.corrected
                    and move.end_offset - left["move_m"] > 0):
                move.end_offset -= left["move_m"]
                move.corrected = corrected = True
            else:
                failed[road] = "end_does_not_reach_the_node"
        unexplained = []
        harm = [([road for road, move in moves.items() if move.junctions & places], reason, sorted(places))
                for reason, places in _harm(net, built, moves)]
        # What one road alone can have done is taken back first; it may explain the rest.
        for near, reason, places in sorted(harm, key=lambda row: (len(row[0]), row)):
            if not near:
                unexplained.append({"reason": reason, "junctions": places})
            elif not failed.keys() & near:
                # A road that only ends earlier changes nothing at the junction: the others are taken back first.
                reshaped = [road for road in near if moves[road].joined or moves[road].strip is not None]
                failed.update(dict.fromkeys(reshaped or near, reason))
        if unexplained and not failed:
            staged.unlink(missing_ok=True)
            return blocked("the_net_changes_elsewhere", elsewhere=unexplained[:20])
        if not failed and not corrected:
            load = run_sumo_load_audit(net_file=staged, output_dir=output / "sumo-load", sumo_binary=sumo_binary,
                                       timeout_seconds=timeout_seconds, command_runner=command_runner)
            if load["status"] != "pass":
                staged.unlink(missing_ok=True)
                return blocked("sumo_does_not_load_the_net", sumo_load=load)
            for road, move in moves.items():
                state_of[road].update(length_after_m=round(built.length(road), 2), joined_pieces=move.joined)
            os.replace(staged, target)
            return finish(status="measured", net_file=str(target), net_file_sha256=file_sha256(target),
                          junctions_given_their_old_shape=len(drawn_anew), **result_rows())
        for road, reason in failed.items():
            not_built(road, reason)
        if failed:
            # The polygon is stated only where the moves that are left need it: a stated one can part roads that overlap.
            drawn_anew = set()
    staged.unlink(missing_ok=True)
    return finish(status="no_effect", reason="no_road_to_move", **result_rows())
