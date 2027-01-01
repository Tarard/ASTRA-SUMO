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
import json
import math
import re
import shutil
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .artifact_io import write_json_atomic
from .car_turns import car_may_follow
from .command_runner import CAN_ASK_TO_STOP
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
from .detector_demand import e1_counts_by_detector_interval_strict, sum_e1_counts_by_group
from .detector_demand_replay import run_point_detector_demand
from .digests import file_sha256
from .route_sampler import run_route_sampler
from .route_sensor_matrix import audit_route_sensor_incidence
from .twin_calibrators import (
    JAM_THRESHOLD,
    TIME_TO_TELEPORT_S,
    calibrator_shortfall,
    close_destination_roads,
    run_calibrated,
    sample_route_usage,
    write_calibrators,
)
from .twin_calibration import (
    Window,
    build_route_model,
    crossings_from_routes,
    free_flow_travel_times,
    measured_crossings,
    measured_travel_times,
    predicted_counts,
    retime_demand,
    route_weights,
    sample_demand,
    update_offsets,
    write_vehicles,
)
from .twin_metrics import pairs_from, scorecard
from .road_volumes import road_volumes, simulated_hours
from .twin_report import clock, comparable_days, corridor_groups, gridlock, load_run, rotation_fold, same_counter, twin_report
from .twin_vehicle_type import read_vehicle_type
from .twin_capacity import lane_continuity, signal_capacity_check
from .twin_supply import (
    MAX_GREEN_S,
    MIN_GREEN_S,
    actuated_programs,
    arm_programs,
    replanned_network,
    served_programs,
    webster_programs,
)
from .twin_watch import gridlock_text, say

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
MINOR_STREET_MPS = 30.0 / 3.6 + 0.01
# Queue-based edges with junction control: no lane-level deadlocks, for demand the microscopic junctions jam on.
MESOSCOPIC_OPTIONS = ("--mesosim", "true", "--meso-junction-control", "true")
LOCAL_ROUTES_PER_DETECTOR = 40
# A detector that reads exactly zero this long while it should have counted this many is doubted. Over 14 days at 39
# Hamburg stations no zeros lasted an hour, and no zero run at night stood for more than 15 vehicles.
ZERO_RUN_S = 3600
ZERO_RUN_EXPECTED = 20.0
ZERO_RUN_DETECTORS = 5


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
            if following.getID() not in seen and car_may_follow(edge, following):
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
    seen: set[str] = set()
    for row in read_csv_rows(path):
        status = (row.get("mapping_status") or "").strip()
        if status not in {"active", "needs_review", "unmapped"}:
            raise ValueError(f"detector {row.get('detector_id')!r}: mapping_status must be active, needs_review or unmapped")
        # The loops and counts of a detector are kept under its sanitized id, as map_detectors requires.
        detector_id = (row.get("detector_id") or "").strip()
        if not detector_id:
            raise ValueError("every detector row needs a detector_id")
        if safe_id(detector_id) in seen:
            raise ValueError(f"detector id {detector_id!r} is not unique")
        seen.add(safe_id(detector_id))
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


