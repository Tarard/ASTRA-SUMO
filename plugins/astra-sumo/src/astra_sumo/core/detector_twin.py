"""Detector-count twin of any network: map detectors, fit demand to their counts, run SUMO and compare.

Inputs are two tables that any city can supply and a SUMO network:

``detectors.csv``  ``detector_id`` and either ``edge_id`` or ``lon``/``lat``. Optional ``heading_deg`` (compass
                   direction of travel, 0 = north, 90 = east), ``lane_index`` (blank: the detector counts every
                   passenger lane of the edge), ``pos`` (metres from the start of the edge) and ``toward_name``
                   (a street the counted traffic drives toward).
``counts.csv``     ``detector_id``, ``begin``, ``end`` (seconds), ``count``. An interval without a row is unknown,
                   not zero.

A detector given by coordinates is bound to the nearest passenger edge within ``max_snap_distance_m`` whose
direction agrees with ``heading_deg``. Without a heading a second edge about as near makes the direction
undecidable unless ``toward_name`` is clearly nearer downstream of one of them: otherwise the row is written as
``needs_review`` and takes no part until a person adds ``edge_id`` or ``heading_deg``. Only counts that cover all passenger lanes of an edge constrain the demand; a detector on part of
an edge is still measured and compared.

The result says how well simulated detector counts match the observed ones under the fitted routes. It does not
establish origins and destinations, signal timing or the correctness of the network.
"""
from __future__ import annotations

import gzip
import heapq
import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .artifact_io import write_json_atomic
from .detector_demand import (
    CandidateRoute,
    Detector,
    boundary_edges,
    build_boundary_routes,
    build_detector_anchored_routes,
    merge_routes,
    read_csv_rows,
    read_net,
    route_rows,
    safe_id,
    summarize_comparison,
    write_csv,
)
from .detector_demand_replay import run_point_detector_demand
from .digests import file_sha256
from .route_sampler import run_route_sampler

SCHEMA = "astra.detector-twin/v1"
MAPPING_FIELDS = ["detector_id", "edge_id", "lane_indices", "pos", "full_cross_section", "mapping_status",
                  "mapping_reason", "distance_m", "heading_error_deg", "lon", "lat", "heading_deg"]
# Wide enough for a heading that only names the direction of travel roughly; the opposite direction is 180 away.
MAX_HEADING_ERROR_DEG = 60.0
# Two carriageways of one road lie a few metres apart: a second edge this much further away is still a candidate.
AMBIGUOUS_DISTANCE_M = 8.0
# A street named as the direction of travel is looked for this far downstream, and must be this much nearer from
# one candidate than from any other.
TOWARD_SEARCH_M = 2000.0
TOWARD_MARGIN_M = 150.0
# About the saturation flow of one lane: more departures than this on an edge cannot enter the network in time.
INSERTION_VEHICLES_PER_LANE_HOUR = 1800.0
# Local routes of a detector start and end between these distances from it.
LOCAL_MIN_M = 150.0
# Urban signal cycles stay below about two minutes; a longer one usually comes from too many junctions joined
# into one program.
LONG_CYCLE_S = 180.0
LOCAL_REACH_M = 1000.0
LOCAL_ROUTES_PER_DETECTOR = 40


@dataclass(frozen=True)
class MappedDetector:
    detector_id: str
    edge_id: str
    lane_indices: tuple[int, ...]
    pos: float
    full_cross_section: bool
    mapping_status: str  # active, needs_review or unmapped
    mapping_reason: str
    distance_m: float | None = None
    heading_error_deg: float | None = None
    lon: str = ""
    lat: str = ""
    heading_deg: str = ""

    def row(self) -> dict[str, object]:
        return {"detector_id": self.detector_id, "edge_id": self.edge_id,
                "lane_indices": " ".join(str(index) for index in self.lane_indices), "pos": f"{self.pos:.2f}",
                "full_cross_section": "true" if self.full_cross_section else "false",
                "mapping_status": self.mapping_status, "mapping_reason": self.mapping_reason,
                "distance_m": "" if self.distance_m is None else f"{self.distance_m:.2f}",
                "heading_error_deg": "" if self.heading_error_deg is None else f"{self.heading_error_deg:.1f}",
                "lon": self.lon, "lat": self.lat, "heading_deg": self.heading_deg}


def _number(value: str | None, name: str, detector_id: str) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    number = float(text)
    if not math.isfinite(number):
        raise ValueError(f"detector {detector_id!r}: {name} must be finite")
    return number


def _passenger_lanes(edge: Any) -> list[Any]:
    return [lane for lane in edge.getLanes() if lane.allows("passenger")]


def _heading_at(shape: list[tuple[float, float]], offset: float) -> float:
    """Compass heading in degrees of a polyline at a distance from its start."""
    travelled = 0.0
    for (x1, y1), (x2, y2) in zip(shape, shape[1:]):
        length = math.hypot(x2 - x1, y2 - y1)
        if length > 0 and travelled + length >= offset:
            return math.degrees(math.atan2(x2 - x1, y2 - y1)) % 360.0
        travelled += length
    (x1, y1), (x2, y2) = shape[-2], shape[-1]
    return math.degrees(math.atan2(x2 - x1, y2 - y1)) % 360.0


def _heading_error(first: float, second: float) -> float:
    return abs((first - second + 180.0) % 360.0 - 180.0)