def unlikely_zeros(counts: dict[tuple[str, int, int], int]) -> list[dict[str, Any]]:
    """Runs of zeros at which a detector would have counted at least ``ZERO_RUN_EXPECTED`` vehicles.

    A run is at least an hour and two intervals of exact zeros. What it should have counted is the detector's own
    level outside the run times the share of the other detectors' traffic that falls into it, so quiet night hours
    give little. A detector that never counts has no level of its own: it takes that of the quietest tenth of the
    others. With fewer than ``ZERO_RUN_DETECTORS`` others nothing is judged.

    The run says that the reading is doubtful, not why: a failed detector, a closed lane and a closed road look the
    same. On a day of street closures in Hamburg (12 Dec 2026, up to 12 of 39 stations at once) single vehicles kept
    coming, and no zeros lasted longer than half an hour.
    """
    series: dict[str, dict[int, int]] = defaultdict(dict)
    width = 0
    for (detector_id, begin, end), count in counts.items():
        series[detector_id][begin] = count
        width = end - begin
    totals = {detector_id: sum(row.values()) for detector_id, row in series.items()}
    counting = [detector_id for detector_id in series if totals[detector_id] > 0]
    found = []
    for detector_id, row in sorted(series.items()):
        others = [other for other in counting if other != detector_id]
        if len(others) < ZERO_RUN_DETECTORS:
            continue
        runs: list[list[int]] = []
        for begin in sorted(begin for begin, count in row.items() if count == 0):
            if runs and begin == runs[-1][-1] + width:
                runs[-1].append(begin)
            else:
                runs.append([begin])
        runs = [run for run in runs if len(run) >= 2 and len(run) * width >= ZERO_RUN_S]
        if not runs:
            continue
        shares = {}
        for begin in row:
            known = sorted(series[other][begin] / totals[other] for other in others if begin in series[other])
            shares[begin] = known[len(known) // 2] if known else 0.0
        all_inside = {begin for run in runs for begin in run}
        for run in runs:
            outside = sum(share for begin, share in shares.items() if begin not in all_inside)
            if totals[detector_id]:
                level = totals[detector_id] / outside if outside > 0 else 0.0
            else:
                level = sorted(totals[other] for other in others)[len(others) // 10]
            expected = level * sum(shares[begin] for begin in run)
            if expected >= ZERO_RUN_EXPECTED:
                found.append({"detector_id": detector_id, "begin": run[0], "end": run[-1] + width,
                              "expected_about": round(expected)})
    return found


def _check_zero_counts(zero_counts: Any) -> None:
    if zero_counts not in ("check", "trust") and not (
            isinstance(zero_counts, list) and zero_counts and all(isinstance(item, str) for item in zero_counts)):
        raise ValueError("zero_counts is check, trust or a list of the detector ids whose zeros are true")


def read_counts(path: Path, *, begin: int | None, end: int | None, zero_counts: str | list[str] = "check") -> dict[str, Any]:
    """Observed counts per detector and bin inside the window, and the one bin width they share.

    ``zero_counts`` ``check`` reads the zeros of ``unlikely_zeros`` as unknown and lists them under
    ``zeros_read_as_unknown``; ``trust`` keeps every zero as counted, and a list of detector ids those of these detectors.
    """
    _check_zero_counts(zero_counts)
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
    trusted = zero_counts if isinstance(zero_counts, list) else []
    doubtful = [] if zero_counts == "trust" else [run for run in unlikely_zeros(inside) if run["detector_id"] not in trusted]
    for run in doubtful:
        for first in range(run["begin"], run["end"], interval):
            del inside[(run["detector_id"], first, first + interval)]
    return {"counts": inside, "begin": window_begin, "end": window_end, "interval": interval,
            "rows_outside_window": outside, "zeros_read_as_unknown": doubtful}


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
    bins_of: dict[str, int] = defaultdict(int)
    for detector_id, _begin, _end in counts:
        bins_of[detector_id] += 1
    roles: dict[str, str] = {}
    members_by_edge: dict[str, list[str]] = {}
    for edge_id, items in by_edge.items():
        # The detector with the most counts first: one without any must not take the edge from one that counts.
        items = sorted(items, key=lambda item: (-bins_of[item.detector_id], item.detector_id))
        full = [item for item in items if item.full_cross_section]
        partial = [item for item in items if not item.full_cross_section]
        covered = [index for item in partial for index in item.lane_indices]
        lanes_cover = len(covered) == len(set(covered)) and set(covered) == passenger_lanes[edge_id]
        if full and (bins_of[full[0].detector_id] or not lanes_cover):
            members = [full[0].detector_id]
        elif lanes_cover:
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


    def count(self) -> int:
        return len(self.vehicles)

    def retime(self, run_dir: Path, loop_of_trace: dict[str, str], _edge_of_loop: dict[str, str],
               fit_loops: set[str], *, round_: int) -> dict[str, Any]:
        self.shift_by_lag(run_dir / "instant-e1.xml", loop_of_trace, fit_loops)
        return {"method": "lag_at_first_counted_edge"}


class _DynamicDemand:
    """Vehicles fitted with travel times to every counted crossing (``twin_calibration``), retimed after each run."""

    def __init__(self, routes: list[tuple[str, tuple[str, ...]]], positions: dict[str, float],
                 targets: dict[tuple[str, int], int], window: Window, *, lengths: dict[str, float],
                 free_flow: dict[str, float], prior: Any, seed: int, warmup: int) -> None:
        self.routes, self.positions, self.targets, self.window = routes, positions, targets, window
        self.lengths, self.travel_time, self.seed, self.warmup = lengths, dict(free_flow), seed, warmup
        self.model = build_route_model(routes, positions, self.travel_time, lengths)
        self.weights = prior(self.model)
        self.vehicles = sample_demand(self.model, targets, window, weights=self.weights, seed=seed, id_prefix="v")

    def count(self) -> int:
        return len(self.vehicles)

    def write(self, path: Path) -> None:
        write_vehicles(path, self.vehicles, self.model, shift_s=self.warmup)

    def static_match(self) -> dict[str, Any]:
        predicted = predicted_counts(self.vehicles, self.model, self.window, self.positions, self.travel_time,
                                     self.lengths)
        total = sum(self.targets.values())
        unmet = sum(max(count - predicted.get(key, 0), 0) for key, count in self.targets.items())
        over = sum(max(predicted.get(key, 0) - count, 0) for key, count in self.targets.items())
        return {"unmet": unmet, "over": over, "match_fraction": round(1.0 - (unmet + over) / total, 4) if total else None}

    def retime(self, run_dir: Path, loop_of_trace: dict[str, str], edge_of_loop: dict[str, str],
               _fit_loops: set[str], *, round_: int) -> dict[str, Any]:
        edge_of_trace = {trace: edge_of_loop[loop] for trace, loop in loop_of_trace.items() if loop in edge_of_loop}
        crossings = measured_crossings(run_dir / "instant-e1.xml", edge_of_trace)
        if not crossings:  # a mesoscopic run records no instant loop events: use the edge exit times
            crossings = crossings_from_routes(run_dir / "vehicle-routes.xml", self.positions, self.lengths)
        self.travel_time = measured_travel_times(run_dir / "vehicle-routes.xml", lengths=self.lengths,
                                                 fallback=self.travel_time)
        self.model = build_route_model(self.routes, self.positions, self.travel_time, self.lengths)
        measured = update_offsets(self.vehicles, crossings, self.model, shift_s=self.warmup)
        self.vehicles, stats = retime_demand(self.vehicles, self.model, self.targets, self.window,
                                             weights=self.weights, seed=self.seed + round_ + 1,
                                             id_prefix=f"r{round_ + 1}_")
        return {"method": "measured_crossings", "measured_vehicles": measured, **stats}


def _fit_positions(active: list[MappedDetector], roles: dict[str, str]) -> dict[str, float]:
    """Position of the counting cross-section on each fitted edge."""
    found: dict[str, list[float]] = defaultdict(list)
    for item in active:
        if roles.get(item.detector_id) == "fit":
            found[item.edge_id].append(item.pos)
    return {edge_id: sum(values) / len(values) for edge_id, values in found.items()}


def _prior(route_prior: dict[str, float] | None, lengths: dict[str, float], net: Any) -> Any:
    settings = dict(route_prior or {})
    unknown = set(settings) - {"capacity_power", "length_scale_m", "minor_road_penalty_per_km"}
    if unknown:
        raise ValueError("route_prior takes capacity_power, length_scale_m and minor_road_penalty_per_km, not "
                         + ", ".join(sorted(unknown)))
    power = float(settings.get("capacity_power") or 0.0)
    scale = settings.get("length_scale_m")
    penalty = float(settings.get("minor_road_penalty_per_km") or 0.0)
    if power < 0 or penalty < 0 or (scale is not None and float(scale) <= 0):
        raise ValueError("route_prior values must be positive")
    capacity = {edge_id: len(_passenger_lanes(net.getEdge(edge_id))) * net.getEdge(edge_id).getSpeed()
                for edge_id in lengths} if power else {}
    # A minor street: a speed limit of 30 km/h or less, where residential and service streets usually are.
    minor = {edge_id for edge_id in lengths if net.getEdge(edge_id).getSpeed() <= MINOR_STREET_MPS} if penalty else set()
    return lambda model: route_weights(model, lengths=lengths, capacity=capacity,
                                       length_scale_m=None if scale is None else float(scale), capacity_power=power,
                                       minor_edges=minor, minor_penalty_per_km=penalty)


def run_health(run_dir: Path) -> dict[str, Any]:
    """Trip statistics of a run: what the counts do not show (delay, waiting, insertion backlog)."""
    path = run_dir / "tripinfo.xml"
    if not path.is_file():
        return {}
    values: dict[str, list[float]] = defaultdict(list)
    unfinished = 0
    try:
        for _event, element in ET.iterparse(path, events=("end",)):
            if element.tag == "tripinfo":
                if float(element.get("arrival") or -1) < 0:  # written unfinished at the end of the run
                    unfinished += 1
                    element.clear()
                    continue
                for key in ("duration", "timeLoss", "waitingTime", "departDelay", "routeLength"):
                    if element.get(key) not in {None, ""}:
                        values[key].append(float(element.get(key)))
                element.clear()
    except ET.ParseError:
        return {"status": "blocked", "reason": "tripinfo_incomplete"}

    def stats(key: str) -> dict[str, float] | None:
        data = sorted(values.get(key, []))
        if not data:
            return None
        return {"mean": sum(data) / len(data), "median": data[len(data) // 2], "p95": data[int(0.95 * (len(data) - 1))]}

    trips = len(values.get("duration", []))
    loss = values.get("timeLoss", [])
    return {"trips": trips, "unfinished_trips": unfinished, "duration_s": stats("duration"),
            "time_loss_s": stats("timeLoss"), "waiting_s": stats("waitingTime"), "depart_delay_s": stats("departDelay"),
            "time_loss_over_300s_share": round(sum(value > 300 for value in loss) / len(loss), 4) if loss else None,
            "mean_speed_mps": (sum(values["routeLength"]) / sum(values["duration"])
                               if values.get("duration") and sum(values["duration"]) > 0 else None)}


SCOPES = {
    "fit": "in-sample: these counts were fitted, so a small error here is not validation",
    "holdout": "out-of-sample in space: detectors left out of the fit, scored on the same window",
    "compare_only": "detectors on part of an edge; they constrained nothing",
    "holdout_time": "out-of-sample in time: the fitted demand scored against counts of another day or window",
}


def _simulated_counts(run_dir: Path, groups: dict[str, list[str]], active: list[MappedDetector], *, warmup: int,
                      window: dict[str, Any], mesoscopic: bool) -> dict[tuple[str, int], int] | str:
    """Simulated count per detector and interval (window clock), or why there is none.

    A microscopic run is read from its E1 loops. A mesoscopic run has no lanes and its loops count whole segments,
    so its counts come from the vehicles' edge exit times at the detector position, for detectors that count a
    whole edge; a detector on part of an edge has no mesoscopic count.
    """
    begin, end, interval = window["begin"], window["end"], window["interval"]
    if not mesoscopic:
        raw_of = {safe_id(item.detector_id): item.detector_id for item in active}
        try:
            per_group = sum_e1_counts_by_group(
                e1_counts_by_detector_interval_strict(run_dir / "field-counts.xml"), groups)
        except (OSError, ValueError, ET.ParseError) as error:
            return f"detector output unreadable: {error}"
        return {(raw_of[group], int(float(first)) - warmup): value
                for (group, first, _last), value in per_group.items()
                if group in raw_of and begin <= int(float(first)) - warmup < end}
    whole = [item for item in active if item.full_cross_section]
    positions = {item.edge_id: item.pos for item in whole}
    try:
        crossings = crossings_from_routes(run_dir / "vehicle-routes.xml", positions,
                                          {item.edge_id: _edge_length(run_dir, item.edge_id) for item in whole})
    except (OSError, ET.ParseError) as error:
        return f"vehicle routes unreadable: {error}"
    counts = {(item.detector_id, first): 0 for item in whole for first in range(begin, end, interval)}
    for crossed in crossings.values():
        for edge_id, time in crossed.items():
            first = begin + int((time - warmup - begin) // interval) * interval
            if begin <= first < end:
                for item in whole:
                    if item.edge_id == edge_id:
                        counts[(item.detector_id, first)] += 1
    return counts


_LENGTHS: dict[str, dict[str, float]] = {}


def _edge_length(run_dir: Path, edge_id: str) -> float:
    """Length of an edge of the run's network copy (read once per network)."""
    key = str(run_dir / "network.net.xml")
    if key not in _LENGTHS:
        _LENGTHS[key] = {edge.edge_id: edge.length for edge in read_net(Path(key))[0].values()}
    return _LENGTHS[key].get(edge_id, 0.0)


def _write_trajectory_comparison(path: Path, simulated: dict[tuple[str, int], int],
                                 known: dict[tuple[str, int, int], int], edge_of: dict[str, str], *,
                                 warmup: int, attribute: str = "trajectory_crossings") -> Path:
    rows = []
    for (detector_id, first, last), expected in sorted(known.items()):
        measured = simulated.get((detector_id, first))
        rows.append({"detector_id": safe_id(detector_id), "edge_id": edge_of[detector_id], "begin": first + warmup,
                     "end": last + warmup, "expected_total": expected, "measurement_attribute": attribute,
                     "measurement_status": "matched" if measured is not None else "missing",
                     "measured_nVehContrib": measured,
                     "diff_nVehContrib_minus_expected": None if measured is None else measured - expected})
    write_csv(path, rows, list(rows[0]))
    return path


def _scorecards(simulated: dict[tuple[str, int], int], active: list[MappedDetector],
                roles: dict[str, str], known: dict[tuple[str, int, int], int], *,
                window: dict[str, Any], validation_counts_csv: Path | None, zero_counts: str | list[str] = "check") -> dict[str, Any]:
    """Metrics per role at several time scales, and against another day's counts when given."""
    raw_of = {safe_id(item.detector_id): item.detector_id for item in active}
    begin, end, interval = window["begin"], window["end"], window["interval"]
    observed = {(detector_id, first): value for (detector_id, first, _last), value in known.items()}
    cards: dict[str, Any] = {}
    for role in ("fit", "holdout", "compare_only"):
        members = [detector_id for detector_id, value in roles.items() if value == role]
        pairs = pairs_from(observed, simulated, members)
        if pairs:
            cards[role] = {"scope": SCOPES[role], **scorecard(pairs, begin=begin, end=end, interval_s=interval)}
    if validation_counts_csv is not None:
        other = read_counts(validation_counts_csv, begin=begin, end=end, zero_counts=zero_counts)
        if other["interval"] != interval:
            cards["holdout_time"] = {"status": "blocked", "reason": "validation counts have another interval length"}
        else:
            again = {(detector_id, first): value for (detector_id, first, _last), value in other["counts"].items()
                     if detector_id in raw_of.values()}
            pairs = pairs_from(again, simulated)
            card: dict[str, Any] = {"scope": SCOPES["holdout_time"], "counts_csv": str(validation_counts_csv),
                                    "zeros_read_as_unknown": other["zeros_read_as_unknown"],
                                    **scorecard(pairs, begin=begin, end=end, interval_s=interval)} if pairs else {}
            persistence = [(detector_id, first, value, float(observed[(detector_id, first)]))
                           for (detector_id, first), value in sorted(again.items()) if (detector_id, first) in observed]
            if card and persistence:
                base = scorecard(persistence, begin=begin, end=end, interval_s=interval)["per_interval"]
                card["baseline_fit_counts_as_prediction_MAE"] = base["MAE"]
            cards["holdout_time"] = card or {"status": "blocked", "reason": "no common detector interval"}
    return {"scorecards": cards}


def _what_counts_leave_open(identifiability: dict[str, Any], routes: list[CandidateRoute],
                            active: list[MappedDetector], roles: dict[str, str]) -> dict[str, Any]:
    """What the counts cannot decide, said in numbers."""
    fit_edges = {item.edge_id for item in active if roles.get(item.detector_id) == "fit"}
    counted = [route for route in routes if fit_edges & set(route.edges)]
    held = {}
    for item in active:
        if roles.get(item.detector_id) == "holdout":
            through = [route for route in routes if item.edge_id in route.edges]
            held[item.detector_id] = {"candidate_routes": len(through),
                                      "of_which_cross_a_fitted_detector": sum(bool(fit_edges & set(route.edges))
                                                                              for route in through)}
    return {"rank": identifiability.get("rank"), "nullity": identifiability.get("nullity"),
            "candidate_routes": len(routes), "routes_crossing_a_fitted_detector": len(counted),
            "holdout_detectors": held,
            "statement": ("Counts fix how many vehicles cross each counted edge per interval. They do not fix which "
                          "routes carry them (nullity free directions), origins and destinations, or any traffic that "
                          "crosses no counted edge: the twin has no vehicles there, so an uncounted road carries only "
                          "the traffic that also crosses a counted one.")}


def _fit_metrics(comparison_csv: Path, roles: dict[str, str]) -> dict[str, Any]:
    by_role: dict[str, list[dict[str, object]]] = {"fit": [], "compare_only": [], "holdout": []}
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
        # GEH is defined for hourly flows: the scorecards and the twin report have it, a count interval does not.
        for key in ("GEH_lt5_percent", "GEH_basis"):
            metrics.pop(key, None)
        result[role] = metrics
    return result


def mean_counts(paths: list[Path], output: Path, *, zero_counts: str | list[str] = "check") -> dict[str, Any]:
    """One count table of the rounded mean of several days of the same detectors and clock (a typical day).

    An interval enters the mean of the days that measured it; an interval no day measured stays unknown.
    """
    tables = [read_counts(path, begin=None, end=None, zero_counts=zero_counts) for path in paths]
    if len({table["interval"] for table in tables}) != 1:
        raise ValueError("the count tables of a typical day must share one interval length")
    values: dict[tuple[str, int, int], list[int]] = defaultdict(list)
    for table in tables:
        for key, count in table["counts"].items():
            values[key].append(count)
    rows = [{"detector_id": key[0], "begin": key[1], "end": key[2], "count": round(sum(found) / len(found))}
            for key, found in sorted(values.items())]
    write_csv(output, rows, ["detector_id", "begin", "end", "count"])
    return {"days": len(paths), "rows": len(rows), "file": str(output),
            "rows_measured_on_every_day": sum(len(found) == len(paths) for found in values.values()),
            "zeros_read_as_unknown": [{"table": str(path), **run} for path, table in zip(paths, tables)
                                      for run in table["zeros_read_as_unknown"]]}


ROAD_FLOWS = "road-flows.xml"


def _write_road_flows(run_dir: Path, *, begin: int, end: int) -> Path:
    """The SUMO file that asks for the vehicles of every edge and hour (``road_volumes``)."""
    root = ET.Element("additional")
    ET.SubElement(root, "edgeData", id="roads", file=ROAD_FLOWS, begin=str(begin), end=str(end), period="3600",
                  excludeEmpty="true")
    ET.ElementTree(root).write(run_dir / "road-flows.add.xml", encoding="utf-8", xml_declaration=True)
    return run_dir / "road-flows.add.xml"


def _run_signal_programs(net_file: Path, run_dir: Path, supply: dict[str, Any],
                         signal_program: Path | None) -> tuple[Path | None, dict[str, Any]]:
    """The signal programs a run loads beside those of the network (None: only those), and what was done to them."""
    supply_report: dict[str, Any] = {}
    if supply.get("signal_timing") == "actuated":
        supply_report = actuated_programs(net_file, run_dir / "signal-programs.add.xml",
                                          min_green_s=float(supply.get("min_green_s", MIN_GREEN_S)),
                                          max_green_s=float(supply.get("max_green_s", MAX_GREEN_S)))
        signal_program = Path(supply_report["file"]) if supply_report["file"] else None
    elif supply.get("signal_timing") == "arms":
        supply_report = arm_programs(net_file, run_dir / "signal-programs.add.xml")
        signal_program = Path(supply_report["file"]) if supply_report["file"] else None
    elif signal_program is not None:
        signal_program = Path(shutil.copyfile(signal_program, run_dir / "signal-programs.add.xml"))
    if supply.get("unserved_phases", "shorten") != "keep":
        served = served_programs(net_file, run_dir / "signal-programs-served.add.xml", programs_file=signal_program,
                                 mode=supply.get("unserved_phases", "shorten"))
        supply_report.update({key: value for key, value in served.items() if key != "file"})
        if served["file"]:
            signal_program = Path(served["file"])
    return signal_program, supply_report


def _complete_hours(report: dict[str, Any], run: dict[str, Any], window: dict[str, Any]) -> dict[str, Any] | None:
    """The window of a run that was stopped early, cut to its complete hours; ``None`` when there is not one."""
    report["warnings"].insert(0, run["message"])
    hours = int((run.get("simulated_until_s", window["begin"]) - window["begin"]) // 3600)
    if hours < 1:
        return None
    end = min(window["end"], window["begin"] + 3600 * hours)
    report["window"]["complete_until"] = end
    report["warnings"][0] += f"; the results cover the complete hours up to {clock(end, window['second_zero_s'])}"
    if "validation_counts_csv" in report["inputs"]:
        report["warnings"].append("validation_counts_csv was not scored: the run did not reach its end")
    return {**window, "end": end}


def _until(values: dict[Any, int], end: int) -> dict[Any, int]:
    """Constraints ``(begin, end, edge)`` or counts ``(detector, begin, end)`` whose interval ends by ``end``."""
    return {key: value for key, value in values.items() if (key[2] if isinstance(key[0], str) else key[1]) <= end}


WHOLE_TRIPS_LABEL = "volumes, not queues or travel times"
# The mesoscopic model with junctions that hold a vehicle back only where SUMO's limited control asks for it. With full
# junction control the whole trips of a city day lock, as they do in the microscopic model.
WHOLE_TRIPS_MICROSCOPIC_LABEL = "whole trips in the microscopic model"
# Vehicles enter as those of the calibrators do. SUMO's defaults, right lane and standing, would make every entry a bottleneck.
WHOLE_TRIPS_MICROSCOPIC_OPTIONS = ("--default.departlane", "best", "--default.departspeed", "max")
WHOLE_TRIPS_OPTIONS = ("--mesosim", "true", "--meso-junction-control.limited", "true")


def _run_whole_trips(report: dict[str, Any], finish: Any, *, net_file: Path, output_dir: Path, edge_data: Path,
                     constraints: dict[tuple[int, int, str], int], active: list[MappedDetector], roles: dict[str, str],
                     known: dict[tuple[str, int, int], int], window: dict[str, Any], seed: int, step_length: float,
                     completion_seconds: int, sumo_binary: str, timeout_seconds: float, supply: dict[str, Any],
                     signal_program: Path | None, teleport_s: float, run_options: tuple[str, ...],
                     validation_counts_csv: Path | None, zero_counts: str | list[str] = "check") -> dict[str, Any]:
    """Stages fit, supply, run and comparison of a twin that drives the fitted routes from their start to their end."""
    begin, end, interval = window["begin"], window["end"], window["interval"]
    say("fitting routes to the counts; this can take many minutes for a whole day")
    usage = sample_route_usage(net_file=net_file, edge_data_file=edge_data, output_dir=output_dir / "fit", begin=begin,
                               end=end, interval=interval, seed=seed, timeout_seconds=timeout_seconds, one_step=True)
    usage.pop("driven", None)
    counted_edges = sorted({edge_id for _first, _last, edge_id in constraints})
    report["stages"]["fit"] = {
        "method": "whole_trips", **usage, "counted_edges": counted_edges,
        "claim_boundary": "The routes were fitted to these counts, so the flow at the counted sections is a residual of "
                          "the fit. Held-out sections are evidence."}
    if usage["status"] != "measured":
        return finish("blocked", str(usage.get("reason")).replace(" ", "_"))
    run_dir = output_dir / "run"
    run_dir.mkdir()
    edges = sorted({item.edge_id for item in active})
    flows_file = run_dir / "edge-flows.xml"
    root = ET.Element("additional")
    ET.SubElement(root, "edgeData", id="flows", file=flows_file.name, begin=str(begin), end=str(end),
                  period=str(interval), edges=" ".join(edges))
    ET.ElementTree(root).write(run_dir / "edge-flows.add.xml", encoding="utf-8", xml_declaration=True)
    additional = [run_dir / "edge-flows.add.xml", _write_road_flows(run_dir, begin=begin, end=end)]
    signal_program, supply_report = _run_signal_programs(net_file, run_dir, supply, signal_program)
    if signal_program is not None:
        additional.insert(0, signal_program)
        report["artifacts"]["signal_programs"] = str(signal_program)
    microscopic, reroute = supply.get("whole_trips_model") == "microscopic", supply.get("reroute_period_s")
    options, label = (WHOLE_TRIPS_MICROSCOPIC_OPTIONS, WHOLE_TRIPS_MICROSCOPIC_LABEL) if microscopic else (WHOLE_TRIPS_OPTIONS, WHOLE_TRIPS_LABEL)
    demand, closing = [Path(path) for path in usage["demand_files"]], None
    if reroute is not None:
        closing = close_destination_roads(net_file, demand, run_dir, timeout_seconds=timeout_seconds)
        if "error" in closing:
            return finish("blocked", "duarouter_failed_on_the_ways_round_closed_roads")
        demand = closing["demand"]
        if closing["additional"] is not None:
            additional.append(closing["additional"])
            # The first way of a vehicle that is led round names a road now closed to it: it gets another one before it departs.
            options = (*options, "--ignore-route-errors", "true")
    report["stages"]["supply"] = {
        "status": "measured", "signal_timing": supply.get("signal_timing", "network"), **supply_report,
        "signal_program_file": None if signal_program is None else str(signal_program), "time_to_teleport_s": teleport_s,
        "model": "microscopic" if microscopic else "mesoscopic", "junction_control": "full" if microscopic else "limited",
        "reroute_period_s": None if reroute is None else float(reroute),
        "roads_for_destination_traffic": None if closing is None else {
            key: value for key, value in closing.items() if key not in {"additional", "demand"}},
        "claim_boundary": ("The run tests whether network and signals carry the fitted trips." if microscopic else
                           "Junctions hold almost no vehicle back in this model: it does not test whether the network "
                           "or its signals can carry the flow.") + (
                               "" if reroute is None else " With rerouting a vehicle keeps its start and its end but not its fitted way: the "
                               "flow at the counted sections is then a result of the run.")}
    report["window"].update(warmup_s=0, simulation_begin=begin, simulation_end=end + completion_seconds)
    for warning in report["warnings"]:
        say(warning)
    say(f"driving {clock(begin, window['second_zero_s'])} to {clock(end + completion_seconds, window['second_zero_s'])} in SUMO")
    run = run_calibrated(net_file=net_file, run_dir=run_dir, additional_files=additional, begin=begin,
                         end=end + completion_seconds, step_length=step_length, seed=seed, time_to_teleport_s=teleport_s,
                         sumo_binary=sumo_binary, sumo_options=(*options, *run_options),
                         timeout_seconds=timeout_seconds, route_files=tuple(demand), reroute_period_s=None if reroute is None else float(reroute),
                         counts_end=end, stop_at_gridlock=bool(supply.get("stop_at_gridlock", False)),
                         second_zero=window["second_zero_s"])
    run["label"] = report["label"] = label
    report["stages"]["run"] = run
    stopped = run.get("reason", "") if "message" in run else ""
    if stopped:
        if (window := _complete_hours(report, run, window)) is None:
            return finish("blocked", stopped)
        end, known, validation_counts_csv = window["end"], _until(known, window["end"]), None
    elif run["status"] != "measured":
        return finish("blocked", "simulation_failed")
    report["artifacts"]["sumo_config"] = run["config"]
    flows = {(edge_id, first): 0 for edge_id in edges for first in range(begin, end, interval)}
    try:
        for _event, element in ET.iterparse(flows_file, events=("end",)):
            if element.tag == "interval":
                first = int(float(element.get("begin", "0")))
                for edge in element:
                    if (edge.get("id"), first) in flows:
                        flows[(edge.get("id", ""), first)] = int(float(edge.get("entered", "0"))) + int(
                            float(edge.get("departed", "0")))
                element.clear()
    except (OSError, ET.ParseError) as error:
        report["stages"]["comparison"] = {"status": "blocked", "reason": f"edge flows unreadable: {error}"}
        return finish("blocked", "edge_flows_missing")
    flows_csv = run_dir / "edge-flows.csv"
    write_csv(flows_csv, [{"edge_id": edge_id, "begin": first, "end": first + interval, "vehicles": value}
                          for (edge_id, first), value in sorted(flows.items())], ["edge_id", "begin", "end", "vehicles"])
    report["artifacts"]["edge_flows"] = str(flows_csv)
    # The model has no lanes: a detector on part of an edge gets no count of its own, the report reads whole sections.
    simulated = {(item.detector_id, first): flows[(item.edge_id, first)] for item in active if item.full_cross_section
                 for first in range(begin, end, interval)}
    edge_of = {item.detector_id: item.edge_id for item in active}
    comparison = _write_trajectory_comparison(run_dir / "field-comparison.csv", simulated, known, edge_of, warmup=0,
                                              attribute="edge_entered")
    report["artifacts"]["comparison"] = str(comparison)
    scores = _scorecards(simulated, active, roles, known, window=window, validation_counts_csv=validation_counts_csv,
                         zero_counts=zero_counts)
    report["stages"]["comparison"] = {"status": "measured", **_fit_metrics(comparison, roles), **scores}
    report["warnings"].append(f"this run gives {label}")
    inserted, teleports = run["vehicles"].get("inserted", 0), run["teleports"]
    late = usage["vehicles"] - inserted
    if stopped:
        return finish("blocked", stopped)
    if late > 0.01 * usage["vehicles"] or teleports > 0.01 * max(inserted, 1):
        report["warnings"].append(
            f"the network did not carry the fitted trips: {late} of {usage['vehicles']} vehicles never entered and "
            f"{teleports} were teleported; the volumes of this run are not usable, look at how much the fit puts on "
            "roads without a counter")
    return finish("measured")


def _run_with_calibrators(report: dict[str, Any], finish: Any, *, net_file: Path, output_dir: Path, edge_data: Path,
                          constraints: dict[tuple[int, int, str], int], active: list[MappedDetector],
                          roles: dict[str, str], known: dict[tuple[str, int, int], int], window: dict[str, Any],
                          seed: int, step_length: float, completion_seconds: int, sumo_binary: str,
                          timeout_seconds: float, supply: dict[str, Any], signal_program: Path | None,
                          teleport_s: float, run_options: tuple[str, ...],
                          validation_counts_csv: Path | None, zero_counts: str | list[str] = "check") -> dict[str, Any]:
    """Stages fit, supply, run and comparison of a twin whose counted edges carry SUMO calibrators."""
    interval = window["interval"]
    say("fitting routes to the counts; this can take many minutes for a whole day")
    usage = sample_route_usage(net_file=net_file, edge_data_file=edge_data, output_dir=output_dir / "fit",
                               begin=window["begin"], end=window["end"], interval=interval, seed=seed,
                               timeout_seconds=timeout_seconds)
    driven = usage.pop("driven", [])
    report["stages"]["fit"] = {"method": "calibrators", **usage}
    if usage["status"] != "measured":
        return finish("blocked", str(usage.get("reason")).replace(" ", "_"))
    run_dir = output_dir / "run"
    run_dir.mkdir()
    jam_threshold = float(supply.get("calibrator_jam_threshold", JAM_THRESHOLD))
    vehicle = read_vehicle_type(Path(supply["vehicle_type_file"])) if supply.get("vehicle_type_file") else None
    written = write_calibrators(driven=driven, constraints=constraints, output_file=run_dir / "calibrators.add.xml",
                                jam_threshold=jam_threshold,
                                vehicle_type=None if vehicle is None else vehicle["vtype"], net_file=net_file)
    if vehicle is None:
        report["stages"]["fit"]["vehicle_type"] = {
            "basis": "sumo_default", "queue_spacing_m": 7.5,
            "next": "How much road a queued car takes and how fast a queue discharges decide what a counted edge "
                    "before a signal can carry. With a measured queue spacing (aerial photo, astra review "
                    "queue-strips) or a published discharge headway for the city, astra twin vehicle-type fits "
                    "the car to it; ask for such data or look for it, and compare the result with this run."}
    else:
        report["stages"]["fit"]["vehicle_type"] = {"basis": "evidence", "file": str(supply["vehicle_type_file"]),
                                                   **vehicle}
        report["warnings"].append("the vehicle type follows the evidence in vehicle_type_file; it is not a "
                                  "measurement of the fleet on the simulated day")
    report["stages"]["fit"].update(
        calibrated_edges=len(written["calibrated_edges"]),
        counted_edges_without_route=written["counted_edges_without_route"], routes_onward=written["routes_onward"],
        claim_boundary="The counted edges carry the counted flow because a calibrator adds and removes vehicles "
                       "there. Detectors on those edges are not evidence; held-out detectors are.")
    report["artifacts"]["calibrators"] = written["file"]
    if not written["calibrated_edges"]:
        return finish("blocked", "no_fitted_route_crosses_a_counted_edge")
    # Where the road on from a counted edge lets fewer lanes through a chain of short edges than it has.
    peak_of_edge: dict[str, float] = {}
    for (row_begin, row_end, edge_id), value in constraints.items():
        peak_of_edge[edge_id] = max(peak_of_edge.get(edge_id, 0.0), value * 3600.0 / (row_end - row_begin))
    import sumolib

    report["stages"]["lane_continuity"] = lane_continuity(
        sumolib.net.readNet(str(net_file), withInternal=False), driven, set(written["calibrated_edges"]),
        peak_flow_per_hour=peak_of_edge)
    if written["counted_edges_without_route"]:
        report["warnings"].append(f"{len(written['counted_edges_without_route'])} counted edges lie on no fitted "
                                  "route and have no calibrator; their counts are not met")
    groups = _write_loops(run_dir / "e1.add.xml", active, interval=interval)
    report["artifacts"]["detector_loops"] = str(run_dir / "e1.add.xml")
    additional = [run_dir / "calibrators.add.xml", run_dir / "e1.add.xml",
                  _write_road_flows(run_dir, begin=window["begin"], end=window["end"])]
    signal_program, supply_report = _run_signal_programs(net_file, run_dir, supply, signal_program)
    if signal_program is not None:
        additional.insert(0, signal_program)
        report["artifacts"]["signal_programs"] = str(signal_program)
    report["stages"]["supply"] = {
        "status": "measured", "signal_timing": supply.get("signal_timing", "network"), **supply_report,
        "signal_program_file": None if signal_program is None else str(signal_program),
        "time_to_teleport_s": teleport_s, "model": "microscopic",
        "claim_boundary": "Run settings chosen to carry the counted flow; they are not observed signal timing."}
    simulation_end = window["end"] + completion_seconds
    report["window"].update(warmup_s=0, simulation_begin=window["begin"], simulation_end=simulation_end)
    reroute = supply.get("reroute_period_s")
    report["stages"]["supply"]["reroute_period_s"] = None if reroute is None else float(reroute)
    report["stages"]["supply"]["calibrator_jam_threshold"] = jam_threshold
    for warning in report["warnings"]:
        say(warning)
    say(f"driving {clock(window['begin'], window['second_zero_s'])} to {clock(simulation_end, window['second_zero_s'])} in SUMO")
    run = run_calibrated(reroute_period_s=None if reroute is None else float(reroute),
                         net_file=net_file, run_dir=run_dir, additional_files=additional, begin=window["begin"],
                         end=simulation_end, step_length=step_length, seed=seed, time_to_teleport_s=teleport_s,
                         sumo_binary=sumo_binary, sumo_options=run_options, timeout_seconds=timeout_seconds,
                         counts_end=window["end"], stop_at_gridlock=bool(supply.get("stop_at_gridlock", False)),
                         second_zero=window["second_zero_s"])
    report["stages"]["run"] = run
    stopped = run.get("reason", "") if "message" in run else ""
    if stopped:
        if (cut := _complete_hours(report, run, window)) is None:
            return finish("blocked", stopped)
        window, validation_counts_csv = cut, None
        constraints, known = _until(constraints, window["end"]), _until(known, window["end"])
    elif run["status"] != "measured":
        return finish("blocked", "simulation_failed")
    report["artifacts"]["sumo_config"] = run["config"]
    shortfall = calibrator_shortfall(run_dir / "calibrators.xml", constraints)
    counted_total = sum(row["counted"] for row in shortfall)
    run["calibrators"] = {
        "counted": counted_total, "passed": sum(row["passed"] for row in shortfall),
        "inserted": sum(row["inserted"] for row in shortfall), "removed": sum(row["removed"] for row in shortfall),
        "cleared_in_jams": sum(row["cleared"] for row in shortfall),
        "not_inserted": sum(row["not_inserted"] for row in shortfall),
        "edges_passing_under_90_percent": sum(1 for row in shortfall if (row["shortfall_share"] or 0) > 0.1),
        "edges": shortfall}
    totals = run["calibrators"]
    for key in ("inserted", "removed", "not_inserted"):
        totals[f"{key}_share"] = round(totals[key] / counted_total, 4) if counted_total else None
    totals["passed_share"] = round(totals["passed"] / counted_total, 4) if counted_total else None
    totals["cleared_share_of_inserted"] = (round(totals["cleared_in_jams"] / totals["inserted"], 4)
                                           if totals["inserted"] else None)
    if (totals["cleared_share_of_inserted"] or 0) > 0.1:
        report["warnings"].append(
            f"the calibrators took {totals['cleared_in_jams']} of {totals['inserted']} inserted vehicles out of jams; "
            "quote passed_share of the calibrators with the detector error")
    short = [row for row in shortfall if (row["shortfall_share"] or 0) > 0.1]
    if short:
        report["warnings"].append(
            f"{len(short)} calibrated edges passed under 90 % of their count (worst: {short[0]['edge_id']} with "
            f"{short[0]['passed']} of {short[0]['counted']}); not_inserted is flow that found the start of the edge "
            "occupied, look at the junction downstream")
    if run["collisions"] or run["teleports"]:
        report["warnings"].append(f"{run['collisions']} collisions and {run['teleports']} teleports: inspect "
                                  "collisions.xml and sumo.log of the run for the junctions")
    simulated = _simulated_counts(run_dir, groups, active, warmup=0, window=window, mesoscopic=False)
    if isinstance(simulated, str):
        report["stages"]["comparison"] = {"status": "blocked", "reason": simulated}
        return finish("blocked", "detector_bins_missing")
    edge_of = {item.detector_id: item.edge_id for item in active}
    comparison = _write_trajectory_comparison(run_dir / "field-comparison.csv", simulated, known, edge_of, warmup=0,
                                              attribute="e1_nVehContrib")
    report["artifacts"]["comparison"] = str(comparison)
    scores = _scorecards(simulated, active, roles, known, window=window, validation_counts_csv=validation_counts_csv,
                         zero_counts=zero_counts)
    if "fit" in scores["scorecards"]:
        scores["scorecards"]["fit"]["scope"] = ("enforced: a calibrator on the edge of each of these detectors holds "
                                                "the counted flow, so a small error here is not validation")
    report["stages"]["comparison"] = {"status": "measured", **_fit_metrics(comparison, roles), **scores}
    return finish("blocked", stopped) if stopped else finish("measured")


def _road_volumes(*, net_file: Path, output_dir: Path, constraints: dict[tuple[int, int, str], int], window: dict[str, Any],
                  tables: list[Path], counts_year: int | None, holdout: list[str], held_out_edges: list[str]) -> dict[str, Any]:
    """The table of ``road_volumes``; a run is not lost when it cannot be made."""
    begin, end, interval = window["begin"], window["end"], window["interval"]
    if end - begin != 86400:
        return {"status": "blocked", "reason": "counts_do_not_cover_one_day"}
    if 3600 % interval:
        return {"status": "blocked", "reason": "intervals_do_not_add_up_to_hours"}
    counted: dict[str, dict[int, float]] = {}
    for (first, _last, edge_id), count in constraints.items():
        counted.setdefault(edge_id, {})[first] = count
    hours = {edge_id: [sum(row[at] for at in range(begin + 3600 * hour, begin + 3600 * (hour + 1), interval)) for hour in range(24)]
             for edge_id, row in counted.items() if len(row) == 86400 // interval}
    flows = output_dir / "run" / ROAD_FLOWS
    try:
        import sumolib

        return road_volumes(sumolib.net.readNet(str(net_file), withInternal=False), hours, tables, output_dir=output_dir,
                            simulated=simulated_hours(flows, begin=begin) if flows.is_file() else None,
                            counts_year=counts_year, without_stations=holdout, away_from=held_out_edges)
    except (OSError, ValueError, KeyError, ET.ParseError) as error:
        return {"status": "blocked", "reason": f"{type(error).__name__}: {error}"}


def _second_zero(given: str | None, count_tables: list[Path]) -> tuple[int, str]:
    """The time of day of second 0 of the counts, in seconds after midnight, and where it comes from: the request, the
    ``window_begin`` that a source command wrote into ``source.json`` beside its counts, else midnight."""
    if given is not None:
        if not isinstance(given, str) or not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", given):
            raise ValueError("second_zero is a time of day such as 06:00")
        return int(given[:2]) * 3600 + int(given[3:]) * 60, "request"
    found = {}
    for table in count_tables:
        try:
            source = json.loads((table.parent / "source.json").read_text(encoding="utf-8"))
            begin, end = (datetime.fromisoformat(source[key]) for key in ("window_begin", "window_end"))
            named = Path(source["counts_csv"]).name == table.name
        except (OSError, ValueError, KeyError, TypeError):
            continue
        # A table rewritten to other seconds no longer lies in the window its source.json names. One hour more: a day with a change of the clocks.
        last = max((float(row["end"]) for row in read_csv_rows(table)), default=0.0)
        if named and last <= (end - begin).total_seconds() + 3600:
            found[table] = begin.hour * 3600 + begin.minute * 60
    if len(set(found.values())) > 1 or (found and len(found) < len(count_tables) and set(found.values()) != {0}):
        raise ValueError("the tables of counts_csv do not begin at the same time of day, or not all say when: give second_zero")
    return (next(iter(found.values())), "source.json") if found else (0, "assumed_midnight")


def run_detector_twin(*, net_file: Path, detectors_csv: Path | None, counts_csv: Path | list[Path] | None,
                      output_dir: Path,
                      detector_mapping_csv: Path | None = None, begin: int | None = None, end: int | None = None,
                      max_snap_distance_m: float = 20.0, completion_seconds: int = 1800, seed: int = 42,
                      step_length: float = 1.0, max_routes: int = 5000, max_hops: int = 200,
                      route_sampler_optimize: str | None = None, sumo_binary: str = "sumo",
                      timeout_seconds: float = 3600.0, map_only: bool = False,
                      osm_file: Path | None = None, timing_rounds: int = 2, fit_method: str = "dynamic",
                      holdout_detectors: Iterable[str] = (), validation_counts_csv: Path | None = None,
                      route_prior: dict[str, float] | None = None, supply: dict[str, Any] | None = None,
                      holdout_rotation: dict[str, int] | None = None,
                      repeat_counts_csv: Path | list[Path] | list[list[Path]] | None = None,
                      zero_counts: str | list[str] = "check",
                      prior_volumes_csv: Path | list[Path] | None = None,
                      counts_year: int | None = None, second_zero: str | None = None) -> dict[str, Any]:
    """Run the stages in order into a new directory and return the report written to ``twin.manifest.json``.

    ``fit_method`` ``dynamic`` (default) fits vehicles and departure times so that every counted crossing of a
    route falls into its interval at the simulated travel times, then retimes the vehicles after each run
    (``twin_calibration``). ``route_sampler`` uses SUMO's routeSampler, which ignores travel times, and moves each
    vehicle by the time it missed its first counted edge after each run; ``route_sampler_optimize`` is None for its
    random sampling or ``full`` for its linear program. Either way the run is repeated ``timing_rounds`` times and
    the round with the smallest error on the fitted detectors is reported.
    ``calibrators`` puts a SUMO calibrator on every counted edge that adds and removes vehicles to hold the counted
    flow, with routes onward from a two-step routeSampler fit (``twin_calibrators``); the run starts at ``begin``,
    is not repeated, and teleports after 300 s unless ``supply`` says otherwise. Its counted detectors are
    enforced, so only held-out detectors and what the calibrators could not insert say anything about the twin.
    ``whole_trips`` drives every fitted route from its start to its end, with routes fitted in one step, in SUMO's
    mesoscopic model with limited junction control and without calibrators. It gives volumes, not queues or travel
    times: junctions hold almost nobody back.

    Validation that does not reuse the fitted observations: ``holdout_detectors`` are left out of the fit and
    scored on their counts; ``validation_counts_csv`` holds counts of the same detectors on another day or window,
    in the same clock as ``counts_csv``, scored against the simulated counts with the fit counts as the baseline.
    ``holdout_rotation`` (``{"folds": 5, "fold": 1}``) holds out the fold's share of the counted sections instead of
    named detectors, whole corridors together: one run per fold, read together by ``astra twin report``.
    ``repeat_counts_csv`` (one table or several of one comparable day, on the clock of ``counts_csv``; several days as a
    list of lists, one per day) is what ``stages.report`` holds the twin's error against; ``twin_report`` says what the
    report holds.
    ``second_zero`` (``HH:MM``) is the time of day of second 0 of the counts. Left out, it is the ``window_begin`` in the
    ``source.json`` beside ``counts_csv``, else midnight (``window.second_zero_from`` in the manifest says which). The gridlock
    rule needs it to find the night, and every printed time of day uses it.
    ``zero_counts`` ``check`` (default) reads an hour or more of zeros where a detector should have counted traffic as
    unknown (``unlikely_zeros``), because a calibrator told zero removes every vehicle of the road; ``trust`` keeps
    them, and a list of detector ids those of these detectors, for roads closed or turned round at fixed hours.
    A run over one whole day also writes ``road-volumes.csv`` (``road_volumes``): the best known volume of every road
    with its source and range, and the simulated one of ``calibrators`` and ``whole_trips``. ``prior_volumes_csv`` gives
    it one or several tables of volumes per road, the first that knows a road is used; ``counts_year``, the year of the
    counts, tells how old a measured volume is. The tables do not reach the fit.
    ``supply`` changes the run, not the network file: ``signal_timing`` ``network`` (default), ``actuated``
    (every fixed-time program run as a gap-actuated one with greens between ``min_green_s`` and ``max_green_s``),
    ``arms`` (approaches that face each other or arrive side by side share a green),
    or ``webster`` (fixed-time cycle and splits by Webster's method for the fitted demand), see ``twin_supply``; or
    a ``signal_program_file`` of your own; ``time_to_teleport_s`` (default -1, never);
    ``ignore_junction_blocker_s`` (a vehicle that waited that long ignores a vehicle blocking the junction);
    ``unserved_phases`` says what happens when the network's signal programs hold phases that serve only links the
    network does not have (a passenger network cut from a multimodal one): ``replan`` (default: netconvert plans
    every program again for this network, the run uses the copy ``network.net.xml`` in the output directory, see
    ``twin_supply.replanned_network``; with a ``signal_program_file`` it acts as ``shorten``), ``shorten`` (such a
    phase is held at 5 s), ``skip`` (left out) or ``keep``, see ``twin_supply.served_programs``;
    ``reroute_period_s`` (calibrators and whole_trips: every vehicle looks for the fastest path to its destination that often, by the travel
    times of the last ten minutes; whole trips then keep off roads for destination traffic only, see
    ``twin_calibrators.close_destination_roads``, calibrators do not);
    ``whole_trips_model`` (whole_trips only): ``mesoscopic`` (default) or ``microscopic``, with full junctions and signals;
    ``vehicle_type_file`` (calibrators only): the ``vehicle-type.json`` of
    ``twin_vehicle_type.fit_vehicle_type``, a car fitted to cited evidence on queue spacing and discharge headway;
    ``stop_at_gridlock`` (calibrators and whole_trips, default false: the run ends when the gridlock rule of the report is met, and
    the hours before are compared and reported);
    ``calibrator_jam_threshold`` (calibrators only, default 0: the calibrators delete no queued vehicle; SUMO's own
    default 0.5 deletes the vehicles entering an edge whose queue reaches back to its start, which an ordinary
    red-light queue does on an edge shorter than about 200 m, see ``twin_calibrators.JAM_THRESHOLD``);
    ``mesoscopic`` (queue-based edges, counted from the vehicles' crossing times).
    """
    net_file = Path(net_file).resolve(strict=True)
    if counts_csv is None and not map_only:
        raise ValueError("counts_csv is required unless map_only is set")
    count_tables = [] if counts_csv is None else [
        Path(path).resolve(strict=True) for path in (counts_csv if isinstance(counts_csv, (list, tuple)) else [counts_csv])]
    if counts_csv is not None and not count_tables:
        raise ValueError("counts_csv needs at least one table")
    counts_csv = count_tables[0] if count_tables else None
    second_zero_s, second_zero_from = _second_zero(second_zero, count_tables)
    if (detectors_csv is None) == (detector_mapping_csv is None):
        raise ValueError("give detectors_csv, or a reviewed detector_mapping_csv, not both")
    table = Path(detectors_csv or detector_mapping_csv).resolve(strict=True)
    output_dir = Path(output_dir).resolve()
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError("output_dir must be new or empty")
    if completion_seconds <= 0 or max_snap_distance_m <= 0:
        raise ValueError("completion_seconds and max_snap_distance_m must be positive")
    if fit_method not in {"dynamic", "route_sampler", "calibrators", "whole_trips"}:
        raise ValueError("fit_method must be dynamic, route_sampler, calibrators or whole_trips")
    prior_tables = [] if prior_volumes_csv is None else [Path(path).resolve(strict=True) for path in (
        prior_volumes_csv if isinstance(prior_volumes_csv, (list, tuple)) else [prior_volumes_csv])]
    _check_zero_counts(zero_counts)
    holdout = {str(detector_id).strip() for detector_id in holdout_detectors}
    if holdout and holdout_rotation:
        raise ValueError("give holdout_detectors or holdout_rotation, not both")
    if holdout_rotation is not None and set(holdout_rotation) != {"folds", "fold"}:
        raise ValueError("holdout_rotation takes folds and fold")
    repeat_days = [[path.resolve(strict=True) for path in day] for day in comparable_days(repeat_counts_csv)]
    validation_counts_csv = None if validation_counts_csv is None else Path(validation_counts_csv).resolve(strict=True)
    supply = dict(supply or {})
    signal_program = supply.get("signal_program_file")
    signal_program = None if signal_program is None else Path(signal_program).resolve(strict=True)
    if set(supply) - {"signal_timing", "signal_program_file", "time_to_teleport_s", "min_green_s", "max_green_s",
                      "mesoscopic", "ignore_junction_blocker_s", "reroute_period_s", "unserved_phases",
                      "calibrator_jam_threshold", "stop_at_gridlock", "vehicle_type_file", "whole_trips_model"}:
        raise ValueError("supply takes signal_timing, signal_program_file, time_to_teleport_s, min_green_s, "
                         "max_green_s, mesoscopic, ignore_junction_blocker_s, reroute_period_s, unserved_phases, "
                         "calibrator_jam_threshold, stop_at_gridlock, vehicle_type_file and whole_trips_model")
    if supply.get("signal_timing", "network") not in {"network", "actuated", "arms", "webster"} or (
            signal_program is not None and supply.get("signal_timing", "network") != "network"):
        raise ValueError("supply.signal_timing must be network, actuated, arms or webster, and only network takes a "
                         "signal_program_file")
    enforced, whole_trips = fit_method == "calibrators", fit_method == "whole_trips"
    if "vehicle_type_file" in supply:
        if not enforced:
            raise ValueError("supply.vehicle_type_file belongs to fit_method calibrators")
        read_vehicle_type(Path(supply["vehicle_type_file"]).resolve(strict=True))
    # Calibrators keep inserting whatever happens downstream, so a deadlock must be able to dissolve.
    teleport_s = float(supply.get("time_to_teleport_s", TIME_TO_TELEPORT_S if enforced or whole_trips else -1))
    mesoscopic = bool(supply.get("mesoscopic", False))
    if supply.get("unserved_phases", "replan") not in {"replan", "shorten", "skip", "keep"}:
        raise ValueError("supply.unserved_phases is replan, shorten, skip or keep")
    if supply.get("reroute_period_s") is not None and (not (enforced or whole_trips) or not float(supply["reroute_period_s"]) > 0):
        raise ValueError("supply.reroute_period_s is a positive number of seconds and belongs to fit_method calibrators and whole_trips")
    if "whole_trips_model" in supply and (not whole_trips or supply["whole_trips_model"] not in {"mesoscopic", "microscopic"}):
        raise ValueError("supply.whole_trips_model is mesoscopic or microscopic and belongs to fit_method whole_trips")
    jam_threshold = supply.get("calibrator_jam_threshold")
    if jam_threshold is not None and (not enforced or not 0 <= float(jam_threshold) <= 1):
        raise ValueError("supply.calibrator_jam_threshold is between 0 and 1 and belongs to fit_method calibrators")
    if (enforced or whole_trips) and ("mesoscopic" in supply or supply.get("signal_timing") == "webster"):
        raise ValueError(f"fit_method {fit_method} takes neither supply.mesoscopic nor signal_timing webster")
    if "stop_at_gridlock" in supply and (not isinstance(supply["stop_at_gridlock"], bool) or not (enforced or whole_trips)):
        raise ValueError("supply.stop_at_gridlock is true or false and belongs to fit_method calibrators and whole_trips")
    if supply.get("stop_at_gridlock") and not CAN_ASK_TO_STOP:
        raise ValueError("supply.stop_at_gridlock does not work on Windows: SUMO can only be killed there, and the hours before the "
                         "gridlock would be lost. Leave it out: the run says when the gridlock begins, goes on, and its report "
                         "covers the hours before")
    blocker_s = supply.get("ignore_junction_blocker_s")
    if blocker_s is not None and not float(blocker_s) > 0:
        raise ValueError("supply.ignore_junction_blocker_s must be positive")
    run_options = (*(MESOSCOPIC_OPTIONS if mesoscopic else ()),
                   *(("--ignore-junction-blocker", f"{float(blocker_s):g}") if blocker_s is not None else ()))
    output_dir.mkdir(parents=True, exist_ok=True)
    inputs = {name: {"path": str(path), "sha256": file_sha256(path)}
              for name, path in (("net_file", net_file), ("detectors", table),
                                 *((("counts_csv" if number == 0 else f"counts_csv_{number}"), path)
                                   for number, path in enumerate(count_tables)),
                                 *((("repeat_counts_csv" if number == 0 else f"repeat_counts_csv_{number}"), path)
                                   for number, path in enumerate(path for day in repeat_days for path in day)),
                                 ("validation_counts_csv", validation_counts_csv),
                                 ("signal_program_file", signal_program),
                                 *((("prior_volumes_csv" if number == 0 else f"prior_volumes_csv_{number}"), path)
                                   for number, path in enumerate(prior_tables)))
              if path is not None}
    report: dict[str, Any] = {"schema": SCHEMA, "status": "blocked", "reason": "", "inputs": inputs,
                              "settings": {"fit_method": fit_method, "seed": seed, "step_length": step_length,
                                           "completion_seconds": completion_seconds, "supply": dict(supply), "zero_counts": zero_counts,
                                           "holdout_detectors": sorted(holdout)},
                              "stages": {}, "artifacts": {}, "warnings": []}
    manifest = output_dir / "twin.manifest.json"

    volume_inputs: dict[str, Any] = {}

    def finish(status: str, reason: str = "") -> dict[str, Any]:
        report.update(status=status, reason=reason)
        compared = report["stages"].get("comparison", {}).get("status") == "measured"
        if compared and status == "measured" and volume_inputs:  # a run that was stopped has only part of the day
            report["stages"]["road_volumes"] = _road_volumes(output_dir=output_dir, **volume_inputs)
        if compared and (status == "measured" or "complete_until" in report["window"]):
            try:
                report["stages"]["report"] = twin_report([load_run(output_dir, report)], repeat_counts=repeat_days)
            except Exception as error:  # noqa: BLE001 - a report that fails must not lose a finished run
                # The run is measured without it: the report can be made again with astra twin report.
                report["stages"]["report"] = {"status": "blocked", "reason": f"{type(error).__name__}: {error}"}
        folder = Path(report["artifacts"].get("sumo_config") or output_dir / "run" / "twin.sumocfg").parent
        if "run" in report["stages"] and (folder / "summary.xml").is_file():
            window = report["window"]
            warmup = int(window.get("warmup_s") or 0)
            verdict = gridlock(folder / "summary.xml", begin=window["begin"], end=window["end"], warmup_s=warmup, unfinished=True,
                               second_zero=window["second_zero_s"])
            report["stages"]["run"]["gridlock"] = verdict
            if verdict.get("gridlock"):
                report["warnings"].insert(0, gridlock_text(verdict, folder / "sumo.log", warmup_s=warmup))
            elif "gridlock" not in verdict:
                report["warnings"].append(f"no verdict on gridlock ({verdict['reason']}): this does not say that the traffic flowed"
                                          + ("; stop_at_gridlock could not act" if supply.get("stop_at_gridlock") else ""))
        report["inputs_unchanged"] = all(file_sha256(Path(row["path"])) == row["sha256"] for row in inputs.values())
        report["claim_boundary"] = ("Simulated detector counts under routes fitted to the observed counts. Origins and "
                                    "destinations, signal timing and network correctness are not established.")
        report["artifacts"]["manifest"] = str(manifest)
        write_json_atomic(manifest, report)
        return report

    # Signal programs made for the network of the run, where the network came with phases that serve none of its links.
    if supply.get("unserved_phases", "replan") == "replan" and not map_only:
        replanned: dict[str, Any] = {"status": "no_effect", "reason": "a_signal_program_file_was_given", "file": None}
        if signal_program is None:
            replanned = replanned_network(net_file, output_dir / "network.net.xml", timeout_seconds=timeout_seconds)
        report["stages"]["signal_replan"] = replanned
        if replanned["file"]:
            net_file = Path(replanned["file"])
            report["artifacts"]["network"] = replanned["file"]
        elif replanned["status"] == "blocked":
            report["warnings"].append("netconvert could not plan the signal programs again for this network; the "
                                      "phases that serve none of its links are held at 5 s instead")
        # What a given program file, or a network that could not be replanned, still gets.
        supply["unserved_phases"] = "shorten"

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
    if len(count_tables) > 1:
        # Several days: fit their mean, which carries less day-to-day noise than any one day.
        typical = mean_counts(count_tables, output_dir / "counts-typical-day.csv", zero_counts=zero_counts)
        report["stages"]["typical_day"] = {"status": "measured", **typical}
        counts_csv = Path(typical["file"])
    window = read_counts(counts_csv, begin=begin, end=end, zero_counts=zero_counts) | {"second_zero_s": second_zero_s}
    counts, interval = window["counts"], window["interval"]
    active_ids = {item.detector_id for item in active}
    if holdout - active_ids:
        return finish("blocked", "holdout_detectors_not_active: " + " ".join(sorted(holdout - active_ids)[:10]))
    if isinstance(zero_counts, list) and set(zero_counts) - active_ids:
        return finish("blocked", "zero_counts_detectors_not_active: " + " ".join(sorted(set(zero_counts) - active_ids)[:10]))
    known = {key: value for key, value in counts.items() if key[0] in active_ids}
    edges, connections = read_net(net_file)
    import sumolib

    net = sumolib.net.readNet(str(net_file), withInternal=False)
    lanes_of_edge = {edge_id: {lane.getIndex() for lane in _passenger_lanes(net.getEdge(edge_id))}
                     for edge_id in {item.edge_id for item in active}}
    if holdout_rotation:
        counted = {key[0] for key in known}
        whole = [item for item in active if item.full_cross_section and item.detector_id in counted]
        folds = int(holdout_rotation["folds"])
        sections = {item.edge_id for item in whole}
        series: dict[str, dict[int, float]] = {}
        for item in whole:
            series[item.detector_id] = {key[1]: value for key, value in known.items() if key[0] == item.detector_id}
        edge_of_detector = {item.detector_id: item.edge_id for item in whole}
        one_counter = [{edge_of_detector[name] for name in group}
                       for group in same_counter(series, (window["end"] - window["begin"]) // window["interval"])]
        out = set(rotation_fold(corridor_groups(net, sections, max_size=-(-len(sections) // max(folds, 1)), one_counter=one_counter),
                                folds=folds, fold=int(holdout_rotation["fold"])))
        # Every detector on a section left out goes with it, also one that counts a single lane there.
        holdout = {item.detector_id for item in active if item.edge_id in out}
        report["settings"].update(holdout_detectors=sorted(holdout), holdout_rotation=dict(holdout_rotation))
    # Held-out detectors take no part in the fit, also not in choosing candidate routes; they are only scored.
    constraints, roles = edge_constraints([item for item in active if item.detector_id not in holdout],
                                          {key: value for key, value in known.items() if key[0] not in holdout},
                                          passenger_lanes=lanes_of_edge)
    roles.update({detector_id: "holdout" for detector_id in holdout})
    bins = (window["end"] - window["begin"]) // interval
    report["window"] = {"begin": window["begin"], "end": window["end"], "interval": interval,
                        "second_zero_s": second_zero_s, "second_zero_from": second_zero_from,
                        "simulation_end": window["end"] + completion_seconds}
    report["stages"]["counts"] = {
        "status": "measured" if constraints else "blocked", "rows_in_window": len(counts),
        "rows_outside_window": window["rows_outside_window"],
        "rows_of_detectors_not_active": len(counts) - len(known),
        "zeros_read_as_unknown": window["zeros_read_as_unknown"],
        "detectors_with_counts": len({key[0] for key in known}),
        "unknown_detector_bins": len(active) * bins - len(known),
        "fit_detectors": sum(role == "fit" for role in roles.values()),
        "compare_only_detectors": sum(role == "compare_only" for role in roles.values()),
        "holdout_detectors": sum(role == "holdout" for role in roles.values()),
        "fit_detectors_without_counts": sum(role == "fit" and detector_id not in {key[0] for key in known}
                                            for detector_id, role in roles.items()),
        "constrained_edges": len({key[2] for key in constraints}), "edge_constraints": len(constraints)}
    if window["zeros_read_as_unknown"]:
        rows = window["zeros_read_as_unknown"]
        report["warnings"].append(
            f"{len(rows)} runs of zeros at {len({row['detector_id'] for row in rows})} detectors stand where traffic was "
            f"expected (first: {rows[0]['detector_id']}, about {rows[0]['expected_about']} vehicles) and are read as "
            "unknown; a road that is closed or changes its direction at fixed hours looks the same: name its detectors in "
            "zero_counts to keep their zeros")
    # Capacity before demand: a counted flow that a signal cannot pass will not be met by any routes.
    peak: dict[str, float] = {}
    for (detector_id, row_begin, row_end), value in known.items():
        peak[detector_id] = max(peak.get(detector_id, 0.0), value * 3600.0 / (row_end - row_begin))
    capacity = signal_capacity_check(net, net_file, peak, {
        item.detector_id: item.edge_id for item in active if item.full_cross_section})
    report["stages"]["capacity"] = capacity
    if capacity["above_capacity_at_most"]:
        worst = capacity["approaches"][0]
        report["warnings"].append(
            f"{capacity['above_capacity_at_most']} counted flows exceed what the next signal can pass even with its "
            f"longest green (worst: {worst['counted_peak_per_hour']} vehicles an hour at {worst['detector_id']} "
            f"against {worst['capacity_at_most_per_hour']} at {worst['controller']}); the run will queue there")
    if capacity["places_to_audit"]:
        report["warnings"].append(
            f"{len(capacity['places_to_audit'])} counted flows are above {capacity['audit_trigger_ratio']:.0%} of what the next "
            "signal passes as written: look at these places (counter, lanes, turns, green) before the run; "
            "stages.capacity.places_to_audit names them")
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
    volume_inputs.update(net_file=net_file, constraints=constraints, window=window, tables=prior_tables,
                         counts_year=counts_year, holdout=sorted(holdout),
                         held_out_edges=sorted({item.edge_id for item in active if item.detector_id in holdout}))
    if enforced or whole_trips:
        return (_run_with_calibrators if enforced else _run_whole_trips)(
            report, finish, net_file=net_file, output_dir=output_dir, edge_data=edge_data, constraints=constraints,
            active=active, roles=roles, known=known, window=window, seed=seed, step_length=step_length,
            completion_seconds=completion_seconds, sumo_binary=sumo_binary, timeout_seconds=timeout_seconds,
            supply=supply, signal_program=signal_program, teleport_s=teleport_s, run_options=run_options,
            validation_counts_csv=validation_counts_csv, zero_counts=zero_counts)

    # Stage 3: candidate routes through the detectors.
    seen_by_fit = [item for item in active if roles.get(item.detector_id) != "holdout"]
    anchors = [Detector(item.detector_id, "", "", item.edge_id, f"{item.edge_id}_{item.lane_indices[0]}", item.pos,
                        str(interval), "", "active") for item in seen_by_fit]
    missing_edges = sorted({item.edge_id for item in active} - set(edges))
    if missing_edges:
        return finish("blocked", "detector_edges_without_passenger_connections: " + " ".join(missing_edges[:10]))
    sources, sinks = boundary_edges(edges, connections)
    anchored = build_detector_anchored_routes(anchors, sources=sources, sinks=sinks, connections=connections,
                                              max_hops=max_hops)
    boundary = build_boundary_routes(sources=sources, sinks=sinks, connections=connections, max_routes=max_routes,
                                     max_hops=max_hops, min_edges=2)
    local = build_local_routes({item.detector_id: item.edge_id for item in seen_by_fit}, connections,
                               {edge_id: edge.length for edge_id, edge in edges.items()})
    routes = merge_routes([*anchored, *local], boundary, max_routes=max_routes)
    on_route = {edge_id for route in routes for edge_id in route.edges}
    unsupported = sorted(item.detector_id for item in seen_by_fit if item.edge_id not in on_route)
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
    window_model = Window(window["begin"], interval, bins, lead_s=interval)
    # The simulation starts one count interval before the counts, so a vehicle can be sent early enough to cross
    # its detector inside the interval it was fitted for.
    warmup = interval
    identifiability = audit_route_sensor_incidence(candidates, edge_data)
    report["stages"]["fit"] = {
        "status": "blocked", "method": fit_method,
        # Counts rarely decide the routes: nullity is the number of free route directions they leave open.
        "identifiability": {key: identifiability.get(key)
                            for key in ("identifiability_status", "rank", "nullity", "shape")}}
    lengths = {edge_id: edge.length for edge_id, edge in edges.items()}
    # Only edges with a count in the window: a fitted detector without any count constrains nothing.
    fit_positions = {edge_id: position for edge_id, position in _fit_positions(active, roles).items()
                     if any(key[2] == edge_id for key in constraints)}
    targets = {(edge_id, (first - window["begin"]) // interval): count
               for (first, _last, edge_id), count in constraints.items()}
    if fit_method == "route_sampler":
        fit = run_route_sampler(candidate_manifest_csv=candidates, edge_data_file=edge_data,
                                output_dir=output_dir / "fit", prefix="twin", begin=window["begin"],
                                end=window["end"], interval=interval, seed=seed, optimize=route_sampler_optimize,
                                timeout_seconds=timeout_seconds)
        fitted = fit.get("status") in {"pass", "partial"}
        report["stages"]["fit"].update(
            status="measured" if fitted else "blocked", route_sampler_status=fit.get("status"),
            vehicles=fit.get("demand_vehicle_count"), constraint_match_fraction=fit.get("constraint_match_fraction"),
            mismatch=fit.get("mismatch"), route_sampler_report=str(output_dir / "fit" / "twin_route_sampler_command.json"),
            error=fit.get("error") or fit.get("reason"))
        if not fitted:
            return finish("blocked", f"route_sampler_{fit.get('status')}")
        if not fit.get("demand_vehicle_count"):
            return finish("no_effect", "fitted_demand_has_no_vehicle")
        first_demand = Path(fit["demand_route_file"])
        demand: _Demand | _DynamicDemand = _Demand(first_demand, warmup=warmup)
    else:
        speeds = {edge_id: net.getEdge(edge_id).getSpeed() for edge_id in edges}
        weights_of = _prior(route_prior, lengths, net)
        demand = _DynamicDemand([(route.route_id, route.edges) for route in routes], fit_positions, targets,
                                window_model, lengths=lengths, free_flow=free_flow_travel_times(lengths, speeds),
                                prior=weights_of, seed=seed, warmup=warmup)
        (output_dir / "fit").mkdir(exist_ok=True)
        first_demand = output_dir / "fit" / "twin_demand.rou.xml"
        demand.write(first_demand)
        static = demand.static_match()
        report["stages"]["fit"].update(
            status="measured" if demand.vehicles else "blocked", vehicles=len(demand.vehicles),
            routes_used=len({vehicle.route_id for vehicle in demand.vehicles}),
            candidate_routes_with_a_count=len(demand.model.route_ids),
            constraint_match_fraction=static["match_fraction"], unmet_count=static["unmet"],
            route_prior=route_prior or {"capacity_power": 0.0, "length_scale_m": None})
        if not demand.vehicles:
            return finish("no_effect", "fitted_demand_has_no_vehicle")
    report["artifacts"]["demand"] = str(first_demand)
    crowded = _departures_over_capacity(first_demand, net, begin=window["begin"], interval=interval)
    report["stages"]["fit"]["departures_over_lane_capacity"] = {"edge_intervals": len(crowded), "largest": crowded[:10]}
    if crowded:
        report["warnings"].append(
            f"{len(crowded)} edge intervals start more vehicles than their lanes can let in; the run may not complete")

    # Stage 5: run with a loop on every counted lane, retime, run again, and compare.
    slow_signals = long_signal_cycles(net_file)
    if slow_signals:
        report["warnings"].append(
            f"{len(slow_signals)} signal programs have a cycle above {LONG_CYCLE_S:g} s (longest "
            f"{slow_signals[0]['cycle_s']} s at {slow_signals[0]['tls_id']}); their approaches may queue without end")
    loops = output_dir / "detectors.add.xml"
    groups = _write_loops(loops, active, interval=interval)
    report["artifacts"]["detector_loops"] = str(loops)
    report["window"].update(warmup_s=warmup, simulation_end=window["end"] + warmup + completion_seconds)
    run_expected = output_dir / "expected-counts-run.csv"
    write_csv(run_expected, [{"detector_id": key[0], "edge_id": edge_of[key[0]], "begin": key[1] + warmup,
                              "end": key[2] + warmup, "expected_total": value}
                             for key, value in sorted(known.items())],
              ["detector_id", "edge_id", "begin", "end", "expected_total"])
    safe_roles = {safe_id(key): role for key, role in roles.items()}
    fit_loops = {loop for detector_id, loop_ids in groups.items() for loop in loop_ids
                 if safe_roles.get(detector_id) == "fit"}
    edge_of_loop = {loop: edge_of[item.detector_id] for item in active for loop in groups.get(safe_id(item.detector_id), [])
                    if loop in fit_loops}
    supply_report: dict[str, Any] = {}
    if supply.get("signal_timing") == "actuated":
        supply_report = actuated_programs(net_file, output_dir / "fit" / "actuated-signals.add.xml",
                                          min_green_s=float(supply.get("min_green_s", MIN_GREEN_S)),
                                          max_green_s=float(supply.get("max_green_s", MAX_GREEN_S)))
        signal_program = Path(supply_report["file"]) if supply_report["file"] else None
        report["artifacts"]["signal_programs"] = supply_report["file"]
    elif supply.get("signal_timing") == "arms":
        supply_report = arm_programs(net_file, output_dir / "fit" / "arm-signals.add.xml")
        signal_program = Path(supply_report["file"]) if supply_report["file"] else None
        report["artifacts"]["signal_programs"] = supply_report["file"]
    elif supply.get("signal_timing") == "webster":
        supply_report = webster_programs(net_file, first_demand, output_dir / "fit" / "webster-signals.add.xml",
                                         begin_s=0.0, end_s=float(window["end"] + warmup),
                                         min_green_s=float(supply.get("min_green_s", MIN_GREEN_S)))
        signal_program = Path(supply_report["file"]) if supply_report["file"] else None
        report["artifacts"]["signal_programs"] = supply_report["file"]
    if supply.get("unserved_phases", "shorten") != "keep":
        served = served_programs(net_file, output_dir / "fit" / "served-signals.add.xml", programs_file=signal_program,
                                 mode=supply.get("unserved_phases", "shorten"))
        supply_report.update({key: value for key, value in served.items() if key != "file"})
        if served["file"]:
            signal_program = Path(served["file"])
            report["artifacts"]["signal_programs"] = served["file"]
    report["stages"]["supply"] = {
        "status": "measured", "signal_timing": supply.get("signal_timing", "network"), **supply_report,
        "signal_program_file": None if signal_program is None else str(signal_program),
        "time_to_teleport_s": teleport_s, "model": "mesoscopic" if mesoscopic else "microscopic",
        "ignore_junction_blocker_s": None if blocker_s is None else float(blocker_s),
        "claim_boundary": "Run settings chosen to carry the fitted demand; they are not observed signal timing."}
    rounds: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    for number in range(timing_rounds + 1):
        run_dir = output_dir / ("run" if number == 0 else f"run-timed-{number}")
        demand_file = output_dir / "fit" / f"twin_demand_timed_{number}.rou.xml"
        demand.write(demand_file)
        run = run_point_detector_demand(
            net_file=net_file, route_file=demand_file, e1_additional_file=loops, expected_counts_csv=run_expected,
            output_dir=run_dir, end_s=float(window["end"] + warmup + completion_seconds), sumo_binary=sumo_binary,
            step_length=step_length, seed=seed, timeout_seconds=timeout_seconds, loop_groups=groups,
            signal_program_file=signal_program, time_to_teleport_s=teleport_s,
            sumo_options=run_options)
        completion = run.get("completion") or {}
        ran_to_end = (run.get("native_status") == "pass" and bool(completion)
                      and (run.get("stall_monitor") or {}).get("status") == "completed")
        if mesoscopic:
            simulated = _simulated_counts(run_dir, groups, active, warmup=warmup, window=window, mesoscopic=True)
            if isinstance(simulated, str):
                measured, metrics = False, None
            else:
                run["field_comparison"] = str(_write_trajectory_comparison(
                    run_dir / "trajectory-comparison.csv", simulated, known, edge_of, warmup=warmup))
                measured, metrics = ran_to_end, _fit_metrics(Path(run["field_comparison"]), roles)
        else:
            measured = ran_to_end and run.get("missing_field_bins") == 0
            metrics = _fit_metrics(Path(run["field_comparison"]), roles) if run.get("missing_field_bins") == 0 else None
        loaded = int(completion.get("loaded", 0))
        row = {"round": number, "measured": measured, "run": run, "run_dir": run_dir, "demand": demand_file,
               "metrics": metrics, "completion": completion, "vehicles": demand.count(),
               "arrived_share": round(int(completion.get("arrived", 0)) / loaded, 4) if loaded else None}
        rounds.append(row)
        if measured and (best is None or metrics["fit"]["MAE"] < best["metrics"]["fit"]["MAE"]):
            best = row
        if not measured or number == timing_rounds:
            break
        row["retime"] = demand.retime(run_dir, run["instant_to_periodic_ids"], edge_of_loop, fit_loops, round_=number)
    chosen = best or rounds[0]
    run, completion, measured = chosen["run"], chosen["completion"], chosen["measured"]
    run_dir = chosen["run_dir"]
    report["stages"]["timing"] = {
        "status": "measured" if len(rounds) > 1 else "no_effect", "chosen_round": chosen["round"],
        "selected_by": "MAE of the fitted detectors (in-sample)",
        "rounds": [{"round": row["round"], "measured": row["measured"], "arrived_share": row["arrived_share"],
                    "vehicles": row["vehicles"],
                    "MAE": None if row["metrics"] is None else row["metrics"]["fit"]["MAE"],
                    **({"retime": row["retime"]} if "retime" in row else {}),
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
        "long_signal_cycles": slow_signals[:10], "health": run_health(run_dir)}
    report["artifacts"]["comparison"] = run.get("field_comparison")
    stop = (run.get("stall_monitor") or {}).get("stop")
    if isinstance(stop, dict):  # every running vehicle stood still: where and since when
        report["stages"]["run"]["standstill"] = {
            "since_s": stop.get("stopped_since_s"), "vehicles": len(stop.get("vehicles") or {}),
            "blocked_lanes": (stop.get("blocked_lanes") or [])[:20], "state": (stop.get("state") or {}).get("path")}
    simulated = _simulated_counts(run_dir, groups, active, warmup=warmup, window=window, mesoscopic=mesoscopic)
    scores = ({"scorecards": None, "scorecards_reason": simulated} if isinstance(simulated, str) else
              _scorecards(simulated, active, roles, known, window=window, validation_counts_csv=validation_counts_csv,
                          zero_counts=zero_counts))
    scores["identifiability"] = _what_counts_leave_open(identifiability, routes, active, roles)
    if not measured:
        if chosen["metrics"] is not None:
            # The bins exist but come from a run that stopped early: numbers for diagnosis, not a result.
            report["stages"]["comparison"] = {"status": "blocked", "reason": "run_did_not_reach_its_end",
                                              **chosen["metrics"], **scores}
        return finish("blocked", "simulation_stopped_early" if chosen["metrics"] is not None
                      else (run.get("stall_monitor") or {}).get("start_failure") or "detector_bins_missing")
    if unfinished:
        report["warnings"].append(f"{unfinished} of {loaded} vehicles had not arrived when the run ended; "
                                  "detectors downstream of where they wait count too few")
    if completion.get("collisions") or completion.get("teleports"):
        report["warnings"].append(f"{completion.get('collisions', 0)} collisions and {completion.get('teleports', 0)} "
                                  "teleports: inspect collisions.xml of the run for the junctions")
    config = run_dir / "twin.sumocfg"
    additional = "e1.add.xml" if signal_program is None else "signal-programs.add.xml,e1.add.xml"
    config.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<configuration>\n    <input>\n'
        '        <net-file value="network.net.xml"/>\n        <route-files value="demand.rou.xml"/>\n'
        f'        <additional-files value="{additional}"/>\n    </input>\n    <time>\n'
        f'        <begin value="0"/>\n        <end value="{window["end"] + warmup + completion_seconds}"/>\n'
        f'        <step-length value="{step_length:g}"/>\n    </time>\n'
        f'    <processing>\n        <time-to-teleport value="{teleport_s:g}"/>\n    </processing>\n'
        + ('    <mesoscopic>\n        <mesosim value="true"/>\n        <meso-junction-control value="true"/>\n'
           '    </mesoscopic>\n' if mesoscopic else '') + '</configuration>\n',
        encoding="utf-8")
    report["artifacts"]["sumo_config"] = str(config)
    report["stages"]["comparison"] = {"status": "measured", **chosen["metrics"], **scores}
    return finish("measured")