class _LaneIndex:
    """Nearest passenger lanes of a network around a point."""

    def __init__(self, net: Any) -> None:
        from shapely import STRtree
        from shapely.geometry import LineString

        self.lanes = [lane for edge in net.getEdges(withInternal=False) for lane in _passenger_lanes(edge)]
        self.lines = [LineString([point[:2] for point in lane.getShape()]) for lane in self.lanes]
        self.tree = STRtree(self.lines)

    def edges_near(self, x: float, y: float, radius: float) -> list[tuple[float, float, Any, float]]:
        """(distance, heading, edge, position on the lane) of each passenger edge within the radius, nearest first."""
        from shapely.geometry import Point

        point = Point(x, y)
        best: dict[str, tuple[float, float, Any, float]] = {}
        for index in self.tree.query(point.buffer(radius)):
            line, lane = self.lines[int(index)], self.lanes[int(index)]
            distance = float(line.distance(point))
            edge = lane.getEdge()
            if distance <= radius and (edge.getID() not in best or distance < best[edge.getID()][0]):
                offset = float(line.project(point))
                # The offset is along the lane shape; SUMO positions use the lane length.
                best[edge.getID()] = (distance, _heading_at(list(line.coords), offset), edge,
                                      offset * lane.getLength() / max(line.length, 1e-9))
        return sorted(best.values(), key=lambda item: (item[0], item[2].getID()))


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9äöüéèàß]", "", name.lower().replace("str.", "strasse").replace("straße", "strasse"))


def street_names_from_osm(osm_file: Path) -> dict[str, str]:
    """OSM way id to street name, for networks whose edges carry the way id but no name."""
    names: dict[str, str] = {}
    opener = gzip.open if osm_file.suffix == ".gz" else open
    with opener(osm_file, "rb") as handle:
        for _event, element in ET.iterparse(handle, events=("end",)):
            if element.tag == "way":
                name = next((tag.get("v", "") for tag in element.findall("tag") if tag.get("k") == "name"), "")
                if name:
                    names[element.get("id", "")] = name
                element.clear()
    return names


def _edge_name(edge: Any, names: dict[str, str]) -> str:
    way = re.match(r"-?(\d+)", edge.getID())
    return _name_key(edge.getName() or names.get(edge.getID()) or (names.get(way.group(1), "") if way else ""))


def _reach_of_name(net: Any, start: Any, toward: str, names: dict[str, str]) -> float:
    """Metres driven from the end of an edge to the nearest street of that name, or infinity."""
    seen, queue = {start.getID()}, [(0.0, start.getID())]
    while queue:
        travelled, edge_id = heapq.heappop(queue)
        edge = net.getEdge(edge_id)
        if edge_id != start.getID() and _edge_name(edge, names) == toward:
            return travelled
        if travelled > TOWARD_SEARCH_M:
            continue
        for following in edge.getOutgoing():
            if following.getID() not in seen and following.allows("passenger"):
                seen.add(following.getID())
                heapq.heappush(queue, (travelled + following.getLength(), following.getID()))
    return math.inf


def _follows(first: Any, second: Any) -> bool:
    """Two edges of one road in one direction: one continues into the other or both are pieces of one way."""
    way = [re.match(r"-?\d+", edge.getID()) for edge in (first, second)]
    return (second in first.getOutgoing() or first in second.getOutgoing()
            or (way[0] is not None and way[1] is not None and way[0].group(0) == way[1].group(0)))


def _choose_edge(net: Any, candidates: list[tuple[float, float, Any, float]], toward: str,
                 names: dict[str, str]) -> tuple[tuple[float, float, Any, float] | None, str]:
    """The candidate a detector without a heading belongs to and why, or None and why a person must decide.

    Candidates are sorted by distance. Edges heading the other way are decided by the named street; several
    pieces of one road in one direction are not an ambiguity; two different roads in one direction are.
    """
    def nearer(groups: list[list[tuple[float, float, Any, float]]]) -> list[tuple[float, float, Any, float]] | None:
        if not toward or any(_edge_name(item[2], names) == toward for group in groups for item in group):
            return None  # no name, or the detector stands on the named street itself
        reach = [min(_reach_of_name(net, item[2], toward, names) for item in group) for group in groups]
        order = sorted(range(len(groups)), key=reach.__getitem__)
        if math.isinf(reach[order[0]]) or reach[order[1]] - reach[order[0]] < TOWARD_MARGIN_M:
            return None
        return groups[order[0]]

    reason = "nearest_edge"
    same = [item for item in candidates if _heading_error(item[1], candidates[0][1]) <= MAX_HEADING_ERROR_DEG]
    other = [item for item in candidates if item not in same]
    if other:
        same = nearer([same, other])
        if same is None:
            return None, "direction_unknown_candidates"
        reason = "edge_leading_to_named_street"
    parallel = [item for item in same[1:] if not _follows(same[0][2], item[2])]
    if parallel:
        chosen = nearer([[same[0]], *[[item] for item in parallel]])
        if chosen is None:
            return None, "parallel_roads_candidates"
        return chosen[0], "edge_leading_to_named_street"
    return same[0], reason if len(same) == 1 else reason + "_of_consecutive_edges"


def map_detectors(net_file: Path, detector_rows: list[dict[str, str]], *, max_snap_distance_m: float = 20.0,
                  street_names: dict[str, str] | None = None) -> list[MappedDetector]:
    """Bind every detector row to an edge of the network, or say why it is not bound."""
    import sumolib

    net = sumolib.net.readNet(str(net_file), withInternal=False)
    names = street_names or {}
    index: _LaneIndex | None = None
    seen: set[str] = set()
    mapped: list[MappedDetector] = []
    for row in detector_rows:
        detector_id = (row.get("detector_id") or "").strip()
        if not detector_id:
            raise ValueError("every detector row needs a detector_id")
        if safe_id(detector_id) in seen:
            raise ValueError(f"detector id {detector_id!r} is not unique")
        seen.add(safe_id(detector_id))
        lon, lat = _number(row.get("lon"), "lon", detector_id), _number(row.get("lat"), "lat", detector_id)
        heading = _number(row.get("heading_deg"), "heading_deg", detector_id)
        position = _number(row.get("pos"), "pos", detector_id)
        lane_text = (row.get("lane_index") or row.get("lane_indices") or "").replace(";", " ").split()
        source = {"lon": (row.get("lon") or "").strip(), "lat": (row.get("lat") or "").strip(),
                  "heading_deg": (row.get("heading_deg") or "").strip()}

        def unmapped(status: str, reason: str, **found: Any) -> MappedDetector:
            return MappedDetector(detector_id, "", (), 0.0, False, status, reason, **found, **source)

        edge_id = (row.get("edge_id") or "").strip()
        distance = heading_error = None
        if edge_id:
            if not net.hasEdge(edge_id):
                mapped.append(unmapped("unmapped", "edge_not_in_network"))
                continue
            edge = net.getEdge(edge_id)
            reason = "edge_given"
        elif lon is None or lat is None:
            mapped.append(unmapped("unmapped", "no_edge_and_no_coordinates"))
            continue
        else:
            index = index or _LaneIndex(net)
            x, y = net.convertLonLat2XY(lon, lat)
            near = index.edges_near(float(x), float(y), max_snap_distance_m)
            if heading is not None:
                near = [item for item in near if _heading_error(item[1], heading) <= MAX_HEADING_ERROR_DEG]
            if not near:
                mapped.append(unmapped("unmapped", "no_passenger_edge_within_distance" if heading is None
                                       else "no_passenger_edge_within_distance_and_heading"))
                continue
            distance, lane_heading, edge, snapped = near[0]
            if heading is None:
                rivals = [item for item in near[1:] if item[0] <= distance + AMBIGUOUS_DISTANCE_M]
                chosen, reason = _choose_edge(net, [near[0], *rivals], _name_key(row.get("toward_name") or ""), names)
                if chosen is None:
                    mapped.append(unmapped("needs_review", reason + ":" + " ".join(
                        item[2].getID() for item in [near[0], *rivals[:4]]), distance_m=distance))
                    continue
                distance, _lane_heading, edge, snapped = chosen
            else:
                heading_error = _heading_error(lane_heading, heading)
                reason = "nearest_edge_with_heading"
            position = snapped if position is None else position
        lanes = _passenger_lanes(edge)
        if not lanes:
            mapped.append(unmapped("unmapped", "edge_has_no_passenger_lane"))
            continue
        available = {lane.getIndex() for lane in lanes}
        chosen = tuple(sorted(int(text) for text in lane_text)) if lane_text else tuple(sorted(available))
        if not set(chosen) <= available:
            mapped.append(unmapped("unmapped", "lane_index_is_not_a_passenger_lane_of_the_edge"))
            continue
        shortest = min(lane.getLength() for lane in lanes if lane.getIndex() in chosen)
        position = shortest / 2.0 if position is None else position
        position = min(max(position, 0.1), max(shortest - 0.1, 0.1))
        mapped.append(MappedDetector(detector_id, edge.getID(), chosen, position, set(chosen) == available, "active",
                                     reason, distance, heading_error, **source))
    return mapped


def read_detector_mapping_file(path: Path) -> list[MappedDetector]:
    """A mapping written by ``write_detector_mapping_file``, possibly corrected by a person."""
    mapped = []
    for row in read_csv_rows(path):
        status = (row.get("mapping_status") or "").strip()
        if status not in {"active", "needs_review", "unmapped"}:
            raise ValueError(f"detector {row.get('detector_id')!r}: mapping_status must be active, needs_review or unmapped")
        mapped.append(MappedDetector(
            (row.get("detector_id") or "").strip(), (row.get("edge_id") or "").strip(),
            tuple(sorted(int(text) for text in (row.get("lane_indices") or "").split())), float(row.get("pos") or 0.0),
            (row.get("full_cross_section") or "").strip().lower() == "true", status,
            (row.get("mapping_reason") or "").strip(), lon=row.get("lon") or "", lat=row.get("lat") or "",
            heading_deg=row.get("heading_deg") or ""))
    return mapped


def write_detector_mapping_file(path: Path, mapped: list[MappedDetector]) -> None:
    write_csv(path, [item.row() for item in mapped], MAPPING_FIELDS)


def _check_mapping(net_file: Path, mapped: list[MappedDetector]) -> None:
    """A reviewed mapping must still name passenger lanes of this network."""
    import sumolib

    net = sumolib.net.readNet(str(net_file), withInternal=False)
    for item in mapped:
        if item.mapping_status != "active":
            continue
        if not net.hasEdge(item.edge_id):
            raise ValueError(f"detector {item.detector_id!r}: edge {item.edge_id!r} is not in the network")
        lanes = {lane.getIndex(): lane for lane in _passenger_lanes(net.getEdge(item.edge_id))}
        if not item.lane_indices or not set(item.lane_indices) <= set(lanes):
            raise ValueError(f"detector {item.detector_id!r}: lane_indices must be passenger lanes of {item.edge_id!r}")
        if item.full_cross_section != (set(item.lane_indices) == set(lanes)):
            raise ValueError(f"detector {item.detector_id!r}: full_cross_section does not match its lanes")
        if not 0 < item.pos < min(lanes[index].getLength() for index in item.lane_indices):
            raise ValueError(f"detector {item.detector_id!r}: pos is outside its lanes")


def read_counts(path: Path, *, begin: int | None, end: int | None) -> dict[str, Any]:
    """Observed counts per detector and bin inside the window, and the one bin width they share."""
    rows: dict[tuple[str, int, int], int] = {}
    outside = 0
    for number, row in enumerate(read_csv_rows(path), start=2):
        detector_id = (row.get("detector_id") or "").strip()
        try:
            row_begin, row_end, count = float(row["begin"]), float(row["end"]), float(row["count"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"counts line {number}: begin, end and count must be numbers") from error
        if not detector_id or not all(value.is_integer() for value in (row_begin, row_end, count)) \
                or row_end <= row_begin or count < 0 or row_begin < 0:
            raise ValueError(f"counts line {number}: need a detector_id, whole seconds with end > begin, count >= 0")
        key = (detector_id, int(row_begin), int(row_end))
        if key in rows:
            raise ValueError(f"counts line {number}: second row for detector {detector_id!r} and this interval")
        rows[key] = int(count)
    if not rows:
        raise ValueError("counts file has no rows")
    window_begin = min(key[1] for key in rows) if begin is None else int(begin)
    window_end = max(key[2] for key in rows) if end is None else int(end)
    inside = {}
    for key, count in rows.items():
        if key[1] >= window_begin and key[2] <= window_end:
            inside[key] = count
        else:
            outside += 1
    widths = {key[2] - key[1] for key in inside}
    if len(widths) != 1:
        raise ValueError(f"counts inside the window must share one interval length, found {sorted(widths)}")
    interval = widths.pop()
    if window_end <= window_begin or (window_end - window_begin) % interval \
            or any((key[1] - window_begin) % interval for key in inside):
        raise ValueError("the window must be a whole number of count intervals and every row must start on one")
    return {"counts": inside, "begin": window_begin, "end": window_end, "interval": interval,
            "rows_outside_window": outside}


def edge_constraints(mapped: list[MappedDetector], counts: dict[tuple[str, int, int], int], *,
                     passenger_lanes: dict[str, set[int]]) -> tuple[dict[tuple[int, int, str], int], dict[str, str]]:
    """Edge totals that the counts fully determine, and the role of every active detector.

    Role ``fit``: the detector, alone or with the other lane detectors of its edge, counts every passenger lane,
    so its bins constrain the demand. Role ``compare_only``: it is measured and compared but constrains nothing.
    """
    by_edge: dict[str, list[MappedDetector]] = defaultdict(list)
    for item in mapped:
        if item.mapping_status == "active":
            by_edge[item.edge_id].append(item)
    roles: dict[str, str] = {}
    members_by_edge: dict[str, list[str]] = {}
    for edge_id, items in by_edge.items():
        items = sorted(items, key=lambda item: item.detector_id)
        full = [item for item in items if item.full_cross_section]
        partial = [item for item in items if not item.full_cross_section]
        covered = [index for item in partial for index in item.lane_indices]
        if full:
            members = [full[0].detector_id]
        elif len(covered) == len(set(covered)) and set(covered) == passenger_lanes[edge_id]:
            members = [item.detector_id for item in partial]
        else:
            members = []
        members_by_edge[edge_id] = members
        for item in items:
            roles[item.detector_id] = "fit" if item.detector_id in members else "compare_only"
    bins = sorted({(key[1], key[2]) for key in counts})
    constraints: dict[tuple[int, int, str], int] = {}
    for edge_id, members in members_by_edge.items():
        for row_begin, row_end in bins:
            values = [counts.get((detector_id, row_begin, row_end)) for detector_id in members]
            if members and all(value is not None for value in values):  # an unknown bin constrains nothing
                constraints[(row_begin, row_end, edge_id)] = sum(values)
    return constraints, roles


def _write_edge_data(path: Path, constraints: dict[tuple[int, int, str], int], *, begin: int, end: int,
                     interval: int) -> None:
    root = ET.Element("data")
    for row_begin in range(begin, end, interval):
        element = ET.SubElement(root, "interval", id=f"counts_{row_begin}", begin=str(row_begin),
                                end=str(row_begin + interval))
        for (first, _last, edge_id), count in sorted(constraints.items()):
            if first == row_begin:
                ET.SubElement(element, "edge", id=edge_id, count=str(count))
    tree = ET.ElementTree(root)
    ET.indent(tree, space="    ")
    tree.write(path, encoding="utf-8", xml_declaration=True)


def _write_loops(path: Path, mapped: list[MappedDetector], *, interval: int) -> dict[str, list[str]]:
    """One E1 loop per counted lane; the loops of a detector are summed under its id."""
    root = ET.Element("additional")
    groups: dict[str, list[str]] = {}
    for item in sorted(mapped, key=lambda item: item.detector_id):
        if item.mapping_status != "active":
            continue
        for lane_index in item.lane_indices:
            loop_id = f"{safe_id(item.detector_id)}__lane{lane_index}"
            groups.setdefault(safe_id(item.detector_id), []).append(loop_id)
            ET.SubElement(root, "inductionLoop", id=loop_id, lane=f"{item.edge_id}_{lane_index}", pos=f"{item.pos:.2f}",
                          period=str(interval), file="field-counts.xml")
    tree = ET.ElementTree(root)
    ET.indent(tree, space="    ")
    tree.write(path, encoding="utf-8", xml_declaration=True)
    return groups


def _tree(start: str, following: dict[str, set[str]], lengths: dict[str, float], reach_m: float) -> dict[str, tuple[float, str | None]]:
    """Shortest distance in metres and the previous edge for every edge within reach of the start."""
    found: dict[str, tuple[float, str | None]] = {start: (0.0, None)}
    queue = [(0.0, start)]
    while queue:
        travelled, edge_id = heapq.heappop(queue)
        if travelled > found[edge_id][0] or travelled > reach_m:
            continue
        for neighbour in sorted(following.get(edge_id, ())):
            distance = travelled + lengths.get(neighbour, 0.0)
            if neighbour in lengths and (neighbour not in found or distance < found[neighbour][0]):
                found[neighbour] = (distance, edge_id)
                heapq.heappush(queue, (distance, neighbour))
    return found


def build_local_routes(detector_edges: dict[str, str], connections: dict[str, set[str]], lengths: dict[str, float], *,
                       reach_m: float = LOCAL_REACH_M, per_detector: int = LOCAL_ROUTES_PER_DETECTOR) -> list[CandidateRoute]:
    """Routes through each detector that start and end on streets around it.

    Traffic of a city starts and ends everywhere, not only where the network was cut. Without these routes all
    demand has to enter at the few dead ends of the network, more than those edges can let in.
    """
    reverse: dict[str, set[str]] = defaultdict(set)
    for edge_id, targets in connections.items():
        for target in targets:
            reverse[target].add(edge_id)
    routes: list[CandidateRoute] = []
    for detector_id, edge_id in sorted(detector_edges.items()):
        def ends(tree: dict[str, tuple[float, str | None]]) -> list[list[str]]:
            far = sorted((distance, other) for other, (distance, _previous) in tree.items()
                         if distance >= LOCAL_MIN_M and other != edge_id)
            step = max(1, len(far) // per_detector)
            paths = []
            for _distance, other in far[::step][:per_detector]:
                path = [other]
                while tree[path[-1]][1] is not None:
                    path.append(tree[path[-1]][1])
                paths.append(path)  # from the far edge to the detector edge
            return paths

        before, after = ends(_tree(edge_id, reverse, lengths, reach_m)), ends(_tree(edge_id, connections, lengths, reach_m))
        if not before or not after:
            continue
        for number in range(max(len(before), len(after))):
            upstream, downstream = before[number % len(before)], after[(number * 7 + 3) % len(after)]
            edges_of_route = tuple([*upstream[:-1], edge_id, *reversed(downstream[:-1])])
            if len(set(edges_of_route)) == len(edges_of_route):
                routes.append(CandidateRoute(f"local_route_{safe_id(detector_id)}_{number:03d}", edges_of_route[0],
                                             edges_of_route[-1], edges_of_route))
    return routes


def _departures_over_capacity(demand_file: Path, net: Any, *, begin: int, interval: int) -> list[dict[str, object]]:
    """Edges and intervals where more vehicles depart than the passenger lanes of the edge can let in."""
    root = ET.parse(demand_file).getroot()
    routes = {route.get("id"): (route.get("edges") or "").split() for route in root.findall("route")}
    departing: dict[tuple[str, int], int] = defaultdict(int)
    for vehicle in root.findall("vehicle"):
        inline = vehicle.find("route")
        edges = routes.get(vehicle.get("route")) or (inline.get("edges", "").split() if inline is not None else [])
        if edges:
            departing[(edges[0], begin + int((float(vehicle.get("depart", "0")) - begin) // interval) * interval)] += 1
    over = []
    for (edge_id, interval_begin), vehicles in departing.items():
        lanes = len(_passenger_lanes(net.getEdge(edge_id)))
        if vehicles > lanes * INSERTION_VEHICLES_PER_LANE_HOUR * interval / 3600.0:
            over.append({"edge_id": edge_id, "begin": interval_begin, "vehicles": vehicles, "passenger_lanes": lanes})
    return sorted(over, key=lambda row: -int(row["vehicles"]))


def long_signal_cycles(net_file: Path, *, longer_than_s: float = LONG_CYCLE_S) -> list[dict[str, object]]:
    """Signal programs whose cycle is so long that their approaches queue whatever the demand is."""
    found = []
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "tlLogic":
            cycle = sum(float(phase.get("duration", "0")) for phase in element.findall("phase"))
            if cycle > longer_than_s:
                found.append({"tls_id": element.get("id", ""), "cycle_s": round(cycle),
                              "phases": len(element.findall("phase"))})
            element.clear()
        elif element.tag in {"edge", "junction", "connection"}:
            element.clear()
    return sorted(found, key=lambda row: -int(row["cycle_s"]))


class _Demand:
    """The fitted vehicles with departures that can be moved, each meant to cross its first counted edge at the
    time routeSampler gave it."""

    def __init__(self, route_file: Path, *, warmup: int) -> None:
        self.root = ET.parse(route_file).getroot()
        self.vehicles = self.root.findall("vehicle")
        self.meant = {vehicle.get("id"): float(vehicle.get("depart", "0")) + warmup for vehicle in self.vehicles}
        self.depart = dict(self.meant)

    def write(self, path: Path) -> None:
        for vehicle in self.vehicles:
            vehicle.set("depart", f"{max(0.0, self.depart[vehicle.get('id')]):.2f}")
            self.root.remove(vehicle)
        for vehicle in sorted(self.vehicles, key=lambda item: (float(item.get("depart")), item.get("id"))):
            self.root.append(vehicle)
        ET.ElementTree(self.root).write(path, encoding="utf-8", xml_declaration=True)

    def shift_by_lag(self, instant_file: Path, loop_of_trace: dict[str, str], fit_loops: set[str]) -> None:
        first: dict[str, float] = {}
        for _event, element in ET.iterparse(instant_file, events=("end",)):
            if element.tag == "instantOut":
                if element.get("state") == "leave" and loop_of_trace.get(element.get("id", "")) in fit_loops:
                    first.setdefault(element.get("vehID", ""), float(element.get("time", "0")))
                element.clear()
        for vehicle_id, crossed in first.items():
            if vehicle_id in self.depart:
                self.depart[vehicle_id] = max(0.0, self.depart[vehicle_id] - (crossed - self.meant[vehicle_id]))


def _fit_metrics(comparison_csv: Path, roles: dict[str, str]) -> dict[str, Any]:
    by_role: dict[str, list[dict[str, object]]] = {"fit": [], "compare_only": []}
    safe_roles = {safe_id(detector_id): role for detector_id, role in roles.items()}
    for row in read_csv_rows(comparison_csv):
        if row.get("measured_nVehContrib") in {None, "", "None"}:
            continue
        by_role[safe_roles[row["detector_id"]]].append(
            {"expected_total": row["expected_total"], "measured_nVehEntered": row["measured_nVehContrib"]})
    result = {}
    for role, rows in by_role.items():
        metrics = summarize_comparison(rows)
        metrics["bins"] = metrics.pop("edge_rows")
        result[role] = metrics
    return result


def run_detector_twin(*, net_file: Path, detectors_csv: Path | None, counts_csv: Path | None, output_dir: Path,
                      detector_mapping_csv: Path | None = None, begin: int | None = None, end: int | None = None,
                      max_snap_distance_m: float = 20.0, completion_seconds: int = 1800, seed: int = 42,
                      step_length: float = 1.0, max_routes: int = 5000, max_hops: int = 200,
                      route_sampler_optimize: str | None = None, sumo_binary: str = "sumo",
                      timeout_seconds: float = 3600.0, map_only: bool = False,
                      osm_file: Path | None = None, timing_rounds: int = 2) -> dict[str, Any]:
    """Run the stages in order into a new directory and return the report written to ``twin.manifest.json``.

    ``route_sampler_optimize`` is None for routeSampler's random sampling, which spreads the demand over many
    routes, or ``full`` for its linear program, which meets the counts with few routes and many vehicles on each.
    After the first run each vehicle's departure is moved by the time it missed its first counted edge, and the
    run is repeated ``timing_rounds`` times; the round with the smallest error is reported.
    """
    net_file = Path(net_file).resolve(strict=True)
    if counts_csv is None and not map_only:
        raise ValueError("counts_csv is required unless map_only is set")
    counts_csv = None if counts_csv is None else Path(counts_csv).resolve(strict=True)
    if (detectors_csv is None) == (detector_mapping_csv is None):
        raise ValueError("give detectors_csv, or a reviewed detector_mapping_csv, not both")
    table = Path(detectors_csv or detector_mapping_csv).resolve(strict=True)
    output_dir = Path(output_dir).resolve()
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError("output_dir must be new or empty")
    if completion_seconds <= 0 or max_snap_distance_m <= 0:
        raise ValueError("completion_seconds and max_snap_distance_m must be positive")
    output_dir.mkdir(parents=True, exist_ok=True)
    inputs = {name: {"path": str(path), "sha256": file_sha256(path)}
              for name, path in (("net_file", net_file), ("detectors", table), ("counts_csv", counts_csv))
              if path is not None}
    report: dict[str, Any] = {"schema": SCHEMA, "status": "blocked", "reason": "", "inputs": inputs, "stages": {},
                              "artifacts": {}, "warnings": []}
    manifest = output_dir / "twin.manifest.json"

    def finish(status: str, reason: str = "") -> dict[str, Any]:
        report.update(status=status, reason=reason)
        report["inputs_unchanged"] = all(file_sha256(Path(row["path"])) == row["sha256"] for row in inputs.values())
        report["claim_boundary"] = ("Simulated detector counts under routes fitted to the observed counts. Origins and "
                                    "destinations, signal timing and network correctness are not established.")
        report["artifacts"]["manifest"] = str(manifest)
        write_json_atomic(manifest, report)
        return report

    # Stage 1: detectors onto the network.
    if detector_mapping_csv is None:
        names = street_names_from_osm(Path(osm_file).resolve(strict=True)) if osm_file is not None else None
        mapped = map_detectors(net_file, read_csv_rows(table), max_snap_distance_m=max_snap_distance_m,
                               street_names=names)
    else:
        mapped = read_detector_mapping_file(table)
        _check_mapping(net_file, mapped)
    mapping_file = output_dir / "detector-mapping.csv"
    write_detector_mapping_file(mapping_file, mapped)
    active = [item for item in mapped if item.mapping_status == "active"]
    reasons: dict[str, int] = defaultdict(int)
    bound_by: dict[str, int] = defaultdict(int)
    for item in mapped:
        (bound_by if item.mapping_status == "active" else reasons)[item.mapping_reason.split(":")[0]] += 1
    report["artifacts"]["detector_mapping"] = str(mapping_file)
    report["stages"]["mapping"] = {
        "status": "measured" if active else "blocked", "detectors": len(mapped), "active": len(active),
        "needs_review": sum(item.mapping_status == "needs_review" for item in mapped),
        "unmapped": sum(item.mapping_status == "unmapped" for item in mapped), "not_active_reasons": dict(reasons),
        "active_bound_by": dict(bound_by),
        "source": "reviewed_mapping" if detector_mapping_csv is not None else "detectors_csv"}
    if not active:
        return finish("blocked", "no_active_detector")
    if map_only:
        return finish("measured", "mapping_only")

    # Stage 2: counts into edge constraints.
    window = read_counts(counts_csv, begin=begin, end=end)
    counts, interval = window["counts"], window["interval"]
    active_ids = {item.detector_id for item in active}
    known = {key: value for key, value in counts.items() if key[0] in active_ids}
    edges, connections = read_net(net_file)
    import sumolib

    net = sumolib.net.readNet(str(net_file), withInternal=False)
    lanes_of_edge = {edge_id: {lane.getIndex() for lane in _passenger_lanes(net.getEdge(edge_id))}
                     for edge_id in {item.edge_id for item in active}}
    constraints, roles = edge_constraints(active, known, passenger_lanes=lanes_of_edge)
    bins = (window["end"] - window["begin"]) // interval
    report["window"] = {"begin": window["begin"], "end": window["end"], "interval": interval,
                        "simulation_end": window["end"] + completion_seconds}
    report["stages"]["counts"] = {
        "status": "measured" if constraints else "blocked", "rows_in_window": len(counts),
        "rows_outside_window": window["rows_outside_window"],
        "rows_of_detectors_not_active": len(counts) - len(known),
        "detectors_with_counts": len({key[0] for key in known}),
        "unknown_detector_bins": len(active) * bins - len(known),
        "fit_detectors": sum(role == "fit" for role in roles.values()),
        "compare_only_detectors": sum(role == "compare_only" for role in roles.values()),
        "constrained_edges": len({key[2] for key in constraints}), "edge_constraints": len(constraints)}
    if not known:
        return finish("blocked", "no_count_of_an_active_detector_in_the_window")
    if not constraints:
        return finish("blocked", "no_detector_counts_a_full_cross_section")
    edge_data = output_dir / "edge-counts.xml"
    _write_edge_data(edge_data, constraints, begin=window["begin"], end=window["end"], interval=interval)
    expected_file = output_dir / "expected-counts.csv"
    edge_of = {item.detector_id: item.edge_id for item in active}
    write_csv(expected_file, [{"detector_id": key[0], "edge_id": edge_of[key[0]], "begin": key[1], "end": key[2],
                               "expected_total": value, "role": roles[key[0]]} for key, value in sorted(known.items())],
              ["detector_id", "edge_id", "begin", "end", "expected_total", "role"])
    report["artifacts"].update(edge_counts=str(edge_data), expected_counts=str(expected_file))

    # Stage 3: candidate routes through the detectors.
    anchors = [Detector(item.detector_id, "", "", item.edge_id, f"{item.edge_id}_{item.lane_indices[0]}", item.pos,
                        str(interval), "", "active") for item in active]
    missing_edges = sorted({item.edge_id for item in active} - set(edges))
    if missing_edges:
        return finish("blocked", "detector_edges_without_passenger_connections: " + " ".join(missing_edges[:10]))
    sources, sinks = boundary_edges(edges, connections)
    anchored = build_detector_anchored_routes(anchors, sources=sources, sinks=sinks, connections=connections,
                                              max_hops=max_hops)
    boundary = build_boundary_routes(sources=sources, sinks=sinks, connections=connections, max_routes=max_routes,
                                     max_hops=max_hops, min_edges=2)
    local = build_local_routes({item.detector_id: item.edge_id for item in active}, connections,
                               {edge_id: edge.length for edge_id, edge in edges.items()})
    routes = merge_routes([*anchored, *local], boundary, max_routes=max_routes)
    on_route = {edge_id for route in routes for edge_id in route.edges}
    unsupported = sorted(item.detector_id for item in active if item.edge_id not in on_route)
    candidates = output_dir / "route-candidates.csv"
    write_csv(candidates, route_rows(routes, edges),
              ["route_id", "source_edge", "sink_edge", "edge_count", "route_length", "edges"])
    report["artifacts"]["route_candidates"] = str(candidates)
    report["stages"]["route_support"] = {
        "status": "measured" if routes else "blocked", "sources": len(sources), "sinks": len(sinks),
        "routes": len(routes), "through_routes": len(anchored), "local_routes": len(local),
        "start_edges": len({route.edges[0] for route in routes}), "detectors_without_route": unsupported}
    if not routes:
        return finish("blocked", "no_candidate_route")
    if unsupported:
        report["warnings"].append(f"{len(unsupported)} active detectors lie on no candidate route; their counts cannot be met")

    # Stage 4: demand fitted to the edge constraints.
    fit = run_route_sampler(candidate_manifest_csv=candidates, edge_data_file=edge_data, output_dir=output_dir / "fit",
                            prefix="twin", begin=window["begin"], end=window["end"], interval=interval, seed=seed,
                            optimize=route_sampler_optimize, timeout_seconds=timeout_seconds)
    fitted = fit.get("status") in {"pass", "partial"}
    report["stages"]["fit"] = {
        "status": "measured" if fitted else "blocked", "route_sampler_status": fit.get("status"),
        "vehicles": fit.get("demand_vehicle_count"), "constraint_match_fraction": fit.get("constraint_match_fraction"),
        "mismatch": fit.get("mismatch"),
        # Counts rarely decide the routes: nullity is the number of free route directions they leave open.
        "identifiability": {key: (fit.get("identifiability") or {}).get(key)
                            for key in ("identifiability_status", "rank", "nullity", "shape")},
        "route_sampler_report": str(output_dir / "fit" / "twin_route_sampler_command.json"),
        "error": fit.get("error") or fit.get("reason")}
    if not fitted:
        return finish("blocked", f"route_sampler_{fit.get('status')}")
    if not fit.get("demand_vehicle_count"):
        return finish("no_effect", "fitted_demand_has_no_vehicle")
    report["artifacts"]["demand"] = str(fit["demand_route_file"])
    crowded = _departures_over_capacity(Path(fit["demand_route_file"]), net, begin=window["begin"], interval=interval)
    report["stages"]["fit"]["departures_over_lane_capacity"] = {"edge_intervals": len(crowded), "largest": crowded[:10]}
    if crowded:
        report["warnings"].append(
            f"{len(crowded)} edge intervals start more vehicles than their lanes can let in; the run may not complete")

    # Stage 5: run with a loop on every counted lane and compare.
    slow_signals = long_signal_cycles(net_file)
    if slow_signals:
        report["warnings"].append(
            f"{len(slow_signals)} signal programs have a cycle above {LONG_CYCLE_S:g} s (longest "
            f"{slow_signals[0]['cycle_s']} s at {slow_signals[0]['tls_id']}); their approaches may queue without end")
    loops = output_dir / "detectors.add.xml"
    groups = _write_loops(loops, active, interval=interval)
    report["artifacts"]["detector_loops"] = str(loops)
    # The simulation starts one count interval before the counts, so a vehicle can be sent early enough to cross
    # its detector inside the interval it was fitted for.
    warmup = interval
    report["window"].update(warmup_s=warmup, simulation_end=window["end"] + warmup + completion_seconds)
    run_expected = output_dir / "expected-counts-run.csv"
    write_csv(run_expected, [{"detector_id": key[0], "edge_id": edge_of[key[0]], "begin": key[1] + warmup,
                              "end": key[2] + warmup, "expected_total": value}
                             for key, value in sorted(known.items())],
              ["detector_id", "edge_id", "begin", "end", "expected_total"])
    demand = _Demand(Path(fit["demand_route_file"]), warmup=warmup)
    fit_loops = {loop for detector_id, loop_ids in groups.items() for loop in loop_ids
                 if {safe_id(key): role for key, role in roles.items()}.get(detector_id) == "fit"}
    rounds: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    for number in range(timing_rounds + 1):
        run_dir = output_dir / ("run" if number == 0 else f"run-timed-{number}")
        demand_file = output_dir / "fit" / f"twin_demand_timed_{number}.rou.xml"
        demand.write(demand_file)
        run = run_point_detector_demand(
            net_file=net_file, route_file=demand_file, e1_additional_file=loops, expected_counts_csv=run_expected,
            output_dir=run_dir, end_s=float(window["end"] + warmup + completion_seconds), sumo_binary=sumo_binary,
            step_length=step_length, seed=seed, timeout_seconds=timeout_seconds, loop_groups=groups)
        completion = run.get("completion") or {}
        ran_to_end = (run.get("native_status") == "pass" and bool(completion)
                      and (run.get("stall_monitor") or {}).get("status") == "completed")
        measured = ran_to_end and run.get("missing_field_bins") == 0
        metrics = _fit_metrics(Path(run["field_comparison"]), roles) if run.get("missing_field_bins") == 0 else None
        loaded = int(completion.get("loaded", 0))
        row = {"round": number, "measured": measured, "run": run, "run_dir": run_dir, "demand": demand_file,
               "metrics": metrics, "completion": completion,
               "arrived_share": round(int(completion.get("arrived", 0)) / loaded, 4) if loaded else None}
        rounds.append(row)
        if measured and (best is None or metrics["fit"]["MAE"] < best["metrics"]["fit"]["MAE"]):
            best = row
        if not measured or number == timing_rounds:
            break
        # Each vehicle leaves earlier or later by the time it missed its first counted edge in this run.
        demand.shift_by_lag(run_dir / "instant-e1.xml", run["instant_to_periodic_ids"], fit_loops)
    chosen = best or rounds[0]
    run, completion, measured = chosen["run"], chosen["completion"], chosen["measured"]
    run_dir = chosen["run_dir"]
    report["stages"]["timing"] = {
        "status": "measured" if len(rounds) > 1 else "no_effect", "chosen_round": chosen["round"],
        "rounds": [{"round": row["round"], "measured": row["measured"], "arrived_share": row["arrived_share"],
                    "MAE": None if row["metrics"] is None else row["metrics"]["fit"]["MAE"],
                    "run": str(row["run_dir"])} for row in rounds]}
    report["artifacts"]["demand"] = str(chosen["demand"])
    # The twin measures and warns: the run counts as measured when SUMO reached the end and every detector bin
    # has a record. Vehicles that did not arrive, teleports and collisions are reported, not hidden in the status.
    loaded = int(completion.get("loaded", 0))
    unfinished = loaded - int(completion.get("arrived", 0))
    report["stages"]["run"] = {
        "status": "measured" if measured else "blocked", "completion": completion,
        "arrived_share": chosen["arrived_share"],
        "clean": bool(run.get("healthy")), "missing_detector_bins": run.get("missing_field_bins"),
        "errors": run.get("errors"), "report": str(run_dir / "run.json"),
        "long_signal_cycles": slow_signals[:10]}
    report["artifacts"]["comparison"] = run.get("field_comparison")
    stop = (run.get("stall_monitor") or {}).get("stop")
    if isinstance(stop, dict):  # every running vehicle stood still: where and since when
        report["stages"]["run"]["standstill"] = {
            "since_s": stop.get("stopped_since_s"), "vehicles": len(stop.get("vehicles") or {}),
            "blocked_lanes": (stop.get("blocked_lanes") or [])[:20], "state": (stop.get("state") or {}).get("path")}
    if not measured:
        if chosen["metrics"] is not None:
            # The bins exist but come from a run that stopped early: numbers for diagnosis, not a result.
            report["stages"]["comparison"] = {"status": "blocked", "reason": "run_did_not_reach_its_end",
                                              **chosen["metrics"]}
        return finish("blocked", "simulation_stopped_early" if chosen["metrics"] is not None
                      else "detector_bins_missing")
    if unfinished:
        report["warnings"].append(f"{unfinished} of {loaded} vehicles had not arrived when the run ended; "
                                  "detectors downstream of where they wait count too few")
    if completion.get("collisions") or completion.get("teleports"):
        report["warnings"].append(f"{completion.get('collisions', 0)} collisions and {completion.get('teleports', 0)} "
                                  "teleports: inspect collisions.xml of the run for the junctions")
    config = run_dir / "twin.sumocfg"
    config.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<configuration>\n    <input>\n'
        '        <net-file value="network.net.xml"/>\n        <route-files value="demand.rou.xml"/>\n'
        '        <additional-files value="e1.add.xml"/>\n    </input>\n    <time>\n'
        f'        <begin value="0"/>\n        <end value="{window["end"] + warmup + completion_seconds}"/>\n'
        f'        <step-length value="{step_length:g}"/>\n    </time>\n</configuration>\n', encoding="utf-8")
    report["artifacts"]["sumo_config"] = str(config)
    report["stages"]["comparison"] = {"status": "measured", **chosen["metrics"]}
    return finish("measured")
