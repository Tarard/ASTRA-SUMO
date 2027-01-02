from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, nullcontext
import csv
import gzip
import math
import os
import re
from importlib.util import find_spec
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Iterator, Mapping, NamedTuple
from urllib import error, parse, request
import xml.etree.ElementTree as ET

from . import emergency_signals
from .artifact_io import atomic_writer, copy_file_atomic, write_json_atomic
from .command_runner import run_command
from .sumolib_load_check import SumolibLoadCheck
from .xml_stream import DirectChildren, binary_blocks, element_bytes, read_blocks
from astra_sumo.core.digests import file_sha256 as _file_sha256
from astra_sumo.core.command_results import command_result_dict


DEFAULT_ALLOWED_HIGHWAYS = {
    "trunk",
    "trunk_link",
    "primary",
    "primary_link",
    "secondary",
    "secondary_link",
    "tertiary",
    "tertiary_link",
}


class Bbox(NamedTuple):
    west: float
    south: float
    east: float
    north: float


@dataclass(frozen=True)
class EdgeInfo:
    edge_id: str
    from_node: str
    to_node: str
    name_values: tuple[str, ...]
    allows_passenger: bool


def parse_bbox(value: str) -> Bbox:
    parts = [float(item.strip()) for item in value.split(",")]
    if len(parts) != 4:
        raise ValueError("bbox must be west,south,east,north")

    west, south, east, north = parts
    if west >= east:
        raise ValueError("bbox west must be smaller than east")
    if south >= north:
        raise ValueError("bbox south must be smaller than north")
    if not (-180 <= west <= 180 and -180 <= east <= 180):
        raise ValueError("bbox longitude outside valid range")
    if not (-90 <= south <= 90 and -90 <= north <= 90):
        raise ValueError("bbox latitude outside valid range")
    return Bbox(west=west, south=south, east=east, north=north)


def parse_geo_boundary(value: str | None) -> str | None:
    if value is None:
        return None
    boundary = value.strip()
    parts = [part.strip() for part in boundary.split(",")]
    if len(parts) < 6 or len(parts) % 2:
        raise ValueError("geo_boundary must contain at least three lon,lat pairs")
    coordinates = [float(part) for part in parts]
    if not all(math.isfinite(part) for part in coordinates):
        raise ValueError("geo_boundary coordinates must be finite")
    if any(not -180 <= coordinates[index] <= 180 for index in range(0, len(coordinates), 2)):
        raise ValueError("geo_boundary longitude outside valid range")
    if any(not -90 <= coordinates[index] <= 90 for index in range(1, len(coordinates), 2)):
        raise ValueError("geo_boundary latitude outside valid range")
    return boundary


# Six attempts with pauses of about five minutes in all, plus up to timeout_seconds for each answer. Three within ten seconds did not outlast one short outage of the public server.
OVERPASS_RETRIES = 5
OVERPASS_FIRST_PAUSE_S = 5.0
OVERPASS_LONGEST_PAUSE_S = 120.0
_OVERPASS_REFUSES = frozenset({400, 401, 403, 404, 405, 414})  # asking again cannot help


def build_overpass_query(
    bbox: Bbox,
    *,
    timeout: int,
    historical_date: str | None = None,
    include_railway: bool = False,
) -> str:
    from .osm_border import CONTINUING_ROADS

    overpass_bbox = f"{bbox.south:g},{bbox.west:g},{bbox.north:g},{bbox.east:g}"
    historical_clause = ""
    if historical_date is not None:
        historical_date = historical_date.strip()
        if not historical_date:
            raise ValueError("historical_date must not be blank")
        historical_clause = f'[date:"{historical_date}"]'
    selectors = [f'  way["highway"]({overpass_bbox});']
    if include_railway:
        selectors.append(f'  way["railway"]({overpass_bbox});')
    selectors.append(f'  relation["type"="restriction"]({overpass_bbox});')
    return "\n".join(
        [
            f"[out:xml][timeout:{timeout}]{historical_clause};",
            "(",
            *selectors,
            ")->.box;",
            # The car roads that meet a road of the box beyond the border: the filter keeps those that continue it.
            f"(node(w.box); - node(w.box)({overpass_bbox});)->.beyond;",
            f'way(bn.beyond)["highway"~"{CONTINUING_ROADS}"]->.next;',
            "(.box; .next;);",
            "(._;>;);",
            "out body;",
            "",
        ]
    )


def download_osm(
    query: str,
    *,
    url: str,
    user_agent: str,
    timeout_seconds: float,
) -> bytes:
    data = parse.urlencode({"data": query}).encode("utf-8")
    req = request.Request(url, data=data, headers={"User-Agent": user_agent})
    with request.urlopen(req, timeout=timeout_seconds) as response:
        return response.read()


def split_bbox(bbox: Bbox, *, max_tile_area_km2: float = 2500.0) -> list[Bbox]:
    if max_tile_area_km2 <= 0:
        raise ValueError("max_tile_area_km2 must be positive")
    mean_lat = (bbox.south + bbox.north) / 2.0
    km_per_degree_lat = 111.32
    km_per_degree_lon = max(1e-6, 111.32 * math.cos(math.radians(mean_lat)))
    width_km = (bbox.east - bbox.west) * km_per_degree_lon
    height_km = (bbox.north - bbox.south) * km_per_degree_lat
    area_km2 = width_km * height_km
    if area_km2 <= max_tile_area_km2:
        return [bbox]

    tile_side_km = math.sqrt(max_tile_area_km2)
    columns = max(1, math.ceil(width_km / tile_side_km))
    rows = max(1, math.ceil(height_km / tile_side_km))
    lon_step = (bbox.east - bbox.west) / columns
    lat_step = (bbox.north - bbox.south) / rows
    tiles = []
    for row in range(rows):
        south = bbox.south + row * lat_step
        north = bbox.north if row == rows - 1 else bbox.south + (row + 1) * lat_step
        for column in range(columns):
            west = bbox.west + column * lon_step
            east = bbox.east if column == columns - 1 else bbox.west + (column + 1) * lon_step
            tiles.append(Bbox(west=west, south=south, east=east, north=north))
    return tiles


def merge_osm_xml_payloads(payloads: list[bytes]) -> bytes:
    if not payloads:
        raise ValueError("at least one OSM XML payload is required")

    first_root = ET.fromstring(payloads[0])
    out_root = ET.Element("osm", first_root.attrib)
    seen: dict[str, set[str]] = {"node": set(), "way": set(), "relation": set()}

    for payload in payloads:
        root = ET.fromstring(payload)
        for child in root:
            if child.tag in {"bounds", "bound"}:
                continue
            if child.tag in seen:
                child_id = child.attrib.get("id")
                if child_id is not None:
                    if child_id in seen[child.tag]:
                        continue
                    seen[child.tag].add(child_id)
            out_root.append(child)
    return ET.tostring(out_root, encoding="utf-8", xml_declaration=True)


def robust_download_osm(
    bbox: Bbox,
    *,
    timeout_seconds: float,
    historical_date: str | None,
    overpass_url: str,
    user_agent: str,
    max_tile_area_km2: float = 2500.0,
    max_retries: int = OVERPASS_RETRIES,
    retry_pause_seconds: float = OVERPASS_FIRST_PAUSE_S,
    download_func: Callable[..., bytes] = download_osm,
    include_railway: bool = False,
) -> tuple[bytes, dict[str, Any]]:
    """Download in tiles. A server that is busy is asked again after pauses that grow threefold, up to two minutes; a
    request it calls wrong is not repeated."""
    if max_retries < 0:
        raise ValueError("max_retries must be non-negative")

    tiles = split_bbox(bbox, max_tile_area_km2=max_tile_area_km2)
    payloads = []
    retry_count = 0
    tile_records = []
    for index, tile in enumerate(tiles, start=1):
        query = build_overpass_query(
            tile,
            timeout=int(timeout_seconds),
            historical_date=historical_date,
            include_railway=include_railway,
        )
        last_error = ""
        for attempt in range(max_retries + 1):
            try:
                payload = download_func(
                    query,
                    url=overpass_url,
                    user_agent=user_agent,
                    timeout_seconds=timeout_seconds + 30,
                )
                payloads.append(payload)
                tile_records.append(
                    {
                        "tile_index": index,
                        "bbox": f"{tile.west:g},{tile.south:g},{tile.east:g},{tile.north:g}",
                        "attempts": attempt + 1,
                        "bytes": len(payload),
                    }
                )
                break
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                refused = isinstance(exc, error.HTTPError) and exc.code in _OVERPASS_REFUSES
                if refused or attempt >= max_retries:
                    raise RuntimeError(
                        f"Overpass tile {index}/{len(tiles)} failed after {attempt + 1} attempts: {last_error}. "
                        + ("The server refuses this request: check the box, and timeout_seconds." if refused else
                           "The public map server is busy or down, not your request: run the same build again in some minutes, "
                           "with a new output_dir, or save an extract of the box as .osm.xml(.gz) and pass it as source_osm_path.")
                    ) from exc
                retry_count += 1
                pause = min(retry_pause_seconds * 3 ** attempt, OVERPASS_LONGEST_PAUSE_S)
                if pause > 0:
                    print(f"astra build: the map server did not answer ({last_error}); asking again in {pause:.0f} s, "
                          f"attempt {attempt + 2} of {max_retries + 1}", file=sys.stderr, flush=True)
                    time.sleep(pause)
    merged = merge_osm_xml_payloads(payloads)
    return merged, {
        "strategy": "tiled-retry-merge",
        "tile_count": len(tiles),
        "retry_count": retry_count,
        "max_tile_area_km2": max_tile_area_km2,
        "max_retries": max_retries,
        "merged_bytes": len(merged),
        "tiles": tile_records,
    }


def _open_xml(path: Path, mode: str):
    if path.suffix == ".gz":
        return gzip.open(path, mode, encoding="utf-8")
    return path.open(mode, encoding="utf-8")


def _write_payload(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".gz":
        path.write_bytes(gzip.compress(payload))
    else:
        path.write_bytes(payload)


def _highway_value(element: ET.Element) -> str | None:
    for tag in element.findall("tag"):
        if tag.attrib.get("k") == "highway":
            return tag.attrib.get("v")
    return None


def _tag_value(element: ET.Element, key: str) -> str | None:
    for tag in element.findall("tag"):
        if tag.attrib.get("k") == key:
            return tag.attrib.get("v")
    return None


def _way_node_refs(way: ET.Element) -> list[str]:
    return [node.attrib["ref"] for node in way.findall("nd")]


def _node_in_bbox(node: ET.Element, bbox: Bbox) -> bool:
    try:
        lon = float(node.attrib.get("lon", ""))
        lat = float(node.attrib.get("lat", ""))
    except ValueError:
        return False
    return bbox.west <= lon <= bbox.east and bbox.south <= lat <= bbox.north


def _node_point(node: ET.Element) -> tuple[float, ...] | None:
    try:
        point = tuple(float(node.attrib[key]) for key in ("lon", "lat"))
    except (KeyError, ValueError):
        return None
    return point if all(map(math.isfinite, point)) else None


def _way_intersects_bbox(refs: list[str], points_by_id: Mapping[str, tuple[float, ...] | None], bbox: Bbox) -> bool:
    """Select by original segments, including crossings with both ends outside."""
    points = [points_by_id.get(ref) for ref in refs]
    for start, end in zip(points, points[1:]):
        if start is None or end is None:
            continue
        lower, upper = 0.0, 1.0
        for a, b, minimum, maximum in zip(start, end, (bbox.west, bbox.south), (bbox.east, bbox.north)):
            if a == b:
                if not minimum <= a <= maximum:
                    break
            else:
                first, last = sorted(((minimum-a)/(b-a), (maximum-a)/(b-a)))
                lower, upper = max(lower, first), min(upper, last)
                if lower > upper:
                    break
        else:
            return True
    return False


def _relation_way_refs(relation: ET.Element) -> set[str]:
    refs = set()
    for member in relation.findall("member"):
        if member.attrib.get("type") == "way" and "ref" in member.attrib:
            refs.add(member.attrib["ref"])
    return refs


def _write_kept_osm(source: Path, target: Path, kept: Mapping[str, set], *, namespaced: bool) -> int:
    """Write the kept source elements as ``ET.tostring`` writes a new <osm> root holding them; return the node count.

    The root takes the source root's attributes and holds the bounds, then the kept nodes, ways and relations, each
    group in source order. Nodes are kept by id, ways and relations by their position among their kind. The groups
    are spooled to temporary files because merged tiles interleave them. A source that declares namespaces is
    written as one tree, since ElementTree names the namespaces of the whole tree.
    """
    groups: dict[str, list[ET.Element]] = {name: [] for name in ("bounds", "node", "way", "relation")}
    positions = {"way": 0, "relation": 0}
    kept_node_count = 0
    with ExitStack() as stack:
        spools = {name: stack.enter_context(tempfile.TemporaryFile()) for name in groups}
        with _open_xml(source, "rt") as handle:
            stream = DirectChildren(read_blocks(handle))
            for element in stream:
                group = "bounds" if element.tag in {"bounds", "bound"} else element.tag
                if group == "node":
                    keep = element.attrib.get("id") in kept["node"]
                    kept_node_count += keep
                elif group in positions:
                    keep = positions[group] in kept[group]
                    positions[group] += 1
                else:
                    keep = group == "bounds"
                if keep and namespaced:
                    groups[group].append(element)
                elif keep:
                    spools[group].write(element_bytes(element))
        root = ET.Element("osm", stream.root.attrib)
        for elements in groups.values():
            root.extend(elements)
        payload = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        with atomic_writer(target) as raw:
            with (gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=raw, mtime=0)
                  if target.suffix == ".gz" else nullcontext(raw)) as handle:
                if not any(spool.tell() for spool in spools.values()):
                    handle.write(payload)
                    return kept_node_count
                # The root start tag, every kept element with its tail, then the end tag.
                handle.write(payload.removesuffix(b" />") + b">")
                for spool in spools.values():
                    spool.seek(0)
                    shutil.copyfileobj(spool, handle)
                handle.write(b"</osm>")
    return kept_node_count


# Whether a one-way main road without a lane count takes the count of the roads it continues (osm_lanes) instead of
# the default of its road class.
_INFER_MISSING_LANE_COUNTS = True
# Whether a main road without a speed tag gets the urban limit inside a built-up area (osm_speeds) instead of the
# default of its road class, 80 or 100 km/h.
_STATE_URBAN_SPEEDS = True
# Lanes that OSM closes to cars (bus lanes) are closed. Every conversion of an extract gets it, so that the builds the
# master is compared with see the same car lanes; the tags are fitted to the lane count first (osm_lanes).
_LANE_ACCESS_OPTION = "--osm.lane-access"


def _state_way_tags(osm_file: Path, left_hand: bool = False, bbox: Bbox | None = None, lane_evidence: Path | None = None) -> dict[str, Any]:
    """Write into the filtered extract (ASTRA's own copy, never the source file) what the map says and netconvert does not read: pieces of
    road closed by barriers and bans, roads that ``access=no`` shuts to all but cars, lane counts, lanes for buses, speed limits by word and the
    urban speed of main roads without one. ``bbox``: the area the extract was cut to. ``lane_evidence``: lanes that were seen on the road where the
    map has others (``osm_lane_evidence``); they come first, and every rule reads them as it reads the map."""
    from .osm_access import access_for_cars, lane_closures
    from .osm_dead_ends import dead_ends, write_dead_ends
    from .osm_lane_evidence import state_lane_evidence
    from .osm_lanes import fit_lane_access, idle_exceptions, infer_lane_counts, one_lane_each_way
    from .osm_speeds import URBAN_SPEED_KMH, speed_by_word, urban_speeds

    with _open_xml(osm_file, "rt") as handle:
        tree = ET.parse(handle)
    root = tree.getroot()
    evidence = {"lane_evidence": state_lane_evidence(root, lane_evidence)} if lane_evidence else {}
    positions = {node.get("id", ""): (float(node.get("lon", "0")), float(node.get("lat", "0")))
                 for node in root.findall("node")}
    barriers = {node.get("id", ""): tags for node in root.findall("node")
                if "barrier" in (tags := {tag.get("k", ""): tag.get("v", "") for tag in node.findall("tag")})}

    def read_ways() -> tuple[dict[str, ET.Element], dict[str, tuple[dict[str, str], list[str]]]]:
        elements = {way.get("id", ""): way for way in root.findall("way")}
        return elements, {way_id: ({tag.get("k", ""): tag.get("v", "") for tag in way.findall("tag")},
                                   [node.get("ref", "") for node in way.findall("nd")]) for way_id, way in elements.items()}

    ends = dead_ends(read_ways()[1], positions, barriers, bbox)
    write_dead_ends(root, ends, barriers)
    positions |= ends.nodes
    elements, ways = read_ways()
    edited: set[str] = set(ends.ways) | ({"lane_evidence"} if evidence else set())

    def state(way_id: str, changes: Mapping[str, str | None]) -> None:
        """Set the tags of a way, or take them out (None), in the extract and in ``ways``."""
        for tag in elements[way_id].findall("tag"):
            if tag.get("k") in changes:
                elements[way_id].remove(tag)
        for key, value in changes.items():
            ways[way_id][0].pop(key, None)
            if value is not None:
                ways[way_id][0][key] = value
                ET.SubElement(elements[way_id], "tag", k=key, v=value)
        if changes:
            edited.add(way_id)

    roads = [way_id for way_id, (tags, _nodes) in ways.items() if tags.get("highway")]
    let_in = {way_id: changes for way_id in roads if (changes := access_for_cars(ways[way_id][0]))}
    for way_id, changes in let_in.items():
        state(way_id, changes)
    # A street without marked lanes: netconvert would build none at all.
    unmarked = [way_id for way_id in roads if re.fullmatch(r"0+", ways[way_id][0].get("lanes", ""))]
    for way_id in unmarked:
        state(way_id, {"lanes": None})
    by_word = {way_id: limit for way_id in roads if (limit := speed_by_word(ways[way_id][0]))}
    for way_id, limit in by_word.items():
        state(way_id, {"maxspeed": str(limit), "astra:maxspeed": "by_word"})
    one_each_way = [way_id for way_id in roads if _INFER_MISSING_LANE_COUNTS and one_lane_each_way(ways[way_id][0])]
    for way_id in one_each_way:
        state(way_id, {"lanes": "2", "astra:lanes": "two_way_default"})
    inferred = infer_lane_counts(ways, positions) if _INFER_MISSING_LANE_COUNTS else {}
    urban, class_speed = urban_speeds(ways, positions) if _STATE_URBAN_SPEEDS else ({}, {})
    for way_id in urban:
        state(way_id, {"maxspeed": str(URBAN_SPEED_KMH), "astra:maxspeed": "urban_default"})
    for way_id, lanes in inferred.items():
        state(way_id, {"lanes": str(lanes), "astra:lanes": "inferred"})
    access = {way_id: fit_lane_access(ways[way_id][0], left_hand) for way_id in roads
              if any(":lanes" in key or key.startswith(("lanes:bus", "lanes:psv")) for key in ways[way_id][0])}
    fitted = {way_id: row["tags"] for way_id, row in access.items() if row["tags"]}
    for way_id, changes in fitted.items():
        state(way_id, changes)
    shut = {way_id: changes for way_id in roads if (changes := lane_closures(ways[way_id][0]))}
    for way_id, changes in shut.items():
        state(way_id, changes)
    two_way = {way_id: keys for way_id in roads if (keys := idle_exceptions(ways[way_id][0]))}
    for way_id, keys in two_way.items():
        state(way_id, dict.fromkeys(keys))
    if edited:
        # The writer stages under a name nothing else has: the source file may lie in the same folder.
        with atomic_writer(osm_file) as raw:
            with (gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) if osm_file.suffix == ".gz" else nullcontext(raw)) as handle:
                tree.write(handle, encoding="utf-8", xml_declaration=True)
    closed = {way_id: row["closed"] for way_id, row in access.items() if row["closed"]}
    no_car_lane = sorted(way_id for way_id, row in access.items() if row["no_car_lane"])
    left_out = {way_id: row["left_out"] for way_id, row in access.items() if row["left_out"]}
    return {
        **evidence,
        "dead_ends": {"status": "measured" if ends.ways or ends.left_open or ends.pockets_left_open else "no_effect",
                      "barriers_that_stop_cars": len(ends.barriers),
                      "barriers": ends.barriers[:_STOP_LINE_CENTRE_LIMIT], "metres_closed_at_barriers": round(ends.barrier_m),
                      "barriers_left_open": dict(sorted(ends.left_open.items())[:_STOP_LINE_CENTRE_LIMIT]),
                      "metres_cut_off_by_closed_roads": round(ends.cut_off_m), "pockets_left_open": ends.pockets_left_open[:_STOP_LINE_CENTRE_LIMIT],
                      "ways_closed_or_cut": len(ends.ways), "ways_closed_to_cars": len(shut),
                      "ways_opened_to_cars_against_access_no": sorted(let_in)[:_STOP_LINE_CENTRE_LIMIT]},
        "lane_inference": {"status": "measured" if inferred or one_each_way else "no_effect", "ways_given_a_lane_count": len(inferred),
                           "ways": dict(sorted(inferred.items())[:_STOP_LINE_CENTRE_LIMIT]),
                           "two_way_roads_given_one_lane_each_way": len(one_each_way),
                           "ways_without_marked_lanes": unmarked[:_STOP_LINE_CENTRE_LIMIT]}
        if _INFER_MISSING_LANE_COUNTS else {"status": "not_run"},
        "urban_speeds": {"status": "measured" if urban else "no_effect", "speed_kmh": URBAN_SPEED_KMH,
                         "ways_given_the_urban_speed": len(urban), "km_given_the_urban_speed": round(sum(urban.values()) / 1000, 2),
                         "ways": sorted(urban, key=lambda way_id: -urban[way_id])[:_STOP_LINE_CENTRE_LIMIT],
                         "ways_left_at_the_speed_of_their_class": len(class_speed)}
        if _STATE_URBAN_SPEEDS else {"status": "not_run"},
        "speeds_by_word": {"status": "measured" if by_word else "no_effect", "ways_given_a_number": len(by_word),
                           "ways": dict(sorted(by_word.items())[:_STOP_LINE_CENTRE_LIMIT])},
        "lane_access": {"status": "measured" if closed or left_out else "no_effect",
                        "ways_with_a_lane_closed_to_cars": len(closed), "lanes_closed_to_cars": sum(closed.values()),
                        "ways_without_a_car_lane": no_car_lane[:_STOP_LINE_CENTRE_LIMIT],
                        "two_way_roads_with_a_bus_exception": sorted(two_way)[:_STOP_LINE_CENTRE_LIMIT],
                        "ways_with_fitted_tags": len(fitted), "ways_with_tags_left_out": len(left_out),
                        "left_out": dict(sorted(left_out.items())[:_STOP_LINE_CENTRE_LIMIT])}}


def filter_osm_by_highways(
    source: Path,
    target: Path,
    allowed_highways: set[str],
    *,
    bbox: Bbox | None = None,
    allowed_way_ids: set[str] | None = None,
    forced_way_ids: set[str] | None = None,
    include_railway: bool = False,
    allowed_railways: set[str] | None = None,
) -> dict[str, Any]:
    """Select complete source ways; bbox selection never cuts their geometry.

    The source is read one top-level element at a time, so a city extract stays small in memory: a first pass
    takes node coordinates and forced construction ways, a second decides ways and relations, a third writes the
    kept elements grouped as bounds, nodes, ways and relations.

    With a bbox, a road that goes straight on from the end of a selected road outside the box is kept as well, one way
    long: the road then leaves the network there instead of turning into a side street (osm_border). A selected road
    whose continuation the source does not hold is named in ``roads_cut_at_the_box``.
    """
    from .osm_border import CONTINUING_ROADS, WayEnds, continuing_ways, road_ends_outside, way_ends
    from .road.road_scope import HIGHWAY_CLASS_PRESETS

    requested_forced_way_ids = set(forced_way_ids or ())
    points_by_id: dict[str, tuple[float, ...] | None] = {}
    bbox_node_refs = None if bbox is None else set()
    forced_construction_way_ids = set()
    if bbox is not None or requested_forced_way_ids:
        with _open_xml(source, "rt") as handle:
            for element in DirectChildren(read_blocks(handle)):
                if element.tag == "node" and bbox is not None:
                    node_id = element.attrib["id"]
                    points_by_id[node_id] = _node_point(element)
                    if _node_in_bbox(element, bbox):
                        bbox_node_refs.add(node_id)
                elif (element.tag == "way" and element.attrib.get("id", "") in requested_forced_way_ids
                        and _highway_value(element) == "construction"):
                    forced_construction_way_ids.add(element.attrib.get("id", ""))

    kept_way_positions = set()
    kept_way_ids = set()
    kept_node_refs = set()
    dropped_ways = 0
    dropped_ways_outside_bbox = 0
    dropped_ways_outside_reference_scope = 0
    kept_railway_ways = 0
    dropped_vehicle_area_way_ids = []
    restriction_refs: list[tuple[int, set[str]]] = []
    # The roads of the box and those beyond it, for the roads that leave the box (osm_border).
    kept_roads: list[WayEnds] = []
    other_roads: dict[str, tuple[int, WayEnds]] = {}
    namespaces: list[tuple[str, str]] = []

    def source_ways() -> Iterator[tuple[int, ET.Element]]:
        """Each way with its position among the ways; restriction relations and namespaces are noted on the way."""
        way_position = relation_position = 0
        with _open_xml(source, "rt") as handle:
            stream = DirectChildren(read_blocks(handle), record_namespaces=True)
            for element in stream:
                if element.tag == "way":
                    yield way_position, element
                    way_position += 1
                elif element.tag == "relation":
                    tags = {tag.attrib.get("k"): tag.attrib.get("v") for tag in element.findall("tag")}
                    if tags.get("type") == "restriction":
                        restriction_refs.append((relation_position, _relation_way_refs(element)))
                    relation_position += 1
                elif element.tag == "node" and "id" not in element.attrib:
                    raise KeyError("id")  # Every node needs an id, as in a full node index.
            namespaces.extend(stream.namespaces)

    for position, way in source_ways():
        way_id = way.attrib.get("id", "")
        highway = _highway_value(way)
        railway = _tag_value(way, "railway")
        force_way = way_id in requested_forced_way_ids
        keep_railway = include_railway and (
            allowed_railways is None or railway in allowed_railways
        )
        keep_by_category = highway in allowed_highways or keep_railway
        if (
            forced_construction_way_ids
            and highway == "construction"
            and not force_way
        ):
            # A discard=false overlay applies to every construction way in the
            # filtered OSM.  Keep that scope evidence-exact even when a caller
            # also supplied construction in allowed_highways.
            keep_by_category = False
        if force_way or keep_by_category:
            # A drivable surface is not a road along its perimeter. Keep
            # pedestrian areas and independent railway geometry unchanged.
            if (highway in HIGHWAY_CLASS_PRESETS["full_vehicle"]
                    and _tag_value(way, "area") == "yes" and not railway):
                dropped_vehicle_area_way_ids.append(way_id)
                dropped_ways += 1
                continue
            if (
                not force_way
                and allowed_way_ids is not None
                and way_id not in allowed_way_ids
            ):
                dropped_ways_outside_reference_scope += 1
                continue
            refs = _way_node_refs(way)
            road = (bbox is not None and len(refs) >= 2 and re.match(CONTINUING_ROADS, highway or "")
                    and way_ends(way_id, {tag.get("k", ""): tag.get("v", "") for tag in way.findall("tag")}, refs))
            if len(refs) < 2 or (bbox is not None and not _way_intersects_bbox(refs, points_by_id, bbox)):
                dropped_ways_outside_bbox += 1
                if road and allowed_way_ids is None and not {refs[0], refs[-1]} <= bbox_node_refs:
                    other_roads[way_id] = (position, road)
                continue
            if road:
                kept_roads.append(road)
            kept_way_positions.add(position)
            kept_way_ids.add(way.attrib["id"])
            kept_node_refs.update(refs)
            kept_railway_ways += int(keep_railway and highway is None)
        elif highway is not None:
            dropped_ways += 1
    continued, cut = continuing_ways(kept_roads, [road for _, road in other_roads.values()], points_by_id,
                                     bbox_node_refs or set())
    for way_id in continued:
        position, road = other_roads[way_id]
        kept_way_positions.add(position)
        kept_way_ids.add(way_id)
        kept_node_refs.update(road.refs)
    dropped_ways_outside_bbox -= len(continued)
    exits = road_ends_outside([*kept_roads, *(other_roads[way_id][1] for way_id in continued)], bbox_node_refs or set())
    del points_by_id
    kept_relation_positions = {position for position, refs in restriction_refs if refs & kept_way_ids}
    kept_node_count = _write_kept_osm(source, target, {"node": kept_node_refs, "way": kept_way_positions,
                                                       "relation": kept_relation_positions}, namespaced=bool(namespaces))

    stats = {
        "kept_nodes": kept_node_count,
        "kept_ways": len(kept_way_positions),
        "dropped_ways": dropped_ways,
        "kept_relations": len(kept_relation_positions),
    }
    if dropped_vehicle_area_way_ids:
        stats["dropped_vehicle_area_way_ids"] = sorted(dropped_vehicle_area_way_ids)
    if bbox is not None:
        stats.update(
            {
                "bbox_selection_mode": "whole_ways_intersecting_bbox",
                "ways_continued_beyond_the_box": continued,
                "roads_cut_at_the_box": cut,
                "exit_nodes_outside_the_box": exits,
                "geometry_clipped": False,
                "trimmed_ways": 0,
                "dropped_ways_outside_bbox": dropped_ways_outside_bbox,
                "dropped_nodes_outside_bbox": 0,
                "retained_nodes_outside_bbox": len(kept_node_refs - bbox_node_refs),
            }
        )
    if allowed_way_ids is not None:
        stats["dropped_ways_outside_reference_scope"] = dropped_ways_outside_reference_scope
    if forced_way_ids is not None:
        kept_forced_way_ids = requested_forced_way_ids & kept_way_ids
        stats.update(
            {
                "forced_way_ids_requested": sorted(requested_forced_way_ids),
                "forced_way_ids_kept": sorted(kept_forced_way_ids),
                "forced_way_ids_missing": sorted(
                    requested_forced_way_ids - kept_forced_way_ids
                ),
                "forced_construction_way_ids_kept": sorted(
                    forced_construction_way_ids & kept_way_ids
                ),
            }
        )
    if include_railway:
        stats["kept_railway_ways"] = kept_railway_ways
    return stats


# Exit codes of a crashed process. Windows: access violation, stack buffer overrun, heap corruption. Elsewhere the
# negative number of the signal that ended it: SIGILL, SIGABRT, SIGBUS, SIGFPE, SIGSEGV.
_CRASH_RETURN_CODES = frozenset({3221225477, -1073741819, 3221226505, -1073740791, 3221225844, -1073741452,
                                 -4, -6, -7, -8, -11})
# How often a crashed netconvert run is repeated with the same inputs. netconvert 1.27.1 crashes now and then on
# inputs that build at other times: the Dublin M50 master crashed once and then built in each of its replays, and
# the Monaco master crashed in 5-15 % of runs (human-reference exam). The output is checked as any other.
_CRASH_RETRIES = 2


def _retrying_crashed_commands(
    command_runner: Callable[..., Any], record: list[dict[str, Any]],
) -> Callable[..., Any]:
    """``command_runner`` that repeats a command which crashed, up to _CRASH_RETRIES times, and records each repeat."""
    def run(command, *args, **kwargs):
        result = command_runner(command, *args, **kwargs)
        for attempt in range(1, _CRASH_RETRIES + 1):
            returncode = _result_to_dict(result).get("returncode")
            if returncode not in _CRASH_RETURN_CODES:
                break
            record.append({"command": [str(part) for part in command[:3]], "returncode": returncode, "retry": attempt})
            result = command_runner(command, *args, **kwargs)
        return result

    return run


def _result_to_dict(result: Any) -> dict[str, Any]:
    return command_result_dict(result)


def _relative_to_root(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _command_path(path: Path, root: Path) -> str:
    try:
        return _relative_to_root(path, root)
    except ValueError:
        return str(path)


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _origin_name_output_summary(net_file: Path) -> dict[str, Any]:
    """Inspect only explicit output metadata; never infer an OSM edge lineage."""

    summary: dict[str, Any] = {
        "requested": True,
        "netconvert_option": OSM_ORIGINAL_NAME_OUTPUT_OPTION,
        "expected_parameter_keys": list(OSM_ORIGINAL_NAME_OUTPUT_PARAMETER_KEYS),
        "status": "blocked",
        "road_edge_count": 0,
        "road_edge_with_observed_orig_id_count": 0,
        "observed_orig_id_parameter_count": 0,
        "observed_orig_id_token_count": 0,
        "claim_boundary": (
            "An origId/origID parameter is observed output metadata only. It does not prove "
            "direction, lane, legal-turn, or traffic-light correspondence."
        ),
    }
    if not net_file.is_file():
        summary["reason"] = "sumo_net_not_created"
        return summary

    # The network is read one top-level element at a time; counts are kept only when the whole file parses.
    road_edge_count = parameter_count = observed_edge_count = 0
    observed_tokens: set[str] = set()
    try:
        for edge in DirectChildren(binary_blocks(net_file)):
            if edge.tag != "edge":
                continue
            edge_id = edge.attrib.get("id", "")
            function = edge.attrib.get("function", "").strip().casefold()
            if edge_id.startswith(":") or function not in {"", "normal"}:
                continue
            road_edge_count += 1
            edge_has_observed_origin = False
            for container in (edge, *edge.findall("lane")):
                for parameter in container.findall("param"):
                    if parameter.attrib.get("key", "").casefold() != "origid":
                        continue
                    raw_value = parameter.attrib.get("value", "").strip()
                    if not raw_value:
                        continue
                    edge_has_observed_origin = True
                    parameter_count += 1
                    observed_tokens.update(
                        token
                        for token in raw_value.replace(",", " ").replace(";", " ").split()
                        if token
                    )
            if edge_has_observed_origin:
                observed_edge_count += 1
    except (OSError, ET.ParseError) as exc:
        summary["reason"] = f"sumo_net_not_parseable:{type(exc).__name__}"
        return summary
    summary["road_edge_count"] = road_edge_count
    summary["road_edge_with_observed_orig_id_count"] = observed_edge_count
    summary["observed_orig_id_parameter_count"] = parameter_count
    summary["observed_orig_id_token_count"] = len(observed_tokens)
    if road_edge_count == 0:
        summary["status"] = "not_applicable"
        summary["reason"] = "no_external_road_edges"
    elif observed_edge_count == 0:
        summary["status"] = "review_required"
        summary["reason"] = "no_observed_orig_id_parameters"
    elif observed_edge_count < road_edge_count:
        summary["status"] = "review_required"
        summary["reason"] = "partial_observed_orig_id_coverage"
    else:
        summary["status"] = "pass"
        summary["reason"] = "all_external_road_edges_have_observed_orig_id"
    return summary


def _failure(error_message: str, *, artifacts: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "fail",
        "claim_status": "construction-invalid",
        "error": error_message,
    }
    if artifacts:
        payload.update(artifacts)
    return payload


REFERENCE_VISUAL_PROFILES = {"reference_visual_detail", "reference_matched_visual_detail"}
REFERENCE_VISUAL_SUMO_TYPEMAPS = (
    "osmNetconvert.typ.xml",
    "osmNetconvertBicycle.typ.xml",
    "osmNetconvertPedestrians.typ.xml",
)
OSM_BASE_SUMO_TYPEMAP = "osmNetconvert.typ.xml"
OSM_CONSTRUCTION_TYPE_ID = "highway.construction"
OSM_ORIGINAL_NAME_OUTPUT_OPTION = "--output.original-names"
OSM_ORIGINAL_NAME_OUTPUT_PARAMETER_KEYS = ("origId", "origID")
OSM_BUILD_PROVENANCE_SCHEMA = "torii.osm-sumo-build-provenance/v1"
REFERENCE_VISUAL_SERVICE_TYPE_XML = """<types xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:noNamespaceSchemaLocation="http://sumo.dlr.de/xsd/types_file.xsd">
    <type id="highway.service" numLanes="1" speed="5.56" priority="1" oneway="false" disallow="pedestrian tram rail_urban rail rail_electric rail_fast ship cable_car subway"/>
    <type id="highway.service|psv" numLanes="1" speed="13.89" priority="1" oneway="false" allow="bus coach"/>
    <type id="highway.service|bus" numLanes="1" speed="13.89" priority="1" oneway="false" allow="bus coach"/>
</types>
"""


def _sumo_typemap_directory(netconvert_binary, explicit_sumo_home=None):
    configured = explicit_sumo_home or os.environ.get("SUMO_HOME", "").strip()
    if configured:
        return Path(configured).resolve() / "data" / "typemap"
    executable = Path(shutil.which(str(netconvert_binary)) or netconvert_binary).resolve()
    candidates = [executable.parent.parent / "data" / "typemap",
                  executable.parent.parent / "share" / "sumo" / "data" / "typemap"]
    package = find_spec("sumo")
    if package is not None and package.origin:
        candidates.append(Path(package.origin).parent / "data" / "typemap")
    for directory in candidates:
        if directory.is_dir():
            return directory
    raise ValueError("Cannot find the SUMO OSM type maps. Set sumo_home to the SUMO installation directory.")


def _reference_visual_type_options(
    root: Path,
    logs_dir: Path,
    prefix: str,
    *,
    explicit_sumo_home: Path | None = None,
    netconvert_binary: str = "netconvert",
) -> tuple[list[str], list[str]]:
    typemap_dir = _sumo_typemap_directory(netconvert_binary, explicit_sumo_home)
    base_type_files = [typemap_dir / name for name in REFERENCE_VISUAL_SUMO_TYPEMAPS]
    missing = [str(path) for path in base_type_files if not path.exists()]
    if missing:
        raise ValueError("The selected visual profile requires SUMO type maps. Missing files: " + ", ".join(missing))
    service_type_file = logs_dir / f"{prefix}_service_no_pedestrian.typ.xml"
    _write_text(service_type_file, REFERENCE_VISUAL_SERVICE_TYPE_XML)
    type_files = [*base_type_files, service_type_file]
    executable = Path(shutil.which(str(netconvert_binary)) or netconvert_binary).resolve()
    adjacent = next((path for path in (executable.parent.parent / "data" / "typemap",
        executable.parent.parent / "share" / "sumo" / "data" / "typemap") if path.is_dir()), None)
    warnings = ([f"Configured SUMO type maps differ from the selected binary installation: {typemap_dir}; binary type maps: {adjacent}. Check their versions."]
                if adjacent is not None and adjacent.resolve() != typemap_dir.resolve() else [])
    return ["--type-files", ",".join(_command_path(path, root) for path in type_files)], warnings


def _forced_construction_type_options(
    root: Path,
    logs_dir: Path,
    prefix: str,
    *,
    explicit_sumo_home: Path | None = None,
    netconvert_binary: str = "netconvert",
) -> tuple[list[str], Path]:
    base_type_file = _sumo_typemap_directory(netconvert_binary, explicit_sumo_home) / OSM_BASE_SUMO_TYPEMAP
    if not base_type_file.is_file():
        raise ValueError(
            "SUMO official OSM typemap is missing for forced "
            f"highway=construction import: {base_type_file}"
        )
    try:
        base_root = ET.parse(base_type_file).getroot()
    except (OSError, ET.ParseError) as exc:
        raise ValueError(
            "SUMO official OSM typemap is not parseable for forced "
            f"highway=construction import: {base_type_file}: {exc}"
        ) from exc

    construction_types = [
        element
        for element in base_root.findall(".//type")
        if element.attrib.get("id") == OSM_CONSTRUCTION_TYPE_ID
    ]
    if len(construction_types) != 1:
        raise ValueError(
            "SUMO official OSM typemap must define exactly one "
            f"{OSM_CONSTRUCTION_TYPE_ID!r} type: {base_type_file}"
        )

    construction_attributes = dict(construction_types[0].attrib)
    construction_attributes["discard"] = "false"
    overlay_root = ET.Element("types")
    ET.SubElement(overlay_root, "type", construction_attributes)
    overlay_file = logs_dir / f"{prefix}_forced_construction.typ.xml"
    overlay_payload = ET.tostring(
        overlay_root,
        encoding="unicode",
        xml_declaration=True,
    )
    _write_text(overlay_file, overlay_payload)
    type_files = [base_type_file, overlay_file]
    return [
        "--type-files",
        ",".join(_command_path(path, root) for path in type_files),
    ], overlay_file


def _merge_type_file_options(*options: list[str]) -> list[str]:
    type_files: list[str] = []
    for option in options:
        if not option:
            continue
        if len(option) != 2 or option[0] != "--type-files":
            raise ValueError(f"unexpected netconvert type options: {option}")
        for type_file in option[1].split(","):
            if type_file not in type_files:
                type_files.append(type_file)
    if not type_files:
        return []
    return ["--type-files", ",".join(type_files)]


MULTIMODAL_NETCONVERT_PROFILE = "multimodal"
# The kind of program netconvert writes for every signal: "static" (fixed times) or "actuated" (a green ends
# early when no car comes and lasts longer while cars come, between minDur and maxDur). Ten of the fifteen
# signalised human references of the exam are actuated. With the reference's own trips on the 16 cases, actuated
# programs brought the mean time loss of arrived trips from 492 s to 414 s (412 s on the human networks) and
# raised arrivals on Brunswick (94.8 to 97.3 %) and Dublin (87.5 to 94.8 %) and lowered them on InTAS (80.3 to
# 76.5 %), over three seeds. Three seeds do not resolve a few points on the congested cases: Bad Hersfeld fell from
# 98.9 to 83.7 % by one gridlocked seed and arrives at 97.0 % over ten.
_SIGNAL_PROGRAM_TYPE = "actuated"
# Lanes only: no signal guessing or rebuild, although crossings and bike links still change the programs netconvert
# generates. The signal groups come from a vehicle-road build (_vehicle_signal_groups), not from --tls.join on the
# master. No --sidewalks.guess* (they duplicate separately mapped sidewalks) and no type maps (the Pedestrians map
# removes pedestrian access from untagged roads, the Bicycle map creates compound "cycleway.lane|highway.x" types).
MULTIMODAL_MODE_OPTIONS = {
    "bicycle": ("--osm.bike-access",),
    "pedestrian": ("--osm.sidewalks", "--osm.crossings", "--crossings.guess", "--walkingareas"),
}


def _multimodal_modes(normalized_profile: str, modes: str | Iterable[str] | None) -> list[str]:
    pieces = modes.split(",") if isinstance(modes, str) else list(modes or [])
    requested = {str(item).strip().lower() for item in pieces if str(item).strip()}
    if normalized_profile != MULTIMODAL_NETCONVERT_PROFILE:
        if requested:
            raise ValueError("multimodal_modes is only used by netconvert_profile='multimodal'")
        return []
    if modes is None:
        requested = set(MULTIMODAL_MODE_OPTIONS)
    unknown = sorted(requested - set(MULTIMODAL_MODE_OPTIONS))
    if unknown:
        raise ValueError("unsupported multimodal_modes: " + ", ".join(unknown))
    if not requested:
        raise ValueError("netconvert_profile='multimodal' needs bicycle, pedestrian or both in multimodal_modes")
    return sorted(requested)


def _signal_program_options(profile_options: Iterable[str]) -> list[str]:
    """The netconvert option for the kind of signal program, unless the profile already names one."""
    if _SIGNAL_PROGRAM_TYPE == "static" or "--tls.default-type" in profile_options:
        return []
    return ["--tls.default-type", _SIGNAL_PROGRAM_TYPE]


def _netconvert_profile_options(profile: str | None, multimodal_modes: str | Iterable[str] | None = None) -> list[str]:
    normalized = (profile or "vehicle_core").strip().lower().replace("-", "_")
    if normalized in {"", "default", "vehicle", "vehicle_core"}:
        return []
    if normalized == MULTIMODAL_NETCONVERT_PROFILE:
        return [option for mode in _multimodal_modes(normalized, multimodal_modes)
                for option in MULTIMODAL_MODE_OPTIONS[mode]]
    if normalized in REFERENCE_VISUAL_PROFILES:
        return [
            "--osm.bike-access",
            "--osm.sidewalks",
            "--osm.crossings",
            "--osm.turn-lanes",
            "--sidewalks.guess.from-permissions",
            "--crossings.guess",
            "--walkingareas",
            "--tls.guess",
            "--tls.guess-signals",
            "--tls.rebuild",
            "--tls.default-type",
            "actuated",
        ]
    raise ValueError(f"unsupported netconvert_profile: {profile}")


def _completed_elements(handle: Any) -> Iterator[ET.Element]:
    """Each element at its end, in the order of ET.iterparse, dropping every finished top-level element."""
    with handle:
        context = ET.iterparse(handle, events=("start", "end"))
        _, root = next(context)
        depth = 0
        for event, element in context:
            if event == "start":
                depth += 1
                continue
            yield element
            depth -= 1
            if depth == 0:
                root.remove(element)


_SPLIT_CONTROLLER_LIMIT = 20
# traffic_signals values for a light that turns red only to let pedestrians or cyclists cross.
_CROSSING_ONLY_SIGNAL_VALUES = frozenset({"crossing", "pedestrian_crossing", "cyclist_crossing", "hawk"})


def _tag_values(tags: Mapping[str, str], key: str) -> set[str]:
    return {value.strip() for value in (tags.get(key) or "").split(";") if value.strip()}


# Whether crossing signals stay in their tls-join group. They were kept out because on central Dresden extracts
# such groups gave 222-612 s programs (Georgplatz: 9 junction and 8 crossing signals, 54 phases). With the master
# check now holding every group to _STOP_LINE_CYCLE_LIMIT_S (a long group first loses its crossings, then is
# dissolved), the crossings can stay where the program fits: the human references (HaTS, InTAS, Bad Hersfeld)
# have one controller per intersection with its crossings, where ASTRA had 2-3 times as many programs.
_GROUP_CROSSING_SIGNALS = True


def _is_crossing_signal(tags: Mapping[str, str], road_neighbours: int) -> bool:
    """Whether a signal node serves a crossing, from its OSM tags and its neighbour count on the vehicle roads.

    ``highway=crossing`` is a crossing signal wherever it sits; such nodes on a junction, kept in their group, still
    gave 222-306 s programs on central Dresden extracts. The other crossing tags count only off a junction (at most two
    neighbours): a crossing-only ``traffic_signals`` value, ``crossing=traffic_signals`` or ``crossing:signals=yes``.
    On a junction they mark the junction's own signal, and so does ``crossing=traffic_signals`` on a
    ``highway=traffic_signals`` stop line with ``traffic_signals:direction``.
    """
    if tags.get("highway") == "crossing":
        return True
    if road_neighbours > 2:
        return False
    if _tag_values(tags, "traffic_signals") & _CROSSING_ONLY_SIGNAL_VALUES:
        return True
    marked = "traffic_signals" in _tag_values(tags, "crossing") or tags.get("crossing:signals") == "yes"
    return marked and not (tags.get("highway") == "traffic_signals" and "traffic_signals:direction" in tags)


def _carries_crossing(tags: Mapping[str, str]) -> bool:
    """Whether OSM puts a crossing on a signal node, wherever it sits (see _STOP_LINE_CROSSING_SIGNALS)."""
    return (tags.get("highway") == "crossing" or bool(_tag_values(tags, "crossing") - {"no"})
            or tags.get("crossing:signals") == "yes"
            or bool(_tag_values(tags, "traffic_signals") & _CROSSING_ONLY_SIGNAL_VALUES))


# Stop-line signal centres. OSM maps a signal at the stop line of each approach, so netconvert gives every approach
# its own controller and the junction itself stays a priority node. A junction (a node with 3+ road neighbours, or
# nodes of that kind linked by road chains of at most _STOP_LINE_CLUSTER_DISTANCE_M) whose external passenger
# approaches all, up to _STOP_LINE_SIGNAL_SLACK of them, carry a signal within _STOP_LINE_SIGNAL_DISTANCE_M upstream
# gets one controller "SL_<smallest node id>". Every signal within that distance on an approach and the signals on
# the chains inside the junction serve it and become priority nodes; a joined group gives up the members that serve
# a centre. Signals that carry a crossing (_is_crossing_signal, _carries_crossing, or a footway, cycleway or path
# through the node) follow _STOP_LINE_CROSSING_SIGNALS. An approach that ends at a dead end within _STOP_LINE_STUB_M
# (a road the extract cuts) does not count. When a cluster does not qualify, each of its nodes without a controller
# is tried alone. The distances run node to node, which at a wide junction is about 10 m more than along the lanes.
# The values are module constants: a request cannot set them.
_STOP_LINE_SIGNAL_DISTANCE_M = 36.0
_STOP_LINE_CLUSTER_DISTANCE_M = 25.0
_STOP_LINE_SUB_CLUSTER_DISTANCE_M = 20.0
# Whether a cluster that does not qualify as a whole is tried in parts (sub-clusters at the distance above, then
# without its members whose approaches all lack a signal) before its single nodes. Off, like the other parts of
# the v10 trial: see split_junctions.SPLIT_ATTACH_TWO_NEIGHBOUR_NODES for the measurement.
_STOP_LINE_SUB_CLUSTERS = False
_STOP_LINE_STUB_M = 30.0
_STOP_LINE_SIGNAL_SLACK = 0
# What happens to the crossing signals that served a centre: "keep" their own controller, "join" the centre's
# controller, or "demote" them to priority nodes like the stop lines. A kept crossing signal that blocks the centre
# is demoted by the series check below once the master shows it.
_STOP_LINE_CROSSING_SIGNALS = "keep"
_STOP_LINE_CENTRE_PREFIX = "SL_"
_STOP_LINE_CENTRE_LIMIT = 20
_RAIL_NODE_TYPES = frozenset({"rail_crossing", "rail_signal"})
# netconvert fits a program into its 90 s cycle only up to 7 sequential green groups; a multi-node centre gets one
# group per incoming edge, so 8 or more keep 31 s green and 3 s yellow each (272 s, 408 s on central Dresden). A centre
# above _STOP_LINE_CYCLE_LIMIT_S is replaced by its members that qualify alone, and a single-node centre above it is
# dropped. The vehicle-road check build catches most of them; the master catches the ones that its paths add.
_STOP_LINE_CYCLE_LIMIT_S = 90.0
_STOP_LINE_GUARD_ROUNDS = 3
# Two controllers in series on a vehicle lane with less than two cars of storage between them (a car takes 7.5 m
# with its gap) pass, per cycle, the cars their common green lets through and the one car the block holds; with no
# common green and no storage the lane is blocked for good. When the common green is under
# _SERIES_MIN_COMMON_GREEN_SHARE of the shorter green, the signal node of the pair is demoted (_series_demotions) and
# the master rebuilt, at most _SIGNAL_REBUILD_ROUNDS times. On central Dresden, 0.5 left as many signalised crossings
# in the core as no centres at all (436 against 420) and cleared the 0.5x boundary load as well as 1.0 did (2-15 of
# 1224 vehicles unfinished against 4-12, 17-33 when only pairs without common green go). With one car (7.5 m) as the
# limit, a cycle crossing signal 11 m behind a centre, in antiphase, passed one car per lane and cycle at 1x load.
_SERIES_STORAGE_M = 15.0
_SERIES_WALK_LANES = 4
_SERIES_HORIZON_CAP_S = 3600
_SERIES_MIN_COMMON_GREEN_SHARE = 0.5
_SIGNAL_REBUILD_ROUNDS = 10
_JOIN_ROUNDS = 1
# Whether a group of a later join round that contains junctions joined earlier becomes one join with them. Off, such
# a group waited for good: on the Hamburg twin network the two halves of one intersection (junction 266197514, a
# signalised join of 17 nodes and an unsignalised join of 4) stayed two junctions with nine edges of 0.2-6 m between
# them, and the calibrators of a whole day could insert 38-71 % of the counted vehicles on the approaches around it.
_MERGE_LATER_JOINS = True
# Whether a join stays when its controller is in a series trap that no demotion frees. Dropping it took a whole
# intersection apart again: on the Hamburg twin network a join of 17 nodes 75 m across (Dammtor, junction
# 266197514) was dropped, its centre stayed five unsignalised junctions with 0.2 m edges between them, and 250
# junction collisions happened there in one morning-peak run. A trap costs green; a junction taken apart collides.
_KEEP_SERIES_TRAPPED_JOINS = True
# Whether a join stays when it makes a turn restriction through its nodes impossible to state. Without the join
# the nodes of the junction stay apart and unsignalised between the stop-line signals of their approaches. In the
# human-reference exam (Bad Hersfeld, the junction of nodes 1719477035, 1719477040, 286944637, 286944638) dropping
# the join left 67 % of the reference's trips arriving against 99 % with it (93 % on the human network); over the
# 16 cases the mean went from 94.1 % to 96.4 % and no case lost more than half a point. The restrictions a kept
# join loses stay listed in restriction_changes.
_JOIN_OVER_LOST_RESTRICTIONS = True


class _PlainRoadGraph(NamedTuple):
    nodes: dict[str, tuple[float, float, str, str | None]]  # id: x, y, type, tl
    edges: dict[str, tuple[str, str, float, bool]]  # road edges only, id: from, to, length, allows passenger
    incoming: dict[str, list[str]]
    neighbours: dict[str, set[str]]
    pair_length: dict[tuple[str, str], float]
    controlled_into: dict[str, set[str]]  # edge id: controllers of the signalised connections into it


def _polyline_length(points: list[tuple[float, float]]) -> float:
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def _plain_road_graph(plain_prefix: Path) -> _PlainRoadGraph | None:
    """The vehicle roads of a plain netconvert output: edges whose lanes allow a vehicle-layer class."""
    from .network.network_layers import VEHICLE_LAYER_CLASSES
    from .osm_access import _permission_set

    node_path, edge_path, tll_path = (Path(f"{plain_prefix}.{suffix}.xml") for suffix in ("nod", "edg", "tll"))
    if not (node_path.is_file() and edge_path.is_file()):
        return None
    nodes: dict[str, tuple[float, float, str, str | None]] = {}
    for element in _completed_elements(node_path.open("rb")):
        if element.tag == "node":
            nodes[element.get("id")] = (float(element.get("x", 0)), float(element.get("y", 0)),
                                        element.get("type") or "", element.get("tl"))
    road_classes = frozenset(VEHICLE_LAYER_CLASSES)
    permissions: dict[tuple[str | None, str | None], frozenset[str]] = {}

    def allowed(attributes: Mapping[str, str]) -> frozenset[str]:
        key = (attributes.get("allow"), attributes.get("disallow"))
        if key not in permissions:
            permissions[key] = frozenset(_permission_set(attributes))
        return permissions[key]

    edges: dict[str, tuple[str, str, float, bool]] = {}
    for element in _completed_elements(edge_path.open("rb")):
        if element.tag != "edge" or element.get("from") not in nodes or element.get("to") not in nodes:
            continue
        lanes = [lane.attrib for lane in element.findall("lane")]
        classes = frozenset().union(*(allowed(lane if "allow" in lane or "disallow" in lane else element.attrib)
                                      for lane in lanes or [element.attrib]))
        if not classes & road_classes:
            continue
        start, end = (nodes[element.get(key)][:2] for key in ("from", "to"))
        if element.get("length"):
            length = float(element.get("length"))
        else:
            shape = [tuple(map(float, point.split(",")[:2])) for point in (element.get("shape") or "").split()]
            length = _polyline_length([start, *shape, end])
        edges[element.get("id")] = (element.get("from"), element.get("to"), length, "passenger" in classes)
    incoming: dict[str, list[str]] = {}
    neighbours: dict[str, set[str]] = {}
    pair_length: dict[tuple[str, str], float] = {}
    for edge_id, (start, end, length, _) in sorted(edges.items()):
        if start == end:
            continue
        incoming.setdefault(end, []).append(edge_id)
        neighbours.setdefault(start, set()).add(end)
        neighbours.setdefault(end, set()).add(start)
        for pair in ((start, end), (end, start)):
            pair_length[pair] = min(length, pair_length.get(pair, length))
    controlled_into: dict[str, set[str]] = {}
    if tll_path.is_file():
        for element in _completed_elements(tll_path.open("rb")):
            if element.tag == "connection" and element.get("tl") and element.get("to") in edges:
                controlled_into.setdefault(element.get("to"), set()).add(element.get("tl"))
    return _PlainRoadGraph(nodes, edges, incoming, neighbours, pair_length, controlled_into)


def _upstream_signals(graph: _PlainRoadGraph, edge_id: str, limit_m: float) -> tuple[str, float, list[tuple[str, float]]]:
    """Follow the traffic on ``edge_id`` back through two-neighbour nodes to the first other node.

    Returns that node, its distance along the road and the signals passed within ``limit_m``, nearest first: nodes
    with at most two neighbours whose signalised connections lead into the walked edge, with their distance to the
    end of ``edge_id``.
    """
    signals: list[tuple[str, float]] = []
    distance, seen = 0.0, set()
    while True:
        start, end, length, _ = graph.edges[edge_id]
        distance += length
        seen.add(edge_id)
        neighbour_count = len(graph.neighbours.get(start, ()))
        if neighbour_count <= 2 and distance <= limit_m and graph.controlled_into.get(edge_id):
            signals.append((start, distance))
        upstream = [row for row in graph.incoming.get(start, ())
                    if graph.edges[row][0] not in (end, start) and row not in seen]
        if neighbour_count != 2 or not upstream:
            return start, distance, signals
        edge_id = upstream[0]


def _chain_end(graph: _PlainRoadGraph, first: str, second: str, junctions: set[str], limit_m: float) -> tuple[str, float]:
    """The node where the road from ``first`` through ``second`` stops having two neighbours, and its distance."""
    previous, current, distance = first, second, graph.pair_length[(first, second)]
    while distance <= limit_m and current not in junctions and len(graph.neighbours.get(current, ())) == 2:
        following = next(iter(graph.neighbours[current] - {previous}))
        previous, current = current, following
        distance += graph.pair_length[(previous, current)]
    return current, distance


def _node_order(node_id: str) -> tuple[int, str]:
    return len(node_id), node_id


def _stop_line_centres(
    graph: _PlainRoadGraph,
    *,
    source_nodes: set[str],
    crossing_signals: set[str],
    grouped_signals: set[str],
    signal_distance_m: float,
    cluster_distance_m: float,
    slack: int,
    stub_m: float,
    split_clusters: set[str] | None = None,
    dropped_nodes: set[str] | None = None,
) -> dict[str, Any]:
    """Junction centres that the stop-line signals around them should control, and the signals that served them.

    Junction nodes linked by a road chain of at most ``cluster_distance_m`` form one cluster; every chain between two
    nodes of a cluster lies inside it. A signalised junction node takes part when it is a member of a joined group
    (``grouped_signals``) or a crossing signal, but it is never a centre on its own. Approaches are the road edges into
    the cluster from outside it, and only passenger approaches decide, as in netconvert's --tls.guess-signals: at
    least two signalised, at most ``slack`` without a signal and fewer missing than found. An approach whose walk
    ends at a dead end within ``stub_m`` does not count. When a cluster of several nodes does not qualify, each of
    its nodes is tried alone. The long-cycle guard passes the ids of the clusters to try node by node at once
    (``split_clusters``) and the nodes that are never a centre on their own (``dropped_nodes``).
    """
    split_clusters, dropped_nodes = split_clusters or set(), dropped_nodes or set()
    junctions = {node_id for node_id, (_, _, node_type, tl) in graph.nodes.items()
                 if node_type not in _RAIL_NODE_TYPES and len(graph.neighbours.get(node_id, ())) >= 3
                 and (tl is None or node_id in grouped_signals or node_id in crossing_signals)}

    def cluster(nodes: set[str], distance_m: float) -> list[list[str]]:
        """The nodes linked by road chains of at most ``distance_m`` through no other junction, smallest id first."""
        parent = {node_id: node_id for node_id in nodes}

        def find(node_id: str) -> str:
            while parent[node_id] != node_id:
                parent[node_id] = parent[parent[node_id]]
                node_id = parent[node_id]
            return node_id

        for node_id in sorted(nodes):
            for neighbour in sorted(graph.neighbours[node_id]):
                end, distance = _chain_end(graph, node_id, neighbour, junctions, distance_m)
                if end != node_id and end in nodes and distance <= distance_m:
                    parent[find(end)] = find(node_id)
        grouped: dict[str, list[str]] = {}
        for node_id in nodes:
            grouped.setdefault(find(node_id), []).append(node_id)
        return sorted((sorted(rows, key=_node_order) for rows in grouped.values()), key=lambda rows: _node_order(rows[0]))

    clusters = cluster(junctions, cluster_distance_m)
    limit_m = max(signal_distance_m, cluster_distance_m, stub_m)

    def centre(members: list[str]) -> tuple[dict[str, Any] | None, str]:
        inside = set(members)
        approaches, inner, stubs = [], [], []
        for node_id in members:
            for edge_id in graph.incoming.get(node_id, ()):
                if graph.edges[edge_id][0] == node_id:
                    continue
                end, distance, signals = _upstream_signals(graph, edge_id, limit_m)
                if end in inside:
                    inner.extend(node for node, _ in signals)
                    continue
                if len(graph.neighbours.get(end, ())) == 1 and distance <= stub_m:
                    stubs.append(edge_id)
                    continue
                within = [(node, round(at, 2)) for node, at in signals if at <= signal_distance_m]
                approaches.append({"edge": edge_id, "junction": node_id, "passenger": graph.edges[edge_id][3],
                                   "signal": within[0][0] if within else None,
                                   "signal_distance_m": within[0][1] if within else None,
                                   "signals": [node for node, _ in within]})
        passenger = [row for row in approaches if row["passenger"]]
        found = sum(1 for row in passenger if row["signal"])
        missing = len(passenger) - found
        if found < 2 or missing > slack or missing >= found:
            return None, ("no_signalised_approach" if not found else "unsignalised_approach" if missing
                          else "fewer_than_two_signalised_approaches")
        if not inside <= source_nodes:
            return None, "node_not_in_source_osm"
        served = sorted(({node for row in approaches for node in row["signals"]} | set(inner)) - inside, key=_node_order)
        return {
            "tl": _STOP_LINE_CENTRE_PREFIX + members[0], "nodes": members,
            "diameter_m": round(max((math.dist(graph.nodes[a][:2], graph.nodes[b][:2])
                                     for a in members for b in members), default=0.0), 2),
            "passenger_approach_count": len(passenger), "signalised_passenger_approach_count": found,
            "approaches": approaches, "dead_end_stub_edges": stubs,
            "inner_signal_nodes": sorted(set(inner), key=_node_order),
            "signalised_member_nodes": [node for node in members if graph.nodes[node][3]],
            "demoted_signal_nodes": [node for node in served if node in source_nodes and node not in crossing_signals],
            "crossing_signal_nodes": [node for node in served if node in source_nodes and node in crossing_signals],
            "grouped_signal_nodes": [node for node in served if node in grouped_signals],
        }, ""

    def unsignalised_side(node_id: str, inside: set[str]) -> bool:
        """Whether a cluster member has external passenger approaches and none of them carries a signal."""
        signalised = []
        for edge_id in graph.incoming.get(node_id, ()):
            if graph.edges[edge_id][0] == node_id or not graph.edges[edge_id][3]:
                continue
            end, distance, signals = _upstream_signals(graph, edge_id, limit_m)
            if end not in inside and not (len(graph.neighbours.get(end, ())) == 1 and distance <= stub_m):
                signalised.append(any(at <= signal_distance_m for _, at in signals))
        return bool(signalised) and not any(signalised)

    def parts(members: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
        """Centres among the parts of a cluster that does not qualify, and the nodes left for the single tries.

        The members are re-clustered at _STOP_LINE_SUB_CLUSTER_DISTANCE_M first: a 30 m chain often takes the two
        carriageways of a junction together with a side junction. Of what is left, members whose external approaches
        all lack a signal are peeled off until none is left to peel, and the rest is clustered again.
        """
        found, rest = [], []
        for part in cluster(set(members), _STOP_LINE_SUB_CLUSTER_DISTANCE_M):
            row = centre(part)[0] if len(part) > 1 and _STOP_LINE_CENTRE_PREFIX + part[0] not in split_clusters else None
            if row:
                found.append(row)
            else:
                rest.extend(part)
        keep = set(rest)
        while len(keep) > 1:
            peeled = {node_id for node_id in keep if unsignalised_side(node_id, keep)}
            if not peeled or peeled == keep:
                break
            keep -= peeled
        if len(keep) > 1 and keep != set(rest):
            left = [node_id for node_id in rest if node_id not in keep]
            for part in cluster(keep, cluster_distance_m):
                row = (centre(part)[0] if len(part) > 1 and _STOP_LINE_CENTRE_PREFIX + part[0] not in split_clusters
                       else None)
                if row:
                    found.append(row)
                else:
                    left.extend(part)
            rest = left
        return found, sorted(rest, key=_node_order)

    centres, rejected, fallback, guarded = [], Counter(), 0, []
    for members in clusters:
        tl_id = _STOP_LINE_CENTRE_PREFIX + members[0]
        if len(members) == 1 and members[0] in dropped_nodes:
            guarded.append({"tl": tl_id, "nodes": members, "action": "dropped"})
            continue
        row, reason = (None, "long_cycle") if tl_id in split_clusters else centre(members)
        if row is not None:
            centres.append(row)
            continue
        rejected[reason] += 1
        if len(members) > 1:
            # A cluster that does not qualify as a whole: its parts, then each of its nodes may still qualify. A
            # cluster the long-cycle guard split goes to single nodes at once. A node that already has a
            # controller keeps it.
            found, rest = (parts(members) if _STOP_LINE_SUB_CLUSTERS and tl_id not in split_clusters
                           else ([], members))
            singles = [row for row, _ in (centre([node_id]) for node_id in rest
                                          if graph.nodes[node_id][3] is None and node_id not in dropped_nodes)
                       if row is not None]
            centres.extend([*found, *singles])
            fallback += len(found) + len(singles)
            if tl_id in split_clusters:
                guarded.append({"tl": tl_id, "nodes": members, "action": "single_nodes",
                                "single_centres": [row["tl"] for row in singles]})
    # A signal that served two centres is demoted once.
    demoted = sorted({node for row in centres for node in row["demoted_signal_nodes"]}, key=_node_order)
    return {
        "signal_distance_m": signal_distance_m, "cluster_distance_m": cluster_distance_m, "slack": slack,
        "stub_m": stub_m, "junction_node_count": len(junctions), "junction_cluster_count": len(clusters),
        "multi_node_junction_cluster_count": sum(1 for rows in clusters if len(rows) > 1),
        "centre_count": len(centres), "multi_node_centre_count": sum(1 for row in centres if len(row["nodes"]) > 1),
        "single_node_fallback_centre_count": fallback,
        "centre_node_count": sum(len(row["nodes"]) for row in centres),
        "demoted_signal_node_count": len(demoted),
        "served_crossing_signal_node_count": len({node for row in centres for node in row["crossing_signal_nodes"]}),
        "served_grouped_signal_node_count": len({node for row in centres for node in row["grouped_signal_nodes"]}),
        "rejected_cluster_counts": dict(sorted(rejected.items())), "long_cycle_fallbacks": guarded,
        "centres": centres, "demoted_signal_nodes": demoted,
    }


def _program_cycles(path: Path, prefix: str) -> dict[str, float]:
    """Cycle of every program in a net or plain tll file whose controller id starts with ``prefix``."""
    cycles: dict[str, float] = {}
    for element in _completed_elements(path.open("rb")):
        if element.tag == "tlLogic" and element.get("id", "").startswith(prefix):
            cycles[element.get("id")] = round(sum(float(phase.get("duration", "0"))
                                                  for phase in element.findall("phase")), 6)
    return cycles


class _ProgramDurations:
    """The phase durations of every program of one streamed file, as written: ``cycles(prefix)`` is then
    ``_program_cycles(path, prefix)`` without another read of the file."""

    def __init__(self) -> None:
        self._programs: list[tuple[str | None, list[str]]] = []

    def add(self, element: ET.Element) -> None:
        if element.tag == "tlLogic":
            self._programs.append(
                (element.get("id"), [phase.get("duration", "0") for phase in element.findall("phase")]))

    def cycles(self, prefix: str) -> dict[str | None, float]:
        cycles: dict[str | None, float] = {}
        for tl_id, durations in self._programs:
            if ("" if tl_id is None else tl_id).startswith(prefix):
                cycles[tl_id] = round(sum(float(duration) for duration in durations), 6)
        return cycles


def _signal_node_rows(
    patched: list[tuple[str, str, str]], centres: list[dict[str, Any]], demoted: Iterable[str],
) -> tuple[list[tuple[str, str, str | None]], list[str]]:
    """Node file rows: joined groups without the members that serve a centre or are demoted, centres, demotions.

    A joined group left with fewer than two members dissolves, and its last member keeps its own controller.
    """
    centre_nodes = {node_id: row["tl"] for row in centres for node_id in row["nodes"]}
    demoted = set(demoted) - set(centre_nodes)
    groups: dict[str, list[tuple[str, str]]] = {}
    for node_id, node_type, tl_id in patched:
        if node_id not in demoted and node_id not in centre_nodes:
            groups.setdefault(tl_id, []).append((node_id, node_type))
    dissolved = sorted({tl_id for _, _, tl_id in patched} - {tl_id for tl_id, rows in groups.items() if len(rows) > 1})
    rows: list[tuple[str, str, str | None]] = [
        (node_id, node_type, tl_id) for tl_id, members in groups.items() if len(members) > 1
        for node_id, node_type in members]
    rows += [(node_id, "traffic_light", tl_id) for node_id, tl_id in centre_nodes.items()]
    rows += [(node_id, "priority", None) for node_id in sorted(demoted, key=_node_order)]
    return rows, dissolved


def _series_demotions(
    graph: _PlainRoadGraph, traps: Iterable[Mapping[str, Any]], *, source_nodes: set[str], centre_nodes: set[str],
) -> tuple[list[str], list[dict[str, Any]]]:
    """The signal node to demote for each series trap of the master, and the traps that keep both signals.

    A node can be demoted when it is not a centre node, has at most two road neighbours (a stop line or crossing
    off the junction) and comes from the source OSM. When both can, the downstream one goes: drivers keep the
    first stop line they meet.
    """
    demoted: set[str] = set()
    unresolved = []
    for trap in traps:
        candidates = [trap[key] for key in ("downstream_node", "upstream_node")
                      if trap[key] in source_nodes and trap[key] not in centre_nodes
                      and len(graph.neighbours.get(trap[key], ())) <= 2]
        if candidates:
            demoted.add(candidates[0])
        else:
            unresolved.append(dict(trap))
    return sorted(demoted, key=_node_order), unresolved


def _series_signal_traps(net_file: Path) -> dict[str, Any]:
    """Pairs of controllers in series on a vehicle lane with less than _SERIES_STORAGE_M (two cars) between them.

    From each signalised vehicle link the walk follows the lane it leads into, and further through unsignalised
    connections, while the summed length of these normal lanes stays below _SERIES_STORAGE_M and at most
    _SERIES_WALK_LANES lanes; a signalised link of another controller on the way closes a pair. The two links'
    greens (G or g, per second over the least common multiple of both cycles, capped at _SERIES_HORIZON_CAP_S) are
    compared: a pair is a trap when both links turn green but are green together for less than
    _SERIES_MIN_COMMON_GREEN_SHARE of the shorter green.
    """
    scan = _SeriesSignalScan()
    for element in _completed_elements(net_file.open("rb")):
        scan.add(element)
    return scan.traps()


class _SeriesSignalScan:
    """What _series_signal_traps reads of a streamed net: ``add`` takes each completed element and ``traps`` gives
    the result, so a caller that already reads the net can share its read."""

    def __init__(self) -> None:
        from .network.network_layers import VEHICLE_LAYER_CLASSES
        from .osm_access import _permission_set

        self._permission_set = _permission_set
        self._vehicle_classes = frozenset(VEHICLE_LAYER_CLASSES)
        self._lane_length: dict[str, float] = {}
        self._edge_to: dict[str, str] = {}
        self._out: dict[str, list[tuple[str, str | None, int]]] = {}
        self._programs: dict[str, tuple[int, list[str]]] = {}

    def add(self, element: ET.Element) -> None:
        lane_length, edge_to, programs = self._lane_length, self._edge_to, self._programs
        if element.tag == "edge" and not element.get("function"):
            edge_to[element.get("id")] = element.get("to")
            for lane in element.findall("lane"):
                attributes = lane.attrib if "allow" in lane.attrib or "disallow" in lane.attrib else element.attrib
                if self._permission_set(attributes) & self._vehicle_classes:
                    lane_length[lane.get("id")] = float(lane.get("length", "0"))
        elif element.tag == "tlLogic" and element.get("id") not in programs:
            seconds = [phase.get("state", "") for phase in element.findall("phase")
                       for _ in range(max(1, round(float(phase.get("duration", "0")))))]
            offset = round(float(element.get("offset", "0") or 0))
            programs[element.get("id")] = (offset, seconds)
        elif element.tag == "connection" and element.get("from") in edge_to:
            from_lane = f"{element.get('from')}_{element.get('fromLane')}"
            to_lane = f"{element.get('to')}_{element.get('toLane')}"
            if from_lane in lane_length and to_lane in lane_length:
                self._out.setdefault(from_lane, []).append(
                    (to_lane, element.get("tl"), int(element.get("linkIndex", "-1"))))

    def traps(self) -> dict[str, Any]:
        return _series_traps_of(self._lane_length, self._edge_to, self._out, self._programs)


def _series_traps_of(
    lane_length: dict[str, float], edge_to: dict[str, str], out: dict[str, list[tuple[str, str | None, int]]],
    programs: dict[str, tuple[int, list[str]]],
) -> dict[str, Any]:
    """The pairs and traps of _series_signal_traps from the lanes, links and programs of a net."""
    storage_m, walk_lanes = _SERIES_STORAGE_M, _SERIES_WALK_LANES
    min_share, horizon_cap_s = _SERIES_MIN_COMMON_GREEN_SHARE, _SERIES_HORIZON_CAP_S
    green_cache: dict[tuple[str, int], list[bool]] = {}

    def green(tl_id: str, index: int) -> list[bool]:
        if (tl_id, index) not in green_cache:
            _, seconds = programs[tl_id]
            green_cache[(tl_id, index)] = [len(state) > index and state[index] in "Gg" for state in seconds]
        return green_cache[(tl_id, index)]

    pairs: dict[tuple[str, int, str, int], dict[str, Any]] = {}
    for from_lane, links in out.items():
        for to_lane, tl_id, index in links:
            if not tl_id or tl_id not in programs or lane_length[to_lane] >= storage_m:
                continue
            frontier = [(to_lane, lane_length[to_lane], 1)]
            while frontier:
                lane, storage, depth = frontier.pop()
                for next_lane, next_tl, next_index in out.get(lane, ()):
                    if next_tl and next_tl != tl_id and next_tl in programs:
                        key = (tl_id, index, next_tl, next_index)
                        if key not in pairs or storage < pairs[key]["storage_m"]:
                            pairs[key] = {"upstream_tl": tl_id, "upstream_link": index,
                                          "upstream_node": edge_to[from_lane.rsplit("_", 1)[0]],
                                          "upstream_lane": from_lane, "downstream_tl": next_tl,
                                          "downstream_link": next_index, "downstream_lane": lane,
                                          "downstream_node": edge_to[lane.rsplit("_", 1)[0]],
                                          "storage_m": round(storage, 2)}
                    elif not next_tl and depth < walk_lanes and storage + lane_length[next_lane] < storage_m:
                        frontier.append((next_lane, storage + lane_length[next_lane], depth + 1))
    traps = []
    for (up_tl, up_index, down_tl, down_index), row in sorted(pairs.items()):
        up, down = green(up_tl, up_index), green(down_tl, down_index)
        up_offset, down_offset = programs[up_tl][0], programs[down_tl][0]
        horizon = min(math.lcm(len(up), len(down)), horizon_cap_s)
        up_green = down_green = common = 0
        for second in range(horizon):
            a, b = up[(second - up_offset) % len(up)], down[(second - down_offset) % len(down)]
            up_green, down_green, common = up_green + a, down_green + b, common + (a and b)
        shorter = min(up_green, down_green)
        row.update(horizon_s=horizon, upstream_green_s=up_green, downstream_green_s=down_green, common_green_s=common)
        if shorter and common < min_share * shorter:
            traps.append(row)
    return {"storage_m": storage_m, "min_common_green_share": min_share, "pair_count": len(pairs),
            "trap_count": len(traps), "no_common_green_count": sum(1 for row in traps if not row["common_green_s"]),
            "traps": traps}


def _vehicle_signal_groups(
    *,
    filtered_osm: Path,
    root: Path,
    work_dir: Path,
    allowed_highways: set[str],
    tls_join_distance_m: float,
    input_options: list[str],
    include_railway: bool,
    allowed_railways: set[str] | None,
    netconvert_binary: str,
    command_runner: Callable[..., Any],
    timeout_seconds: float,
    split_clusters: Iterable[str] = (),
    dropped_nodes: Iterable[str] = (),
    long_centres: Iterable[str] = (),
    series_traps: Iterable[Mapping[str, Any]] = (),
    joins: Iterable[Iterable[str]] = (),
    dissolved_groups: Iterable[str] = (),
    stripped_groups: Iterable[str] = (),
) -> dict[str, Any]:
    """Signal groups of a vehicle-road build of the same input, as a node file for the multimodal master.

    netconvert's --tls.join clusters signals across short edges of any class. In a multimodal build the short
    footway, cycleway and crossing segments link neighbouring junctions, so whole blocks become one controller.
    The vehicle-road build runs the same join on the vehicle highways only; every node whose controller id differs
    from its own id gets that id in the node file, which the master loads instead of --tls.join.

    Crossing signals (``_is_crossing_signal``, neighbours counted on the reference OSM's highway ways) stay out of
    every group and keep their own controller. On vehicle roads only they control no conflict, so the join takes
    them in by distance alone. In the master each brings crossings and bike links, and netconvert gives every signal
    group of a joined program its own green. Central Dresden: Georgplatz joined 9 junction and 8 crossing signals
    into a 612 s, 54-phase program, 90 s without the crossings. A joined controller keeps the reference build's id
    while two or more of its signals remain; a group left with one signal dissolves, and that signal keeps its own.

    The same file carries the stop-line centres (_stop_line_centres) and the signals they demote. A check build of
    the vehicle roads with the node file shows each centre's program; a centre above _STOP_LINE_CYCLE_LIMIT_S is
    split into its nodes or dropped. The master check passes back the centres it found long (``long_centres``),
    the fallbacks already made (``split_clusters``, ``dropped_nodes``) and its series traps (``series_traps``).
    ``joins`` are split-junction groups (split_junctions.split_junction_groups) the node file joins.

    With _GROUP_CROSSING_SIGNALS the crossing signals stay in their group. A joined controller whose master program
    the check finds above _STOP_LINE_CYCLE_LIMIT_S (passed in ``long_centres`` like a long centre) first loses its
    crossing signals (``stripped_groups`` carries these), and one still long is dissolved: its signals keep their own
    controllers. ``dissolved_groups`` carries the groups dissolved in earlier rounds. The tls join chains signals 35 m apart, and the master gives each
    signal group its own green: in the human-reference exam (Bologna, Viale Gandhi) 12 signals 96 m apart became one
    16-phase, 296 s program that stopped a vehicle of the routeability audit; the real program has 11 phases and 90 s.
    """
    from .road.road_scope import HIGHWAY_CLASS_PRESETS

    highways = sorted(set(allowed_highways) & HIGHWAY_CLASS_PRESETS["full_vehicle"])
    report: dict[str, Any] = {"source": "vehicle_reference_build", "reference_highways": highways,
                              "tls_join_distance_m": tls_join_distance_m, "node_file": None}
    if not highways:
        return {**report, "status": "no_effect", "reason": "no_vehicle_highways"}
    reference_osm = work_dir / "vehicle_reference.osm.xml.gz"
    plain_prefix = work_dir / "vehicle_reference"
    filter_osm_by_highways(filtered_osm, reference_osm, set(highways), include_railway=include_railway,
                           allowed_railways=allowed_railways)
    command = [netconvert_binary, "--osm-files", _relative_to_root(reference_osm, root),
               "--plain-output-prefix", _relative_to_root(plain_prefix, root), *input_options,
               "--no-internal-links", "--tls.join", "--tls.join-dist", f"{tls_join_distance_m:g}"]
    result = _result_to_dict(command_runner(command, cwd=root, timeout_seconds=timeout_seconds))
    report.update(reference_osm={"path": str(reference_osm.resolve()), "sha256": _file_sha256(reference_osm)},
                  command=command, returncode=result.get("returncode"))
    plain_nodes = Path(f"{plain_prefix}.nod.xml")
    controllers: dict[str, list[tuple[str, str]]] = {}
    try:
        if result.get("status") != "pass" or not plain_nodes.is_file():
            raise ET.ParseError("no plain node output")
        for element in _completed_elements(plain_nodes.open("rb")):
            if element.tag == "node" and element.get("tl"):
                controllers.setdefault(element.get("tl"), []).append(
                    (element.get("id"), element.get("type") or "traffic_light"))
    except ET.ParseError:
        return {**report, "status": "blocked", "reason": "vehicle_signal_reference_build_failed"}
    members = {node_id for rows in controllers.values() for node_id, _ in rows}
    source_nodes: set[str] = set()
    member_tags: dict[str, dict[str, str]] = {}
    neighbours: dict[str, set[str]] = {node_id: set() for node_id in members}
    for element in _completed_elements(_open_xml(reference_osm, "rt")):
        if element.tag == "node":
            source_nodes.add(element.get("id"))
            if element.get("id") in members:
                member_tags[element.get("id")] = {tag.get("k"): tag.get("v") for tag in element.findall("tag")}
        elif element.tag == "way" and any(tag.get("k") == "highway" for tag in element.findall("tag")):
            refs = [nd.get("ref") for nd in element.findall("nd")]
            for index, ref in enumerate(refs):
                if ref in members:
                    neighbours[ref].update(refs[max(index - 1, 0):index] + refs[index + 1:index + 2])
    crossing_signals = {node_id for node_id, tags in member_tags.items()
                        if _is_crossing_signal(tags, len(neighbours[node_id] - {node_id}))}
    # A group whose master program is long first loses its crossing signals; a group still long is dissolved.
    group_ids = {tl_id for tl_id, members in controllers.items() if not all(node_id == tl_id for node_id, _ in members)}
    stripped_groups, dissolved_groups = set(stripped_groups or ()), set(dissolved_groups or ())
    for tl_id in sorted(set(long_centres or ()) & group_ids):
        with_crossings = any(node_id in crossing_signals for node_id, _ in controllers[tl_id])
        if _GROUP_CROSSING_SIGNALS and with_crossings and tl_id not in stripped_groups:
            stripped_groups.add(tl_id)
        else:
            dissolved_groups.add(tl_id)
    patched, skipped, split = [], [], []
    for tl_id, members in sorted(controllers.items()):
        if all(node_id == tl_id for node_id, _ in members):
            continue
        missing = sorted(node_id for node_id, _ in members if node_id not in source_nodes)
        if missing or "," in tl_id:
            skipped.append({"tl": tl_id, "reason": "node_not_in_source_osm" if missing else "node_has_several_controllers",
                            "nodes": missing or [node_id for node_id, _ in members]})
            continue
        strip = not _GROUP_CROSSING_SIGNALS or tl_id in stripped_groups
        kept = [(node_id, node_type) for node_id, node_type in members if not (strip and node_id in crossing_signals)]
        if len(kept) < len(members):
            split.append({"tl": tl_id, "crossing_signal_nodes": [node_id for node_id, _ in members
                                                                 if node_id in crossing_signals],
                          "junction_signal_nodes": [node_id for node_id, _ in kept], "dissolved": len(kept) < 2})
        if len(kept) > 1:
            patched.extend((node_id, node_type, tl_id) for node_id, node_type in kept)
    patched = [row for row in patched if row[2] not in dissolved_groups]
    report["dissolved_long_groups"] = sorted(dissolved_groups)
    report["crossing_stripped_groups"] = sorted(stripped_groups)
    report["group_crossing_signals"] = _GROUP_CROSSING_SIGNALS
    report.update(controller_count=len(controllers), joined_controller_count=len({tl for _, _, tl in patched}),
                  patched_node_count=len(patched), skipped_controllers=skipped,
                  crossing_signal_node_count=sum(len(row["crossing_signal_nodes"]) for row in split),
                  split_controller_count=len(split), split_controllers=split[:_SPLIT_CONTROLLER_LIMIT])
    centres: list[dict[str, Any]] = []
    rows: list[tuple[str, str, str | None]] = list(patched)
    joins = [sorted(nodes) for nodes in joins]
    # Left-hand builds need each join's position (_raw_join_positions); right-hand builds keep netconvert's own.
    join_positions = (_raw_join_positions(joins, filtered_osm, Path(f"{plain_prefix}.nod.xml"))
                      if "--lefthand" in input_options and joins else None)
    report["join_positions"] = None if join_positions is None else {"count": len(join_positions), "joins": len(joins)}
    split_clusters, dropped_nodes = set(split_clusters or ()), set(dropped_nodes or ())
    node_file = work_dir / "vehicle_signal_groups.nod.xml"
    graph = _plain_road_graph(plain_prefix)
    if graph is None:
        report["stop_line_centres"] = {"status": "blocked", "reason": "reference_plain_edges_missing"}
    else:
        kept_signals = {node_id for node_id, _, _ in patched} | {
            node_id for row in skipped for node_id, _ in controllers[row["tl"]]}
        # A footway, cycleway or path through a signal node gives it a crossing in the master as well.
        signal_nodes = {node_id for rows in controllers.values() for node_id, _ in rows}
        on_paths: set[str] = set()
        for element in _completed_elements(_open_xml(filtered_osm, "rt")):
            if element.tag == "way":
                highway = next((tag.get("v") for tag in element.findall("tag") if tag.get("k") == "highway"), None)
                if highway and highway not in HIGHWAY_CLASS_PRESETS["full_vehicle"]:
                    on_paths.update(nd.get("ref") for nd in element.findall("nd") if nd.get("ref") in signal_nodes)
        tagged = crossing_signals | {node_id for node_id, tags in member_tags.items() if _carries_crossing(tags)}
        crossings = tagged | on_paths
        check_prefix = work_dir / "vehicle_reference_check"
        check_command = [netconvert_binary, "--osm-files", _relative_to_root(reference_osm, root),
                         "--plain-output-prefix", _relative_to_root(check_prefix, root), *input_options,
                         "--no-internal-links", "--node-files", _relative_to_root(node_file, root)]
        pending, guard_rounds = set(long_centres or ()), []
        for guard_round in range(_STOP_LINE_GUARD_ROUNDS + 1):
            found = _stop_line_centres(graph, source_nodes=source_nodes, crossing_signals=crossings,
                                       grouped_signals=kept_signals, signal_distance_m=_STOP_LINE_SIGNAL_DISTANCE_M,
                                       cluster_distance_m=_STOP_LINE_CLUSTER_DISTANCE_M,
                                       slack=_STOP_LINE_SIGNAL_SLACK, stub_m=_STOP_LINE_STUB_M,
                                       split_clusters=split_clusters, dropped_nodes=dropped_nodes)
            centres = found.pop("centres")
            by_tl = {row["tl"]: row for row in centres}
            centre_nodes = {node_id for row in centres for node_id in row["nodes"]}
            served_crossings = {node_id for row in centres for node_id in row["crossing_signal_nodes"]}
            series_demoted, unresolved = _series_demotions(graph, series_traps or (), source_nodes=source_nodes,
                                                           centre_nodes=centre_nodes)
            demoted = {*found["demoted_signal_nodes"], *series_demoted,
                       *(served_crossings if _STOP_LINE_CROSSING_SIGNALS == "demote" else ())}
            rows, dissolved = _signal_node_rows(patched, centres, demoted)
            _write_signal_node_file(node_file, rows, joins, join_positions)
            long = {tl_id for tl_id in pending if tl_id in by_tl}
            pending = set()
            if not long and centres and guard_round < _STOP_LINE_GUARD_ROUNDS:
                # The vehicle-road build with the node file shows the centre programs netconvert makes.
                checked = _result_to_dict(command_runner(check_command, cwd=root, timeout_seconds=timeout_seconds))
                check_tll = Path(f"{check_prefix}.tll.xml")
                cycles = (_program_cycles(check_tll, _STOP_LINE_CENTRE_PREFIX)
                          if checked.get("status") == "pass" and check_tll.is_file() else {})
                long = {tl_id for tl_id, cycle in cycles.items() if cycle > _STOP_LINE_CYCLE_LIMIT_S and tl_id in by_tl}
                guard_rounds.append({"returncode": checked.get("returncode"), "centre_programs": len(cycles),
                                     "long_centres": {tl_id: cycles[tl_id] for tl_id in sorted(long)}})
            if not long or guard_round == _STOP_LINE_GUARD_ROUNDS:
                break
            for tl_id in long:
                if len(by_tl[tl_id]["nodes"]) > 1:
                    split_clusters.add(tl_id)
                else:
                    dropped_nodes.add(by_tl[tl_id]["nodes"][0])
        found.update(kept_path_crossing_signal_node_count=len(served_crossings - tagged),
                     cycle_limit_s=_STOP_LINE_CYCLE_LIMIT_S, guard_rounds=guard_rounds,
                     split_clusters=sorted(split_clusters, key=_node_order),
                     dropped_nodes=sorted(dropped_nodes, key=_node_order),
                     series_demoted_signal_nodes=series_demoted, unresolved_series_traps=unresolved,
                     unresolved_series_trap_controllers=sorted(
                         {trap[key] for trap in unresolved for key in ("upstream_tl", "downstream_tl")}),
                     dissolved_joined_controllers=dissolved)
        detail_file = work_dir / "stop_line_centres.json"
        write_json_atomic(detail_file, {**found, "centres": centres})
        report["stop_line_centres"] = {
            "status": "measured" if centres else "no_effect",
            **{key: value for key, value in found.items()
               if key not in ("demoted_signal_nodes", "series_demoted_signal_nodes", "unresolved_series_traps",
                              "long_cycle_fallbacks")},
            "long_cycle_fallback_count": len(found["long_cycle_fallbacks"]),
            "series_demoted_signal_node_count": len(series_demoted), "unresolved_series_trap_count": len(unresolved),
            "crossing_signals": _STOP_LINE_CROSSING_SIGNALS, "detail_file": str(detail_file.resolve()),
            "centres": [{key: row[key] for key in ("tl", "nodes", "passenger_approach_count",
                                                   "signalised_passenger_approach_count", "demoted_signal_nodes",
                                                   "crossing_signal_nodes")}
                        for row in centres[:_STOP_LINE_CENTRE_LIMIT]]}
        report.update(demoted_signal_node_count=sum(1 for _, node_type, tl_id in rows if tl_id is None),
                      demoted_crossing_signal_node_count=sum(
                          1 for node_id, _, tl_id in rows if tl_id is None and node_id in crossings),
                      kept_crossing_signal_node_count=len(served_crossings - {node_id for node_id, _, tl_id in rows
                                                                             if tl_id is None}))
    # The signals a centre took over that the reference build has in one controller with a node of the centre: they are
    # part of the same junction, and the join step takes them in with it (split_junctions._take_in_centre_signals).
    group_of = {node_id: tl_id for tl_id, signals in controllers.items() if len(signals) > 1 for node_id, _ in signals}
    centre_signals = {}
    for row in centres:
        own_groups = {group_of[node_id] for node_id in row["nodes"] if node_id in group_of}
        if same_group := [node_id for node_id in row["demoted_signal_nodes"] if group_of.get(node_id) in own_groups]:
            centre_signals[row["tl"]] = same_group
    report["centre_group_signals"] = centre_signals
    report.update(centre_controller_count=len(centres), centre_node_count=sum(len(row["nodes"]) for row in centres),
                  split_clusters=sorted(split_clusters, key=_node_order),
                  dropped_nodes=sorted(dropped_nodes, key=_node_order), joins=joins)
    if not rows and not joins:
        reason = "every_joined_group_dissolved" if split else "no_joined_vehicle_signals"
        return {**report, "status": "no_effect", "reason": reason}
    if graph is None:
        _write_signal_node_file(node_file, rows, joins, join_positions)
    return {**report, "status": "measured", "node_file": str(node_file.resolve()),
            "node_file_sha256": _file_sha256(node_file)}


def _write_signal_node_file(
    path: Path, rows: Iterable[tuple[str, str, str | None]], joins: Iterable[Iterable[str]] = (),
    join_positions: Mapping[tuple[str, ...], tuple[float, float]] | None = None,
) -> None:
    nodes = ET.Element("nodes")
    for node_id, node_type, tl_id in rows:
        ET.SubElement(nodes, "node", {"id": node_id, "type": node_type, **({"tl": tl_id} if tl_id else {})})
    for group in joins:
        position = (join_positions or {}).get(tuple(sorted(group)))
        ET.SubElement(nodes, "join", {"nodes": " ".join(group),
                                      **({"x": f"{position[0]:.3f}", "y": f"{position[1]:.3f}"} if position else {})})
    ET.indent(nodes)
    path.write_bytes(ET.tostring(nodes, encoding="utf-8", xml_declaration=True))


def _raw_join_positions(
    joins: Iterable[Iterable[str]], osm_file: Path, plain_node_file: Path,
) -> dict[tuple[str, ...], tuple[float, float]]:
    """Each join's centre in the projected coordinates netconvert uses before it shifts the net (x, y of a <join>).

    netconvert 1.27.1 with --lefthand places a node it joins from a <join> row at an invalid y (-2^30) and derives
    the net offset from it: Dublin's master had netOffset y 1073741824 and each joined junction 10^9 m from its
    edges. A join row with an explicit position in these coordinates is placed correctly (checked on Dublin: the
    other junctions keep the right-hand coordinates). The projection is the one the reference build wrote.
    """
    from pyproj import Transformer

    groups = [tuple(sorted(group)) for group in joins]
    if not groups or not plain_node_file.is_file():
        return {}
    projection = None
    for element in _completed_elements(plain_node_file.open("rb")):
        if element.tag == "location":
            projection = element.get("projParameter")
            break
    if not projection or projection == "!":
        return {}
    wanted = {node_id for group in groups for node_id in group}
    lonlat: dict[str, tuple[float, float]] = {}
    for element in _completed_elements(_open_xml(osm_file, "rt")):
        if element.tag == "node" and element.get("id") in wanted:
            lonlat[element.get("id")] = (float(element.get("lon")), float(element.get("lat")))
    transform = Transformer.from_crs("EPSG:4326", projection, always_xy=True)
    positions = {}
    for group in groups:
        points = [transform.transform(*lonlat[node_id]) for node_id in group if node_id in lonlat]
        if len(points) == len(group):
            positions[group] = (sum(x for x, _ in points) / len(points), sum(y for _, y in points) / len(points))
    return positions


_SIGNAL_TYPES = frozenset({"traffic_light", "traffic_light_right_on_red", "traffic_light_unregulated"})


def _signal_node_file_master_check(node_file: Path, net_file: Path) -> dict[str, Any]:
    """Whether every row of the signal node file took effect in the master, its centre cycles, crossings and traps.

    A row with a ``tl`` took effect when its node is a signal junction and a connection from an edge ending there
    carries that controller; a priority row, when its node is not a signal junction. A demoted row was a signal node
    in the reference build, so its crossings would have been signalised without the node file; a centre node was a
    priority node, so its signalised crossings are new. ``series_traps`` lists every pair of _series_signal_traps.

    A row whose node a <join> row joined took effect when the joined junction exists and, for a row with a ``tl``,
    is a signal junction (netconvert names its controller after the cluster). The program of every joined junction
    is checked against the cycle limit like the centres: netconvert gives each signal group of a joined junction
    its own green, so a join of several signals can run far longer than any of them did.
    """
    from .split_junctions import cluster_id

    root = ET.parse(node_file).getroot()
    rows = [(element.get("id"), element.get("type"), element.get("tl")) for element in root if element.tag == "node"]
    joined_into = {node_id: cluster_id(element.get("nodes", "").split())
                   for element in root if element.tag == "join" for node_id in element.get("nodes", "").split()}
    wanted = {node_id for node_id, _, _ in rows} | set(joined_into.values())
    edge_to: dict[str, str] = {}
    crossing_edges: set[str] = set()
    junctions: dict[str, tuple[str, list[str]]] = {}
    controllers_at: dict[str, set[str]] = {}
    controlled_crossings: set[str] = set()
    # One read of the master serves the rows, the cycles and the series traps. The series scan is fed while it
    # reads without an error; what it raises is raised after the cycles, where its own read of the file raised it.
    durations = _ProgramDurations()
    series_scan: _SeriesSignalScan | None = _SeriesSignalScan()
    series_error: Exception | None = None
    for element in _completed_elements(net_file.open("rb")):
        durations.add(element)
        if series_scan is not None:
            try:
                series_scan.add(element)
            except Exception as error:  # noqa: BLE001 - kept and raised below, in the order of the separate reads.
                series_scan, series_error = None, error
        if element.tag == "edge":
            if element.get("function") == "crossing":
                crossing_edges.add(element.get("id"))
            elif not element.get("function"):
                edge_to[element.get("id")] = element.get("to")
        elif element.tag == "junction" and element.get("id") in wanted:
            junctions[element.get("id")] = (element.get("type") or "", (element.get("intLanes") or "").split())
        elif element.tag == "connection" and element.get("tl"):
            node_id = edge_to.get(element.get("from"))
            if node_id in wanted:
                controllers_at.setdefault(node_id, set()).add(element.get("tl"))
            for key in ("from", "to"):
                if element.get(key) in crossing_edges:
                    controlled_crossings.add(element.get(key))

    def crossings(node_id: str) -> set[str]:
        return {lane.rsplit("_", 1)[0] for lane in junctions.get(node_id, ("", []))[1]} & crossing_edges

    not_applied, lost, gained, centre_clusters = [], set(), set(), set()
    for node_id, node_type, tl_id in rows:
        target = joined_into.get(node_id, node_id)
        found_type = junctions.get(target, (None, []))[0]
        found_tls = sorted(controllers_at.get(target, ()))
        if target != node_id:
            applied = found_type in _SIGNAL_TYPES if tl_id else found_type is not None
            if tl_id and tl_id.startswith(_STOP_LINE_CENTRE_PREFIX):
                centre_clusters.add(target)
        else:
            applied = (found_type in _SIGNAL_TYPES and tl_id in found_tls) if tl_id else (
                found_type is not None and found_type not in _SIGNAL_TYPES)
        if not applied:
            not_applied.append({"node": node_id, "type": node_type, "tl": tl_id, "found_type": found_type,
                                "found_tls": found_tls, **({"joined_into": target} if target != node_id else {})})
        if target != node_id:
            continue
        if tl_id is None:
            lost |= crossings(node_id)
        elif tl_id.startswith(_STOP_LINE_CENTRE_PREFIX):
            gained |= crossings(node_id) & controlled_crossings
    cycles = durations.cycles(_STOP_LINE_CENTRE_PREFIX)
    joined_cycles = {tl_id: cycle for tl_id, cycle in durations.cycles("cluster_").items()
                     if tl_id in set(joined_into.values())}
    cluster_cycles = {tl_id: cycle for tl_id, cycle in joined_cycles.items() if tl_id in centre_clusters}
    longest = sorted({**cycles, **cluster_cycles}.items(), key=lambda row: (-row[1], row[0]))
    # Controllers of the tls join that the node file names for two or more signals (not centres, not joins).
    group_ids = {tl_id for node_id, _, tl_id in rows if tl_id and not tl_id.startswith(_STOP_LINE_CENTRE_PREFIX)
                 and node_id not in joined_into}
    group_cycles = {tl_id: cycle for tl_id, cycle in durations.cycles("").items() if tl_id in group_ids}
    if series_error is not None:
        raise series_error
    series = series_scan.traps()
    return {
        "status": "review_required" if not_applied else "pass",
        **({"reason": "node_file_rows_not_applied"} if not_applied else {}),
        "node_file_row_count": len(rows), "not_applied_count": len(not_applied),
        "missing_node_count": sum(1 for row in not_applied if row["found_type"] is None),
        "join_count": len(set(joined_into.values())), "joined_row_count": sum(1 for row in rows if row[0] in joined_into),
        "missing_join_count": len(set(joined_into.values()) - set(junctions)),
        "not_applied": not_applied[:_STOP_LINE_CENTRE_LIMIT],
        "crossings_unsignalised_at_demoted_nodes": len(lost),
        "crossings_signalised_at_centres": len(gained),
        "signalised_crossing_count": len(controlled_crossings),
        "centre_controller_count": len(cycles) + len(cluster_cycles),
        "centre_cycle_max_s": longest[0][1] if longest else None,
        "long_centre_cycles": {tl_id: cycle for tl_id, cycle in longest
                               if cycle > _STOP_LINE_CYCLE_LIMIT_S and tl_id in cycles},
        "long_joined_cycles": {tl_id: cycle for tl_id, cycle in sorted(joined_cycles.items())
                               if cycle > _STOP_LINE_CYCLE_LIMIT_S},
        "long_group_cycles": {tl_id: cycle for tl_id, cycle in sorted(group_cycles.items())
                              if cycle > _STOP_LINE_CYCLE_LIMIT_S},
        "series_pair_count": series["pair_count"], "series_trap_count": series["trap_count"],
        "series_no_common_green_count": series["no_common_green_count"],
        "series_traps": series["traps"],
    }


# OSM width tags split over two directions, or a two-way way with lanes=1, give lanes of 1.25-1.75 m. A 1.8 m car on
# such a lane overlaps the opposite lane, and SUMO reports the passing vehicles as junction collisions (central
# Dresden: 16 of 22 at low load). Lanes open to passenger cars are widened to this width.
_MIN_PASSENGER_LANE_WIDTH_M = 2.5
# Widening grows the junction polygons, so more edges are swallowed when the joins come after it. Off: see
# split_junctions.SPLIT_ATTACH_TWO_NEIGHBOUR_NODES for the measurement.
_WIDEN_BEFORE_JOINS = False


def _narrow_passenger_lanes(net_file: Path, min_width_m: float) -> dict[str, list[tuple[int, float]]]:
    """Normal-edge lanes open to passenger cars that are narrower than ``min_width_m``: edge -> (index, width)."""
    from .osm_access import _permission_set

    narrow: dict[str, list[tuple[int, float]]] = {}
    for element in _completed_elements(net_file.open("rb")):
        if element.tag != "edge" or element.get("function"):
            continue
        for lane in element.findall("lane"):
            attributes = lane.attrib if "allow" in lane.attrib or "disallow" in lane.attrib else element.attrib
            width = float(lane.get("width") or element.get("width") or 3.2)
            if width < min_width_m and "passenger" in _permission_set(attributes):
                narrow.setdefault(element.get("id"), []).append((int(lane.get("index", "0")), round(width, 3)))
    return narrow


def _write_lane_width_patch(path: Path, narrow: Mapping[str, Iterable[tuple[int, float]]]) -> None:
    edges = ET.Element("edges")
    for edge_id, lanes in sorted(narrow.items()):
        edge = ET.SubElement(edges, "edge", {"id": edge_id})
        for index, _ in lanes:
            ET.SubElement(edge, "lane", {"index": str(index), "width": f"{_MIN_PASSENGER_LANE_WIDTH_M:g}"})
    ET.indent(edges)
    path.write_bytes(ET.tostring(edges, encoding="utf-8", xml_declaration=True))


def _write_turn_patch(path: Path, deletions: Mapping[str, Iterable[Mapping[str, str]]],
                      restored: Mapping[str, Iterable[tuple[int, str, int]]] | None = None) -> None:
    """A connection file that states the connections of the edges whose dead lanes were restored
    (_dead_lane_repairs), without the turns in ``deletions`` (the turns a kept join would open against an OSM turn
    restriction).

    netconvert takes the stated connections of an edge as all of them. The forbidden turns of the other edges are
    not deleted here: a <delete> row does not hold at a joined junction, so they are taken out of the plain
    connections when the master is finished (_finish_master_on_plain).
    """
    restored = restored or {}
    connections = ET.Element("connections")
    banned = {(row["from"], row["to"]) for rows in deletions.values() for row in rows}
    for edge_id, rows in sorted(restored.items()):
        for from_lane, to_edge, to_lane in rows:
            if (edge_id, to_edge) not in banned:
                ET.SubElement(connections, "connection", {"from": edge_id, "to": to_edge, "fromLane": str(from_lane),
                                                          "toLane": str(to_lane)})
    ET.indent(connections)
    path.write_bytes(ET.tostring(connections, encoding="utf-8", xml_declaration=True))


def _dead_lane_repairs(net_file: Path, node_file: Path) -> dict[str, Any]:
    """Passenger lanes left without a connection at the junctions the node file signalises, and the connections
    that give them back.

    netconvert divides the lanes of an approach differently at a signalised node than at a priority node. Where the
    node file made an inner node of a signal centre signalised, an approach can lose a lane: at Pirnaischer Platz one
    of two left-turn lanes kept no connection, and every left-turning car queued in the other. The vehicle-road
    reference build of the same input (before the node file) still connects that lane. A lane is matched by its
    position among the vehicle lanes of its edge; an edge or target whose vehicle lane count differs from the
    reference is left alone. ``connections`` holds, per repaired edge, all its connections for the turn patch.
    """
    from .network.network_layers import VEHICLE_LAYER_CLASSES
    from .osm_access import _permission_set

    reference_con, reference_edg = (node_file.with_name(f"vehicle_reference.{kind}.xml") for kind in ("con", "edg"))
    signalised = {node.get("id") for node in ET.parse(node_file).getroot().findall("node")
                  if node.get("type") == "traffic_light"}
    if not signalised or not reference_con.is_file() or not reference_edg.is_file():
        return {"status": "not_applicable", "reason": "no_signalised_node_or_reference", "connections": {}}
    vehicle_classes = frozenset(VEHICLE_LAYER_CLASSES)
    lanes: dict[str, tuple[str, list[int], set[int]]] = {}  # edge: to node, vehicle lane indices, passenger lane indices
    links: dict[str, list[tuple[int, str, int]]] = {}
    for element in _completed_elements(net_file.open("rb")):
        if element.tag == "edge" and not element.get("function"):
            vehicle, passenger = [], set()
            for lane in element.findall("lane"):
                attributes = lane.attrib if "allow" in lane.attrib or "disallow" in lane.attrib else element.attrib
                classes = _permission_set(attributes)
                if classes & vehicle_classes:
                    vehicle.append(int(lane.get("index", "0")))
                if "passenger" in classes:
                    passenger.add(int(lane.get("index", "0")))
            lanes[element.get("id")] = (element.get("to"), sorted(vehicle), passenger)
        elif element.tag == "connection" and not element.get("from", ":").startswith(":") \
                and not element.get("to", ":").startswith(":"):
            links.setdefault(element.get("from"), []).append(
                (int(element.get("fromLane", "0")), element.get("to"), int(element.get("toLane", "0"))))
    reference_lanes = {edge.get("id"): int(edge.get("numLanes", "1")) for edge in ET.parse(reference_edg).getroot().findall("edge")}
    reference_links: dict[str, list[tuple[int, str, int]]] = {}
    for row in ET.parse(reference_con).getroot().findall("connection"):
        if row.get("to") and row.get("fromLane") is not None and row.get("toLane") is not None:
            reference_links.setdefault(row.get("from"), []).append((int(row.get("fromLane")), row.get("to"), int(row.get("toLane"))))
    connections: dict[str, list[tuple[int, str, int]]] = {}
    repaired, unmatched = [], []
    for edge_id, (node_id, vehicle, passenger) in sorted(lanes.items()):
        if node_id not in signalised or edge_id not in links:
            continue
        dead = sorted(passenger - {from_lane for from_lane, _, _ in links[edge_id]})
        if not dead:
            continue
        row = {"edge": edge_id, "junction": node_id, "dead_lanes": dead}
        if len(vehicle) != reference_lanes.get(edge_id):
            unmatched.append({**row, "reason": "vehicle_lane_count_differs_from_reference"})
            continue
        targets = {to_edge for from_lane, to_edge, _ in reference_links.get(edge_id, ()) if vehicle[from_lane] in dead}
        targets = {to_edge for to_edge in targets if to_edge in lanes and len(lanes[to_edge][1]) == reference_lanes.get(to_edge)}
        if not targets:
            unmatched.append({**row, "reason": "no_reference_connection_for_the_lane"})
            continue
        restored = [(vehicle[from_lane], to_edge, lanes[to_edge][1][to_lane])
                    for from_lane, to_edge, to_lane in reference_links[edge_id] if to_edge in targets]
        kept = [link for link in links[edge_id] if link[1] not in targets or link[0] not in vehicle]
        connections[edge_id] = sorted(set(kept + restored))
        repaired.append({**row, "targets": sorted(targets)})
    return {"status": "measured" if repaired else "no_effect", "edge_count": len(repaired),
            "dead_lane_count": sum(len(row["dead_lanes"]) for row in repaired), "edges": repaired[:_STOP_LINE_CENTRE_LIMIT],
            "unmatched_edge_count": len(unmatched), "unmatched_edges": unmatched[:_STOP_LINE_CENTRE_LIMIT],
            "connections": connections}


def _finish_master_on_plain(
    *, net_file: Path, plain_prefix: Path, edited_connections: Path, staged_net: Path, turns: Iterable[tuple[str, str]],
    netconvert_binary: str, options: Iterable[str], edge_patches: Iterable[Path] = (), cwd: Path | None = None,
    timeout_seconds: float = 600.0, command_runner: Callable[..., Any] = run_command,
    lane_join_nodes: Path | None = None, osm_file: Path | None = None, reference_connections: Path | None = None,
    ways_back: Collection[tuple[str, int, str, int]] = (),
) -> dict[str, Any]:
    """Compile the final master from the plain files of the last import, without the forbidden ``turns``.

    The plain connection file is copied without the rows that let passenger cars take those turns
    (plain_network.remove_passenger_turns) and compiled with the plain nodes, edges and types and with
    ``edge_patches`` (the lane widths: the plain export leaves widths set per lane out). The signal programs are
    not loaded: netconvert makes them for the connections that are left, as it did for the import. The net is
    compiled next to the master and replaces it only when the compile passes.

    With ``lane_join_nodes`` (the path of a node file to write) the compile also states the connections of the car
    lanes that cross, lead nowhere, end or begin in the import master, and the type and shape of the nodes concerned
    (lane_joins.lane_joins). They are read from the import master, never for a forbidden turn. ``ways_back`` are the
    links (from edge, lane, to edge, lane) of ways that a join took from cars. When netconvert does not compile the
    plain files with all these, the master is compiled without them and the report says so.

    ``drivable`` in the report names the turns the compile lost and the paths over several roads that no car can
    follow lane by lane although every turn is there (lane_joins.drivable_review).
    """
    from .lane_joins import (add_connection_rows, drivable_review, lane_joins, missing_connections, read_lane_net,
                             turns_against_osm, write_node_patch)
    from .plain_network import compile_plain, plain_files, remove_passenger_turns

    turns = sorted(set(turns))
    # netconvert runs in ``cwd``: every path it gets is absolute.
    net_file, plain_prefix, edited_connections, staged_net = (
        Path(path).resolve() for path in (net_file, plain_prefix, edited_connections, staged_net))
    edge_patches = [Path(path).resolve() for path in edge_patches]
    report: dict[str, Any] = {"status": "blocked", "forbidden_turn_count": len(turns),
                              "import_master_sha256": _file_sha256(net_file)}
    try:
        plain = plain_files(plain_prefix)
    except FileNotFoundError as error:
        return {**report, "reason": "plain_files_missing", "detail": str(error)}
    removal = remove_passenger_turns(plain["connections"], edited_connections, turns)

    def compile_with(node_patches: list[Path]) -> dict[str, Any]:
        return compile_plain(
            netconvert=netconvert_binary, net_file=staged_net, cwd=cwd, timeout_seconds=timeout_seconds,
            plain={**{kind: path for kind, path in plain.items() if kind != "signals"}, "connections": edited_connections},
            edge_patches=[path for path in edge_patches if path.is_file()], node_patches=node_patches,
            options=list(options), command_runner=command_runner)

    joins: dict[str, Any] = {"status": "not_run"}
    stated: list[dict[str, str]] = []
    replaced: list[dict[str, str]] = []
    nodes: list[dict[str, str]] = []
    if lane_join_nodes is not None:
        lane_join_nodes = Path(lane_join_nodes).resolve()
        joins = lane_joins(net_file, banned_turns=turns, osm_file=osm_file, reference_connections=reference_connections,
                           ways_back=ways_back)
        stated, nodes = joins.pop("connections"), joins.pop("nodes")
        replaced = joins.pop("removed_connections")
    if stated or nodes:
        add_connection_rows(edited_connections, stated, replaced)
        write_node_patch(lane_join_nodes, nodes)
        compiled = compile_with([lane_join_nodes] if nodes else [])
        if compiled["status"] == "pass":
            left = missing_connections(staged_net, stated)
            joins.update(node_file=str(lane_join_nodes), node_file_sha256=_file_sha256(lane_join_nodes),
                         connections_not_in_the_master=len(left), connections_not_in_the_master_rows=left[:_STOP_LINE_CENTRE_LIMIT])
        else:
            # The master must not be lost to a rule: compile it as it was imported.
            joins = {**joins, "status": "blocked", "reason": "netconvert_did_not_compile_the_lane_joins",
                     "stderr_tail": compiled["stderr_tail"]}
            removal = remove_passenger_turns(plain["connections"], edited_connections, turns)
            compiled = compile_with([])
    else:
        compiled = compile_with([])
    report.update(removed_row_count=removal["removed_row_count"], removed_turns=removal["removed_turns"][:_STOP_LINE_CENTRE_LIMIT],
                  turns_without_a_row=removal["turns_without_a_row"][:_STOP_LINE_CENTRE_LIMIT],
                  edited_connections=removal["output"], plain_inputs=compiled["inputs"], command=compiled["command"],
                  returncode=compiled["returncode"], lane_joins=joins)
    if compiled["status"] != "pass":
        return {**report, "reason": compiled["reason"], "stderr_tail": compiled["stderr_tail"]}
    finished = read_lane_net(staged_net)
    report["drivable"] = drivable_review(read_lane_net(net_file), finished, turns,
                                         () if osm_file is None else turns_against_osm(finished, osm_file))
    os.replace(staged_net, net_file)
    return {**report, "status": "pass", "master_sha256": _file_sha256(net_file)}


# Whether pedestrian-crossing signals (_is_crossing_signal) leave the clusters of netconvert's own junction join.
# Its join runs on an import that keeps two-neighbour signal nodes, so a crossing signal 5-20 m up an arm ties the
# arm into the junction. In the human-reference exam (Hamburg TAVF) seven joins of 11-32 m held such crossings, which
# the people kept as junctions of their own, and netconvert's osmWebWizard recipe had no junction at those nodes.
# Off: the people who cleaned TUM Ingolstadt joined such crossings into their junctions; with this on (and a 30 m
# span limit) the city build lost 27 of its human joins, most of them holding crossing-tagged nodes. The two
# references disagree, and Ingolstadt (912 joins) is the larger one. Stop-line signals stay in the clusters either
# way (see split_junctions.split_junction_groups).
_GEOMETRY_JOIN_DROP_CROSSING_SIGNALS = False


def _without_crossing_signals(groups: list[list[str]], osm_file: Path) -> tuple[list[list[str]], dict[str, Any]]:
    """The clusters without their crossing-signal nodes, each cut where its OSM ways pass such a node.

    Two members stay linked when an OSM highway way runs between them without passing a crossing signal of the
    cluster; the linked parts with two or more members are the new clusters.
    """
    from .road.road_scope import HIGHWAY_CLASS_PRESETS

    member_of = {node_id: index for index, nodes in enumerate(groups) for node_id in nodes}
    tags: dict[str, dict[str, str]] = {}
    ways: list[list[str]] = []
    vehicle_neighbours: dict[str, set[str]] = {node_id: set() for node_id in member_of}
    for element in _completed_elements(_open_xml(osm_file, "rt")):
        if element.tag == "node" and element.get("id") in member_of:
            tags[element.get("id")] = {tag.get("k"): tag.get("v") for tag in element.findall("tag")}
        elif element.tag == "way":
            highway = next((tag.get("v") for tag in element.findall("tag") if tag.get("k") == "highway"), None)
            if highway is None:
                continue
            refs = [nd.get("ref") for nd in element.findall("nd")]
            if any(ref in member_of for ref in refs):
                ways.append(refs)
                if highway in HIGHWAY_CLASS_PRESETS["full_vehicle"]:
                    for index, ref in enumerate(refs):
                        if ref in member_of:
                            vehicle_neighbours[ref].update(refs[max(index - 1, 0):index] + refs[index + 1:index + 2])

    def signal(node_tags: Mapping[str, str]) -> bool:
        return (node_tags.get("highway") == "traffic_signals" or "traffic_signals" in node_tags
                or "traffic_signals" in _tag_values(node_tags, "crossing") or node_tags.get("crossing:signals") == "yes")

    crossing = {node_id for node_id, node_tags in tags.items()
                if signal(node_tags) and _is_crossing_signal(node_tags, len(vehicle_neighbours[node_id] - {node_id}))}
    if not crossing:
        return groups, {"status": "no_effect", "crossing_signal_node_count": 0}
    parent = {node_id: node_id for node_id in member_of if node_id not in crossing}

    def find(node_id: str) -> str:
        while parent[node_id] != node_id:
            parent[node_id] = parent[parent[node_id]]
            node_id = parent[node_id]
        return node_id

    for refs in ways:
        last: dict[int, str | None] = {}
        for ref in refs:
            index = member_of.get(ref)
            if index is None:
                continue
            if ref in crossing:
                last[index] = None
                continue
            previous = last.get(index)
            if previous is not None:
                parent[find(previous)] = find(ref)
            last[index] = ref
    parts: dict[str, list[str]] = {}
    for node_id in parent:
        parts.setdefault(find(node_id), []).append(node_id)
    touched = {member_of[node_id] for node_id in crossing}
    kept = [nodes for index, nodes in enumerate(groups) if index not in touched]
    kept += [sorted(nodes) for nodes in parts.values() if len(nodes) > 1 and member_of[nodes[0]] in touched]
    return sorted(kept), {"status": "measured", "crossing_signal_node_count": len(crossing),
                          "clusters_with_crossing_signals": len(touched), "cluster_count_after": len(kept)}


def _geometry_join_groups(
    *, filtered_osm: Path, root: Path, work_dir: Path, distance_m: float, input_options: list[str],
    netconvert_binary: str, command_runner: Callable[..., Any], timeout_seconds: float,
    master_plain_prefix: Path | None = None, access_distance_m: float | None = None,
) -> dict[str, Any]:
    """The node clusters netconvert's own junction join finds in the master's input.

    A build of the same input with --junctions.join writes plain nodes only; the ids of its joined nodes name their
    members (--max-join-ids keeps them whole). The groups go through the settle loop like the split-junction
    groups, so each is checked against the turn restrictions, the cycle limit and the series traps and is named in
    the node file. netconvert leaves out the clusters it finds too complex; this run takes that over.

    With ``access_distance_m`` and the plain files of the master before any join (``master_plain_prefix``), the
    pairs of split_junctions.access_junction_pairs are added: service-road junctions next to a junction on a public
    road, which netconvert's join prunes because cars cannot reach them.
    """
    from .split_junctions import access_junction_pairs, cluster_groups

    work_dir.mkdir(parents=True, exist_ok=True)
    prefix = work_dir / "geometry_joins"
    command = [netconvert_binary, "--osm-files", _relative_to_root(filtered_osm, root),
               "--plain-output-prefix", _relative_to_root(prefix, root), *input_options, "--no-internal-links",
               "--junctions.join", "--junctions.join-dist", f"{distance_m:g}", "--max-join-ids", "100000"]
    result = _result_to_dict(command_runner(command, cwd=root, timeout_seconds=timeout_seconds))
    report: dict[str, Any] = {"distance_m": distance_m, "command": command, "returncode": result.get("returncode")}
    plain_nodes = Path(f"{prefix}.nod.xml")
    try:
        if result.get("status") != "pass" or not plain_nodes.is_file():
            raise ET.ParseError("no plain node output")
        groups = cluster_groups(element.get("id") or "" for element in _completed_elements(plain_nodes.open("rb"))
                                if element.tag == "node")
    except ET.ParseError:
        return {**report, "status": "blocked", "reason": "geometry_join_build_failed", "groups": []}
    report.update(group_count=len(groups), plain_node_file=str(plain_nodes.resolve()),
                  plain_node_file_sha256=_file_sha256(plain_nodes))
    if _GEOMETRY_JOIN_DROP_CROSSING_SIGNALS and groups:
        try:
            groups, crossing_report = _without_crossing_signals(groups, filtered_osm)
        except (OSError, ET.ParseError, EOFError):
            crossing_report = {"status": "blocked", "reason": "filtered_osm_unreadable"}
        report["crossing_signals"] = crossing_report
    if access_distance_m is not None and master_plain_prefix is not None:
        master_nodes, master_edges = (Path(f"{master_plain_prefix}.{kind}.xml") for kind in ("nod", "edg"))
        try:
            pairs = access_junction_pairs(master_nodes, master_edges, distance_m=access_distance_m)
        except (OSError, ET.ParseError, ValueError):
            pairs = None
        report["access_pairs"] = ({"status": "blocked", "reason": "master_plain_files_unreadable"} if pairs is None else {
            "status": "measured" if pairs else "no_effect", "distance_m": access_distance_m, "pair_count": len(pairs),
            "node_file_sha256": _file_sha256(master_nodes), "edge_file_sha256": _file_sha256(master_edges)})
        groups = groups + (pairs or [])
    return {**report, "status": "measured" if groups else "no_effect", "groups": groups}


def _pocket_joins(joined_view: Any, fresh: list[list[str]], geometry_groups: list[list[str]], blocked: set[str],
                  grown_before: set[str], exits: Collection[str] = ()) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """The joins of a round that left a U-turn pocket (split_junctions.POCKET_EDGE_M) in ``joined_view``.

    Returns the joins that take their pocket nodes in, by cluster id with their new nodes, and the joins to drop,
    by cluster id with their pocket nodes. A pocket node is taken in when one of netconvert's own clusters
    (``geometry_groups``) that shares a node with the join holds it, it is in no join and not ``blocked``, and the
    join did not grow before (``grown_before``). An end of the network (``exits``) is no pocket."""
    from . import split_junctions

    grown: dict[str, list[str]] = {}
    pocketed: dict[str, list[str]] = {}
    if split_junctions.POCKET_EDGE_M is None:
        return grown, pocketed
    joined = {node_id for nodes in fresh for node_id in nodes}
    for nodes in fresh:
        cluster = split_junctions.cluster_id(nodes)
        if cluster not in joined_view.junctions:
            continue
        pockets = split_junctions.pocket_nodes(joined_view, cluster, split_junctions.POCKET_EDGE_M) - set(exits)
        if not pockets:
            continue
        held = {node_id for group in geometry_groups if set(group) & set(nodes) for node_id in group}
        if cluster not in grown_before and pockets <= held and not pockets & (joined | blocked):
            grown[cluster] = sorted({*nodes, *pockets})
        else:
            pocketed[cluster] = sorted(pockets)
    return grown, pocketed


def _forks_put_back(fresh: list[list[str]], long_cycles: Collection[str],
                    forks: Collection[dict[str, Any]]) -> dict[str, list[str]]:
    """The joins of a round whose program is over the cycle limit since a road parts before them
    (split_junctions.leave_forks_out), by cluster id with all nodes they then have.

    Two branches to one junction are one approach more, and netconvert gives each a stage of its own. Where the road parts
    in the junction there is one, so such a fork goes back first, and the others when that is not enough. A slip road is
    no approach to the lights and stays out.
    """
    from . import split_junctions

    wider = {}
    for nodes in fresh:
        cluster = split_junctions.cluster_id(nodes)
        out = [fork for fork in forks if fork["join"] == cluster and not fork["reason"]
               and "slip_road_m" not in fork] if cluster in long_cycles else []
        back = [fork for fork in out if len(fork["lights"].keys() & set(nodes)) > 1] or out
        if back:
            wider[cluster] = sorted({*nodes, *(node for fork in back for node in fork["nodes"])})
            for fork in back:
                fork["reason"] = split_junctions.FORK_COSTS_A_STAGE
            for fork in out:
                fork["join"] = split_junctions.cluster_id(wider[cluster])
    return wider


def _settle_master_signals(
    signal_grouping: dict[str, Any], result: dict[str, Any], *, net_file: Path, osm_file: Path,
    regroup: Callable[..., dict[str, Any]], rebuild: Callable[[], dict[str, Any]],
    lane_width_patch: Path | None = None, turn_patch: Path | None = None,
    finish: Callable[..., dict[str, Any]] | None = None,
    geometry_groups: Callable[[], dict[str, Any]] | None = None, exits: Collection[str] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Check the master against its signal node file and rebuild it while the check finds something to change.

    The vehicle-road build cannot show the green groups that paths and crossings add, nor the programs of crossing
    signals, so each master is streamed: a centre program above the cycle limit gets the long-cycle fallback and a
    series trap the demotion of _series_demotions. Once no centre is long, the passenger lanes narrower than
    _MIN_PASSENGER_LANE_WIDTH_M are widened through ``lane_width_patch``, an edge file the master loads; wider lanes
    grow the junction polygons (with _WIDEN_BEFORE_JOINS off, the widening waits for the joins). Then the split
    junctions of the master (split_junctions.split_junction_groups) are joined, in up to _JOIN_ROUNDS rounds of
    groups that touch no earlier join; ``geometry_groups`` adds the clusters of netconvert's own junction join
    (_geometry_join_groups) to the first round, and a join of that round that holds a whole stop-line centre takes in
    the signals the centre took over from its own signal group. A cluster often holds a split-junction group, so the
    nodes of a join dropped in that round are not left out: one more round, once no new series trap turns up, joins
    the split-junction groups among them. A join that only opens turns an OSM restriction forbids is kept, and those
    turns are taken out when the master is finished. A join that loses a mandatory turn, gets a program over the
    cycle limit, makes a junction of more links than SUMO loads (JUNCTION_LINK_LIMIT) or leaves its controller in a
    series trap that no demotion resolves is dropped, and its nodes are left out of the next round. When the joins are settled, the lanes that lost their connections get them back
    (_dead_lane_repairs) through ``turn_patch``, a connection file the master loads. The master is rebuilt with
    the new files at most _SIGNAL_REBUILD_ROUNDS times; what the last check still finds stays in the report.

    ``finish`` then compiles the final master from the plain files of the last import, without the forbidden turns
    it is given (_finish_master_on_plain). netconvert drops the pending turn deletions of an edge, OSM restrictions
    included, when a join replaces the edge's node, so a <delete> row cannot keep a restriction at a joined
    junction; a missing row in the plain connections can. The finished master is checked against the restrictions
    once more. Without ``finish`` a join that changes a restriction is dropped.

    A join that takes a way from cars which nobody forbids (split_junctions.lost_ways) stays as well: ``finish`` gets
    the links that led there before the join. ``lost_way_joins`` in the report names these ways,
    ``remaining_lost_ways`` those that no car lane of the road has in the finished master.

    The place where a road parts, or gets more lanes, before its stop lines is left out of its join
    (split_junctions.leave_forks_out): ``forks_left_out`` in the report, and ``forks_kept_in`` with the reason. One goes
    back when the program of the join would be over the cycle limit. ``slip_roads_left_out`` and ``slip_roads_kept_in``
    name the free slip roads, whose two ends go out together.

    ``exits`` are the nodes outside the box where a road leaves the network. They are part of no join: a junction near
    the border would swallow the last piece of the road, and nobody could leave there.
    """
    from .split_junctions import (FORK_COSTS_A_STAGE, JUNCTION_LINK_LIMIT, LostWays, cluster_id, leave_forks_out,
                                  lost_ways, merge_with_earlier_joins, osm_turn_restrictions, read_net,
                                  restriction_changes, split_junction_groups)

    rounds: list[dict[str, Any]] = []
    traps_seen: dict[tuple[str, ...], dict[str, Any]] = {}
    long_seen: set[str] = set()
    joins: list[list[str]] = []
    fresh: list[list[str]] = []
    join_state, base_view, restrictions, excluded = "pending", None, [], set()
    joining: dict[str, Any] = {"status": "not_run", "rounds": []}
    deletions: dict[str, list[dict[str, str]]] = {}
    dropped_joins: set[str] = set()
    lane_repair: dict[str, Any] = {"status": "not_run"}
    restored: dict[str, list[tuple[int, str, int]]] = {}
    widening: dict[str, Any] = {"status": "not_run" if lane_width_patch is not None else "not_applicable"}
    guarded: list[tuple[Any, list[list[str]]]] = []  # the net before a join round and the joins of that round
    geometry_found: list[list[str]] = []
    dropped_groups: set[frozenset[str]] = set()
    pocket_grown: set[str] = set()
    first_view: Any = None  # the net before any join: merged joins are checked against it
    lost: LostWays = {}
    forks: dict[str, dict[str, Any]] = {}  # the nodes where a road only parts before its stop lines
    merged_from: dict[str, tuple[list[list[str]], dict[str, list[dict[str, str]]]]] = {}

    def drop(clusters: set[str]) -> None:
        """Take the joins named ``clusters`` out; their nodes stay joinable while the round after the geometry
        clusters is still to come. A join merged from earlier joins falls back to those."""
        nonlocal joins, excluded
        gone = [nodes for nodes in joins if cluster_id(nodes) in clusters]
        for cluster in clusters & set(merged_from):
            parts, turns = merged_from.pop(cluster)
            joins += parts
            deletions.update(turns)
        dropped_groups.update(frozenset(nodes) for nodes in gone)
        if not (geometry_found and len(joining["rounds"]) == 1):
            excluded |= {node_id for nodes in gone for node_id in nodes}
        joins = [nodes for nodes in joins if cluster_id(nodes) not in clusters]

    def widen() -> bool:
        nonlocal widening
        narrow = _narrow_passenger_lanes(net_file, _MIN_PASSENGER_LANE_WIDTH_M)
        _write_lane_width_patch(lane_width_patch, narrow)
        widening = {"status": "measured" if narrow else "no_effect", "min_width_m": _MIN_PASSENGER_LANE_WIDTH_M,
                    "edge_count": len(narrow), "lane_count": sum(len(lanes) for lanes in narrow.values()),
                    "narrowest_m": min((width for lanes in narrow.values() for _, width in lanes), default=None),
                    "patch_file": str(lane_width_patch.resolve()), "patch_sha256": _file_sha256(lane_width_patch)}
        return bool(narrow)
    while result.get("status") == "pass" and net_file.is_file():
        check = _signal_node_file_master_check(Path(signal_grouping["node_file"]), net_file)
        traps = check.pop("series_traps")
        traps_file = Path(signal_grouping["node_file"]).with_name(f"master_series_traps_round{len(rounds) + 1}.json")
        write_json_atomic(traps_file, {"net_file": str(net_file.resolve()), "traps": traps})
        new_traps = {key: row for row in traps if (key := tuple(row[name] for name in (
            "upstream_node", "downstream_node", "upstream_lane", "downstream_lane"))) not in traps_seen}
        # A long group comes back after it lost its crossings when it is still long, so it bypasses long_seen.
        long = sorted((set(check["long_centre_cycles"]) - long_seen) | set(check.get("long_group_cycles", ())))
        changed = False
        grown: dict[str, list[str]] = {}
        pocketed: dict[str, list[str]] = {}
        if join_state == "guard":
            joined_view = read_net(net_file)
            grown, pocketed = _pocket_joins(joined_view, fresh, geometry_found, excluded, pocket_grown, exits)
            if grown:
                # The grown joins are built and guarded again before the round counts as settled.
                joining.setdefault("pocket_joins", {}).update(
                    {cluster_id(grown[cluster]): sorted(set(grown[cluster]) - set(nodes))
                     for nodes in fresh if (cluster := cluster_id(nodes)) in grown})
                pocket_grown.update(cluster_id(nodes) for nodes in grown.values())
            # So are the joins whose lights cannot do with a road that parts before them.
            grown.update(_forks_put_back(fresh, check["long_joined_cycles"], forks.values()))
            joins = [grown.get(cluster_id(nodes), nodes) for nodes in joins]
            fresh = [grown.get(cluster_id(nodes), nodes) for nodes in fresh]
            changed = bool(grown)
        if join_state == "guard" and not grown:
            changes = restriction_changes(base_view, joined_view, fresh, restrictions)
            lost.update(lost_ways(base_view, joined_view, fresh, restrictions, osm_file))
            oversized = {cluster: count for cluster in map(cluster_id, fresh)
                         if (count := joined_view.link_counts.get(cluster, 0)) > JUNCTION_LINK_LIMIT}
            by_cluster: dict[str, list[dict[str, Any]]] = {}
            for row in changes:
                by_cluster.setdefault(cluster_id(row["group"]), []).append(row)
            dropped = {*check["long_joined_cycles"], *oversized, *pocketed}
            if pocketed:
                joining.setdefault("pocket_dropped_joins", {}).update(pocketed)
            for cluster, rows in sorted(by_cluster.items()):
                # A forbidden turn the join opens is taken out again by the finished master; a mandatory turn it
                # loses cannot be stated on the joined junction and is reported.
                # A row without links cannot be put right on the joined junction, whether it lost a mandatory turn
                # only or opened a forbidden one as well (restriction_changes gives no links then).
                settled = all((row.get("links") and finish is not None)
                              or (_JOIN_OVER_LOST_RESTRICTIONS and not row.get("links")) for row in rows)
                if cluster not in dropped and settled:
                    turns = [{"restriction": row["id"], "from": start, "to": end}
                             for row in rows for start, end in row["links"]]
                    if turns:
                        deletions[cluster] = turns
                else:
                    dropped.add(cluster)
            for cluster in dropped:
                deletions.pop(cluster, None)
            dropped_joins |= dropped
            current = joining["rounds"][-1]
            current.update(restriction_change_count=len(changes), restriction_changes=changes[:_STOP_LINE_CENTRE_LIMIT],
                           long_joined_cycles=check["long_joined_cycles"], oversized_joins=oversized,
                           dropped_joins=sorted(dropped))
            joining.update(
                restriction_change_count=sum(row.get("restriction_change_count", 0) for row in joining["rounds"]),
                restriction_changes=[change for row in joining["rounds"]
                                     for change in row.get("restriction_changes", ())][:_STOP_LINE_CENTRE_LIMIT],
                long_joined_cycles=check["long_joined_cycles"], dropped_joins=sorted(dropped_joins),
                oversized_joins={cluster: count for row in joining["rounds"]
                                 for cluster, count in row.get("oversized_joins", {}).items()},
                deleted_turn_count=sum(len(rows) for rows in deletions.values()),
                deleted_turns=dict(sorted(deletions.items())))
            if dropped:
                drop(dropped)
                fresh = [nodes for nodes in fresh if cluster_id(nodes) not in dropped]
            changed = bool(dropped)
            guarded.append((base_view, [list(nodes) for nodes in fresh]))
            join_state = "pending" if len(joining["rounds"]) < _JOIN_ROUNDS + bool(geometry_found) else "done"
            base_view = None
        quiet = not (new_traps or long or changed)
        widened = False
        if (lane_width_patch is not None and widening["status"] == "not_run" and quiet
                and (_WIDEN_BEFORE_JOINS or join_state == "done")):
            widened = widen()
        # A master without narrow lanes needs no rebuild for the widening: its joins are found in the same round.
        # A round after the first waits until no new series trap turns up, so that it sees every dropped join.
        if (not widened and join_state == "pending" and (widening["status"] != "not_run" or not _WIDEN_BEFORE_JOINS)
                and not (long or changed) and not (joining["rounds"] and new_traps)):
            base_view = read_net(net_file)
            if geometry_groups is not None and "geometry_joins" not in joining:
                geometry = geometry_groups()
                geometry_found = geometry.pop("groups", [])
                joining["geometry_joins"] = geometry
            # The signals of a centre are taken in once, like the geometry clusters: when the guard drops the wider
            # join, the next round finds the junction without them.
            found = split_junction_groups(
                base_view, excluded=excluded, exits=exits, geometry_groups=() if joining["rounds"] else geometry_found,
                centre_signals={} if joining["rounds"] else signal_grouping.get("centre_group_signals", {}))
            first_view = first_view or base_view
            # Groups that touch an earlier join would need that join's restrictions checked again; they wait. A
            # group that was dropped as it is does not come back.
            fresh = [row["nodes"] for row in found["groups"]
                     if not any(node_id.startswith("cluster_") for node_id in row["nodes"])
                     and frozenset(row["nodes"]) not in dropped_groups]
            wholes, parts = [], {}
            if _MERGE_LATER_JOINS and joining["rounds"]:
                joins, wholes, parts = merge_with_earlier_joins(
                    [row["nodes"] for row in found["groups"]], joins, dropped_groups)
            earlier_joins = [parts[cluster_id(whole)] for whole in wholes]
            forks.update((fork["node"], fork) for fork in leave_forks_out(
                first_view, [*fresh, *wholes], joins, osm_file,
                stay={node for node, fork in forks.items() if fork["reason"] == FORK_COSTS_A_STAGE},
                gone={node for fork in forks.values() if "slip_road_m" in fork and not fork["reason"] for node in fork["nodes"]}))
            fresh = [nodes for nodes in fresh if len(nodes) > 1]
            merged_count = 0
            for whole, earlier in zip(wholes, earlier_joins):
                if len(whole) < 2 or [sorted(whole)] == [sorted(nodes) for nodes in earlier]:
                    joins += earlier  # only the place where a road parts would have come to this join
                    continue
                merged_from[cluster_id(whole)] = (earlier, {cluster: deletions.pop(cluster)
                                                            for cluster in map(cluster_id, earlier)
                                                            if cluster in deletions})
                fresh.append(whole)
                merged_count += 1
                base_view = first_view
            measured = {"edge_m": found["edge_m"], "controller_edge_m": found["controller_edge_m"],
                        "span_m": found["span_m"], "linker_edge_count": found["linker_edge_count"],
                        "controller_linker_edge_count": found["controller_linker_edge_count"],
                        "median_linker_edge_count": found.get("median_linker_edge_count", 0),
                        "road_linker_edge_count": found.get("road_linker_edge_count", 0),
                        "geometry_group_count": found.get("geometry_group_count", 0),
                        "geometry_groups_not_in_net": found.get("geometry_groups_not_in_net", 0),
                        "centre_signal_node_count": sum(len(row.get("centre_signal_nodes", ())) for row in found["groups"]),
                        "centre_signals_left_out": found.get("centre_signals_left_out", []),
                        "skipped_groups": found["skipped"][:_STOP_LINE_CENTRE_LIMIT],
                        "skipped_group_count": len(found["skipped"])}
            joining["rounds"].append({**measured, "new_join_count": len(fresh),
                                      "merged_with_earlier_joins": merged_count,
                                      "waiting_group_count": len(found["groups"]) - len(fresh)})
            if len(joining["rounds"]) == 1:
                joining.update(measured)
            if fresh:
                joins += fresh
                restrictions = restrictions or osm_turn_restrictions(osm_file)
                join_state, changed = "guard", True
            else:
                join_state, base_view = "done", None
                if lane_width_patch is not None and widening["status"] == "not_run" and quiet:
                    widened = widen()
        repaired = False
        if turn_patch is not None and join_state == "done" and quiet and not changed:
            if lane_repair["status"] == "not_run":
                lane_repair = _dead_lane_repairs(net_file, Path(signal_grouping["node_file"]))
                restored = lane_repair.pop("connections")
                if restored:
                    _write_turn_patch(turn_patch, deletions, restored)
                    lane_repair.update(turn_patch_file=str(turn_patch.resolve()), turn_patch_sha256=_file_sha256(turn_patch))
                    repaired = True
            elif lane_repair["status"] == "measured" and "remaining_dead_lane_count" not in lane_repair:
                # The master after the repair: what the stated connections did not bring back.
                after = _dead_lane_repairs(net_file, Path(signal_grouping["node_file"]))
                lane_repair["remaining_dead_lane_count"] = after.get("dead_lane_count", 0)
        joining.update(status="measured" if joins else "no_effect" if joining["rounds"] else "not_run",
                       join_count=len(joins), joined_node_count=sum(len(nodes) for nodes in joins))
        rounds.append({"round": len(rounds) + 1, "node_file_sha256": signal_grouping["node_file_sha256"], **check,
                       "new_series_trap_count": len(new_traps), "series_traps_file": str(traps_file.resolve())})
        if not (new_traps or long or changed or widened or repaired) or len(rounds) > _SIGNAL_REBUILD_ROUNDS:
            break
        traps_seen.update(new_traps)
        long_seen.update(long)
        def regrouped_with(joins: list[list[str]]) -> dict[str, Any]:
            return regroup(split_clusters=signal_grouping.get("split_clusters", ()),
                           dropped_nodes=signal_grouping.get("dropped_nodes", ()), long_centres=long,
                           series_traps=list(traps_seen.values()), joins=joins,
                           dissolved_groups=signal_grouping.get("dissolved_long_groups", ()),
                           stripped_groups=signal_grouping.get("crossing_stripped_groups", ()))

        regrouped = regrouped_with(joins)
        # A joined junction gets a controller of its own. Where no demotion frees that controller from a series
        # trap, the join goes and its nodes keep the controllers they had.
        trapped = {cluster_id(nodes) for nodes in joins} & set(
            (regrouped.get("stop_line_centres") or {}).get("unresolved_series_trap_controllers", ()))
        if _KEEP_SERIES_TRAPPED_JOINS:
            trapped = set()
        if trapped and regrouped.get("status") != "blocked":
            drop(trapped)
            dropped_joins |= trapped
            for cluster in trapped:
                deletions.pop(cluster, None)
            traps_seen = {key: row for key, row in traps_seen.items()
                          if not {row.get("upstream_tl"), row.get("downstream_tl")} & trapped}
            if turn_patch is not None:
                _write_turn_patch(turn_patch, deletions, restored)
                joining.update(turn_patch_file=str(turn_patch.resolve()), turn_patch_sha256=_file_sha256(turn_patch))
            joining.update(join_count=len(joins), dropped_joins=sorted(dropped_joins),
                           series_trap_joins=sorted({*joining.get("series_trap_joins", ()), *trapped}),
                           deleted_turn_count=sum(len(rows) for rows in deletions.values()),
                           deleted_turns=dict(sorted(deletions.items())))
            regrouped = regrouped_with(joins)
        if regrouped.get("status") == "blocked":
            break
        signal_grouping = regrouped
        result = rebuild()
    joined = {node: cluster_id(nodes) for nodes in joins for node in nodes}
    for fork in forks.values():
        fork["join"] = next((joined[node] for node in (fork["node"], *fork["lights"]) if node in joined), "")
        if not fork["reason"] and fork["node"] in joined:
            fork["reason"] = "only the junction leads to it"  # _pocket_joins took it in
    for name, slip in (("forks", False), ("slip_roads", True)):
        found = [fork for fork in forks.values() if ("slip_road_m" in fork) == slip]
        joining.update({f"{name}_left_out": [fork for fork in found if not fork["reason"]],
                        f"{name}_kept_in": [fork for fork in found if fork["reason"]]})
    final = rounds[-1] if rounds else {"status": "blocked", "reason": "master_build_failed"}
    finishing: dict[str, Any] = {"status": "not_applicable"}
    if finish is not None and rounds and result.get("status") == "pass" and net_file.is_file():
        turns = sorted({(row["from"], row["to"]) for rows in deletions.values() for row in rows})
        kept = {cluster_id(nodes) for nodes in joins}
        lost = {cluster: ways for cluster, ways in sorted(lost.items()) if cluster in kept}
        links = [(start, lane, end, to) for ways in lost.values() for (start, end), lanes in ways.items()
                 for lane, to in sorted(lanes)]
        finishing = finish(turns, links) if links else finish(turns)
        joining.update(lost_way_joins={cluster: sorted(map(list, ways)) for cluster, ways in lost.items()})
        if finishing.get("status") == "pass":
            finished_view = read_net(net_file)
            left = [change for before, groups in guarded for change in restriction_changes(
                before, finished_view, [nodes for nodes in groups if cluster_id(nodes) in kept], restrictions)]
            missing = [[start, end] for ways in lost.values() for start, end in ways
                       if end not in finished_view.passenger_links.get(start, ())]
            checked = _signal_node_file_master_check(Path(signal_grouping["node_file"]), net_file)
            checked.pop("series_traps")
            finishing.update(remaining_restriction_change_count=len(left), remaining_lost_ways=sorted(missing),
                             remaining_restriction_changes=left[:_STOP_LINE_CENTRE_LIMIT])
            final = {**checked, "checked_net": "plain_compile"}
        elif deletions or finishing.get("reason") != "plain_files_missing":
            # The import master still has the forbidden turns, or the compile itself failed: it must not pass.
            result = {**result, "status": "fail", "returncode": finishing.get("returncode"),
                      "error": "The master could not be compiled from its plain files."}
    return {**signal_grouping, "master_rebuild_count": max(len(rounds) - 1, 0), "master_rounds": rounds,
            "master_check": final, "split_junction_joins": joining, "lane_widening": widening,
            "lane_repair": lane_repair, "plain_finish": finishing}, result


def _normalized_netconvert_profile(profile: str | None) -> str:
    normalized = (profile or "vehicle_core").strip().lower().replace("-", "_")
    if normalized in {"", "default", "vehicle"}:
        return "vehicle_core"
    return normalized


def _traffic_side_options(traffic_side: str) -> tuple[str, list[str]]:
    normalized = traffic_side.strip().lower().replace("_", "-")
    if normalized in {"right", "right-hand", "rht"}:
        return "right", []
    if normalized in {"left", "left-hand", "lht"}:
        return "left", ["--lefthand"]
    raise ValueError("traffic_side must be explicitly 'right' or 'left'")


def build_osm_network(
    *,
    bbox: str,
    geo_boundary: str | None = None,
    tls_join_distance_m: float = 35.0,
    output_dir: Path,
    prefix: str = "sumo_osm_network",
    source_osm_path: Path | None = None,
    allowed_highways: set[str] | None = None,
    historical_date: str | None = None,
    overpass_url: str = "https://overpass-api.de/api/interpreter",
    user_agent: str = "ASTRA local OSM builder",
    timeout_seconds: float = 240.0,
    max_tile_area_km2: float = 2500.0,
    max_retries: int = OVERPASS_RETRIES,
    retry_pause_seconds: float = OVERPASS_FIRST_PAUSE_S,
    command_runner: Callable[..., Any] = run_command,
    download_func: Callable[..., bytes] = download_osm,
    netconvert_profile: str | None = "vehicle_core",
    multimodal_modes: str | Iterable[str] | None = None,
    output_precision: int | None = None,
    allowed_way_ids: set[str] | None = None,
    forced_way_ids: set[str] | None = None,
    include_railway: bool = False,
    allowed_railways: set[str] | None = None,
    netconvert_binary: str = "netconvert",
    clip_source_ways_to_bbox: bool = True,
    sumo_home: Path | None = None,
    traffic_side: str = "right",
    lane_evidence_file: Path | None = None,
) -> dict[str, Any]:
    """Build from selected source ways, preserving every selected way's geometry.

    The legacy clip_source_ways_to_bbox option selects whole intersecting ways;
    it does not geometrically clip them at the rectangle boundary.
    multimodal_modes (bicycle, pedestrian; default both) selects the lane options
    of netconvert_profile="multimodal" and is rejected by every other profile.
    lane_evidence_file holds lanes that were seen on the road where the map has others (osm_lane_evidence).
    """
    crash_retries: list[dict[str, Any]] = []
    command_runner = _retrying_crashed_commands(command_runner, crash_retries)
    try:
        if output_precision is not None and (isinstance(output_precision, bool)
                or not isinstance(output_precision, int) or output_precision < 0):
            raise ValueError("output_precision must be a non-negative integer.")
        parsed_bbox = parse_bbox(bbox)
        parsed_geo_boundary = parse_geo_boundary(geo_boundary)
        if not math.isfinite(tls_join_distance_m) or tls_join_distance_m < 0:
            raise ValueError("tls_join_distance_m must be finite and non-negative")
        query = build_overpass_query(
            parsed_bbox,
            timeout=int(timeout_seconds),
            historical_date=historical_date,
            include_railway=include_railway,
        )
        profile_options = _netconvert_profile_options(netconvert_profile, multimodal_modes)
        normalized_profile = _normalized_netconvert_profile(netconvert_profile)
        resolved_multimodal_modes = _multimodal_modes(normalized_profile, multimodal_modes)
        normalized_traffic_side, traffic_side_options = _traffic_side_options(
            traffic_side
        )
    except ValueError as exc:
        return _failure(str(exc))

    allowed = allowed_highways if allowed_highways is not None else DEFAULT_ALLOWED_HIGHWAYS
    root = output_dir
    osm_dir = root / "osm"
    sumo_dir = root / "sumo"
    logs_dir = root / "logs"
    raw_osm = osm_dir / f"{prefix}_bbox.osm.xml.gz"
    filtered_osm = osm_dir / f"{prefix}_filtered.osm.xml.gz"
    net_file = sumo_dir / f"{prefix}.net.xml"
    query_file = logs_dir / f"{prefix}_overpass_query.ql"
    command_record = logs_dir / f"{prefix}_commands.txt"
    netconvert_log = logs_dir / f"{prefix}_netconvert.log"
    build_manifest_file = logs_dir / f"{prefix}_build_manifest.json"
    root.mkdir(parents=True, exist_ok=True)
    sumo_dir.mkdir(parents=True, exist_ok=True)
    _write_text(query_file, query)
    overpass_report: dict[str, Any] | None = None

    try:
        if source_osm_path is None:
            payload, overpass_report = robust_download_osm(
                parsed_bbox,
                timeout_seconds=timeout_seconds,
                historical_date=historical_date,
                overpass_url=overpass_url,
                user_agent=user_agent,
                max_tile_area_km2=max_tile_area_km2,
                max_retries=max_retries,
                retry_pause_seconds=retry_pause_seconds,
                download_func=download_func,
                include_railway=include_railway,
            )
            _write_payload(raw_osm, payload)
            source_osm = raw_osm
        else:
            source_osm = Path(source_osm_path)
            if not source_osm.exists():
                return _failure(
                    f"source OSM file not found: {source_osm}",
                    artifacts={"query_file": str(query_file)},
                )
            if source_osm.resolve() == filtered_osm.resolve():
                return _failure(
                    f"the build would write its filtered extract over the source OSM file: {source_osm}",
                    artifacts={"query_file": str(query_file)},
                )

        selection_bbox = parsed_bbox if clip_source_ways_to_bbox or forced_way_ids is not None else None
        filter_stats = filter_osm_by_highways(
            source_osm,
            filtered_osm,
            allowed,
            bbox=selection_bbox,
            allowed_way_ids=allowed_way_ids,
            forced_way_ids=forced_way_ids,
            include_railway=include_railway,
            allowed_railways=allowed_railways,
        )
        filter_stats.update(_state_way_tags(filtered_osm, left_hand=normalized_traffic_side == "left", bbox=selection_bbox, lane_evidence=lane_evidence_file))
        emergency_rows = emergency_signals.emergency_signal_nodes(filtered_osm)
        source_osm_sha256 = _file_sha256(source_osm)
        filtered_osm_sha256 = _file_sha256(filtered_osm)
        forced_way_report = (
            {
                key: filter_stats[key]
                for key in (
                    "forced_way_ids_requested",
                    "forced_way_ids_kept",
                    "forced_way_ids_missing",
                    "forced_construction_way_ids_kept",
                )
            }
            if forced_way_ids is not None
            else {}
        )
        missing_forced_way_ids = forced_way_report.get(
            "forced_way_ids_missing", []
        )
        if missing_forced_way_ids:
            return _failure(
                "forced OSM way ids were not kept inside the requested bbox: "
                + ", ".join(missing_forced_way_ids),
                artifacts={
                    "source_osm_file": str(source_osm),
                    "filtered_osm_file": str(filtered_osm),
                    "query_file": str(query_file),
                    "command_record": str(command_record),
                    "filter_stats": filter_stats,
                    **forced_way_report,
                },
            )
        # No U-turns at junctions, but a dead end keeps its turnaround: without one every cul-de-sac traps the
        # vehicles that enter it (central Dresden: 179 of them, boundary_completeness dead_end_without_turnaround).
        turnaround_options = (
            []
            if normalized_profile in REFERENCE_VISUAL_PROFILES
            else ["--no-turnarounds.except-deadend"]
        )
        type_options, type_warnings = (
            _reference_visual_type_options(
                root,
                logs_dir,
                prefix,
                explicit_sumo_home=sumo_home,
                netconvert_binary=netconvert_binary,
            )
            if normalized_profile in REFERENCE_VISUAL_PROFILES
            else ([], [])
        )
        forced_construction_overlay_file: Path | None = None
        if forced_way_report.get("forced_construction_way_ids_kept"):
            try:
                construction_type_options, forced_construction_overlay_file = (
                    _forced_construction_type_options(
                        root,
                        logs_dir,
                        prefix,
                        explicit_sumo_home=sumo_home,
                        netconvert_binary=netconvert_binary,
                    )
                )
            except ValueError as exc:
                return _failure(
                    str(exc),
                    artifacts={
                        "source_osm_file": str(source_osm),
                        "filtered_osm_file": str(filtered_osm),
                        "query_file": str(query_file),
                        "command_record": str(command_record),
                        "filter_stats": filter_stats,
                        **forced_way_report,
                    },
                )
            type_options = _merge_type_file_options(
                type_options,
                construction_type_options,
            )
        type_map_inputs = []
        for filename in (type_options[1].split(",") if type_options else []):
            path = Path(filename)
            path = path if path.is_absolute() else root / path
            type_map_inputs.append({"path": str(path.resolve()), "sha256": _file_sha256(path)})
        geo_boundary_options = (["--keep-edges.in-geo-boundary", parsed_geo_boundary]
                                if parsed_geo_boundary is not None else [])
        tls_join_options = ["--tls.join", "--tls.join-dist", f"{tls_join_distance_m:g}"]
        signal_grouping: dict[str, Any] | None = None
        lane_width_patch: Path | None = None
        turn_patch: Path | None = None
        plain_prefix: Path | None = None
        signal_warnings: list[str] = []
        if normalized_profile == MULTIMODAL_NETCONVERT_PROFILE:
            def group_signals(**fallbacks: Any) -> dict[str, Any]:
                return _vehicle_signal_groups(
                    filtered_osm=filtered_osm, root=root, work_dir=logs_dir / f"{prefix}_signal_groups",
                    allowed_highways=allowed, tls_join_distance_m=tls_join_distance_m,
                    input_options=["--proj.utm", _LANE_ACCESS_OPTION, *traffic_side_options, *type_options,
                                   *geo_boundary_options],
                    include_railway=include_railway, allowed_railways=allowed_railways,
                    netconvert_binary=netconvert_binary, command_runner=command_runner,
                    timeout_seconds=timeout_seconds, **fallbacks)

            signal_grouping = group_signals()
            if any(not row["result"] for row in emergency_rows) and signal_grouping["status"] != "blocked":
                dark_nodes = emergency_signals.keep_grouped_signals(
                    emergency_rows, emergency_signals.signal_groups(logs_dir / f"{prefix}_signal_groups"))
                if dark_nodes:
                    emergency_signals.take_signals_out(filtered_osm, dark_nodes)
                    filtered_osm_sha256 = _file_sha256(filtered_osm)
                    # Nothing of the first grouping may lie beside the second one.
                    shutil.rmtree(logs_dir / f"{prefix}_signal_groups")
                    signal_grouping = group_signals()
            if signal_grouping["status"] == "blocked":
                signal_warnings.append("The vehicle-road signal reference build failed; netconvert joined the "
                                       "multimodal signals across every road class instead.")
            else:
                node_file = signal_grouping["node_file"]
                tls_join_options = [] if node_file is None else ["--node-files", _relative_to_root(Path(node_file), root)]
                if node_file is not None:
                    # The settle loop fills this patch once the joins are settled (_narrow_passenger_lanes).
                    lane_width_patch = logs_dir / f"{prefix}_lane_widths.edg.xml"
                    _write_lane_width_patch(lane_width_patch, {})
                    tls_join_options += ["--edge-files", _relative_to_root(lane_width_patch, root)]
                    # Filled by the same loop with the turns a kept join would open (_write_turn_patch).
                    turn_patch = logs_dir / f"{prefix}_join_turns.con.xml"
                    _write_turn_patch(turn_patch, {})
                    tls_join_options += ["--connection-files", _relative_to_root(turn_patch, root)]
                    # The plain files of every import; the final master is compiled from the last ones.
                    plain_prefix = logs_dir / f"{prefix}_plain"
                    tls_join_options += ["--plain-output-prefix", _relative_to_root(plain_prefix, root)]
        from .local_network_conversion import with_geometry_precision

        command = with_geometry_precision([
            netconvert_binary,
            "--osm-files",
            _relative_to_root(filtered_osm, root),
            "--output-file",
            _relative_to_root(net_file, root),
            "--proj.utm",
            "--junctions.internal-link-detail",
            "25",
            *traffic_side_options,
            *turnaround_options,
            "--osm.all-attributes",
            _LANE_ACCESS_OPTION,
            OSM_ORIGINAL_NAME_OUTPUT_OPTION,
            *tls_join_options,
            *type_options,
            *profile_options,
            *_signal_program_options(profile_options),
            *([] if output_precision is None else ["--precision", str(output_precision)]),
            *geo_boundary_options,
            "--verbose",
        ])
        effective_precision = int(command[command.index("--precision") + 1])
        _write_text(
            command_record,
            "\n".join(
                [
                    f"bbox={bbox}",
                    f"geo_boundary={parsed_geo_boundary or ''}",
                    f"tls_join_distance_m={tls_join_distance_m:g}",
                    f"source_osm={source_osm}",
                    f"source_osm_sha256={source_osm_sha256}",
                    f"filtered_osm={filtered_osm}",
                    f"filtered_osm_sha256={filtered_osm_sha256}",
                    f"net_file={net_file}",
                    "allowed_highways=" + ",".join(sorted(allowed)),
                    "allowed_way_ids_count="
                    + ("not_applied" if allowed_way_ids is None else str(len(allowed_way_ids))),
                    *(
                        [
                            "forced_way_ids_requested="
                            + ",".join(
                                forced_way_report["forced_way_ids_requested"]
                            ),
                            "forced_way_ids_kept="
                            + ",".join(forced_way_report["forced_way_ids_kept"]),
                            "forced_way_ids_missing="
                            + ",".join(
                                forced_way_report["forced_way_ids_missing"]
                            ),
                            "forced_construction_way_ids_kept="
                            + ",".join(
                                forced_way_report[
                                    "forced_construction_way_ids_kept"
                                ]
                            ),
                        ]
                        if forced_way_ids is not None
                        else []
                    ),
                    f"include_railway={include_railway}",
                    f"clip_source_ways_to_bbox={clip_source_ways_to_bbox}",
                    f"bbox_selection_mode={filter_stats.get('bbox_selection_mode', 'unrestricted')}",
                    f"traffic_side={normalized_traffic_side}",
                    "allowed_railways="
                    + ("all" if allowed_railways is None else ",".join(sorted(allowed_railways))),
                    f"overpass_strategy={overpass_report['strategy'] if overpass_report else 'source-osm'}",
                    f"overpass_tile_count={overpass_report['tile_count'] if overpass_report else 0}",
                    f"overpass_retry_count={overpass_report['retry_count'] if overpass_report else 0}",
                    f"netconvert_profile={normalized_profile}",
                    "netconvert_profile_options=" + " ".join(profile_options),
                    "multimodal_modes=" + ",".join(resolved_multimodal_modes),
                    *(
                        [
                            f"signal_grouping={signal_grouping['status']}",
                            "signal_grouping_command=" + " ".join(signal_grouping.get("command", [])),
                            f"signal_grouping_node_file={signal_grouping['node_file'] or ''}",
                        ]
                        if signal_grouping is not None
                        else []
                    ),
                    "netconvert_type_options=" + " ".join(type_options),
                    "netconvert_output_original_names_requested=true",
                    "netconvert_output_original_names_option="
                    + OSM_ORIGINAL_NAME_OUTPUT_OPTION,
                    "netconvert_output_original_names_expected_parameters="
                    + ",".join(OSM_ORIGINAL_NAME_OUTPUT_PARAMETER_KEYS),
                    "netconvert_command=" + " ".join(command),
                    "",
                ]
            ),
        )
        result = _result_to_dict(
            command_runner(command, cwd=root, timeout_seconds=timeout_seconds)
        )
        if signal_grouping is not None and signal_grouping.get("node_file"):
            from . import split_junctions
            from .osm_access import write_private_lanes
            from .osm_dead_ends import ways_back_at_ends

            def finish_on_plain(turns: list[tuple[str, str]],
                                ways_back: Collection[tuple[str, int, str, int]] = ()) -> dict[str, Any]:
                private_lanes = logs_dir / f"{prefix}_private_lanes.edg.xml"
                write_private_lanes(filtered_osm, net_file, private_lanes)
                return _finish_master_on_plain(
                    net_file=net_file, plain_prefix=plain_prefix, turns=turns, netconvert_binary=netconvert_binary,
                    ways_back=[*ways_back, *ways_back_at_ends(net_file, filtered_osm, ways_back)],
                    edited_connections=logs_dir / f"{prefix}_plain_finished.con.xml",
                    staged_net=logs_dir / f"{prefix}_plain_finished.net.xml",
                    lane_join_nodes=logs_dir / f"{prefix}_lane_joins.nod.xml", osm_file=filtered_osm,
                    reference_connections=logs_dir / f"{prefix}_signal_groups" / "vehicle_reference.con.xml",
                    edge_patches=[*([lane_width_patch] if lane_width_patch is not None else []), private_lanes],
                    options=["--precision", str(effective_precision), "--junctions.internal-link-detail", "25",
                             *traffic_side_options, *turnaround_options, OSM_ORIGINAL_NAME_OUTPUT_OPTION,
                             *(["--walkingareas"] if "--walkingareas" in profile_options else []),
                             *_signal_program_options(profile_options)],
                    cwd=root, timeout_seconds=timeout_seconds, command_runner=command_runner)

            exits = set(filter_stats.get("exit_nodes_outside_the_box", ()))

            def geometry_joins() -> dict[str, Any]:
                return _geometry_join_groups(
                    filtered_osm=filtered_osm, root=root, work_dir=logs_dir / f"{prefix}_signal_groups",
                    distance_m=split_junctions.GEOMETRY_JOIN_DISTANCE_M,
                    input_options=["--proj.utm", _LANE_ACCESS_OPTION, *traffic_side_options, *type_options, *geo_boundary_options,
                                   *(option for option in profile_options if option.startswith("--osm."))],
                    netconvert_binary=netconvert_binary, command_runner=command_runner, timeout_seconds=timeout_seconds,
                    master_plain_prefix=plain_prefix, access_distance_m=split_junctions.ACCESS_JOIN_DISTANCE_M)

            signal_grouping, result = _settle_master_signals(
                signal_grouping, result, net_file=net_file, osm_file=filtered_osm, lane_width_patch=lane_width_patch,
                turn_patch=turn_patch, regroup=group_signals, finish=finish_on_plain if plain_prefix is not None else None,
                geometry_groups=geometry_joins if split_junctions.GEOMETRY_JOIN_DISTANCE_M is not None else None, exits=exits,
                rebuild=lambda: _result_to_dict(command_runner(command, cwd=root, timeout_seconds=timeout_seconds)))
            # A master that was not built has no check to count rows in: the build fails on its netconvert result.
            if (signal_grouping["master_check"]["status"] != "pass"
                    and "not_applied_count" in signal_grouping["master_check"]):
                signal_warnings.append(f"{signal_grouping['master_check']['not_applied_count']} signal node file "
                                       "rows did not take effect in the master.")
        elif signal_grouping is not None and result.get("status") == "pass" and net_file.is_file():
            from .lane_joins import drivable_review, read_lane_net

            # Without a signal node file there are no plain files to finish the master on: the lanes stay as netconvert
            # connects them, and what a car cannot drive is still named.
            built = read_lane_net(net_file)
            signal_grouping["plain_finish"] = {"status": "not_run", "reason": "no_signal_node_file",
                                               "drivable": drivable_review(built, built)}
            signal_warnings.append("The rules for lanes that lead nowhere did not run: they need the plain files of a build with "
                                   "grouped signals.")
        for row in emergency_rows:
            if not row["result"]:
                row.update(result="light kept", reason="signal_groups_not_known")
        if result.get("status") == "pass" and net_file.is_file():
            emergency_signals.lights_in_the_net(emergency_rows, net_file, (signal_grouping or {}).get("joins") or ())
        filter_stats["emergency_signals"] = emergency_signals.summary(emergency_rows)
        _write_text(
            netconvert_log,
            "\n".join(
                [
                    result.get("stdout", "") or "",
                    result.get("stderr", "") or "",
                    result.get("error", "") or "",
                ]
            ),
        )
        from .osm_access import correct_osm_access_permissions
        from .tls.tls_reference_cleanup import build_tls_reference_cleanup_variant

        tls_cleanup = {"status": "not_run"}
        if result.get("status") == "pass" and net_file.is_file():
            tls_cleanup = build_tls_reference_cleanup_variant(
                net_file, output_dir=logs_dir / f"{prefix}_tls_cleanup")
            if tls_cleanup["status"] == "pass":
                access_input = logs_dir / f"{prefix}_access-input.net.xml"
                copy_file_atomic(Path(tls_cleanup["effective_net_file"]), access_input)
                net_file = access_input

        access_correction = (
            correct_osm_access_permissions(
                osm_file=filtered_osm,
                net_file=net_file,
                output_dir=logs_dir / f"{prefix}_osm_access",
                netconvert_binary=netconvert_binary,
                timeout_seconds=timeout_seconds,
                command_runner=command_runner,
            )
            if result.get("status") == "pass" and tls_cleanup["status"] == "pass" and net_file.is_file()
            else {"status": "not_run", "changed_lane_count": 0}
        )
    except (OSError, ET.ParseError, error.URLError, error.HTTPError, RuntimeError, ValueError) as exc:
        return _failure(
            f"{type(exc).__name__}: {exc}",
            artifacts={"query_file": str(query_file), "command_record": str(command_record)},
        )

    status = "pass" if result.get("status") == "pass" and tls_cleanup["status"] == "pass" and net_file.exists() and access_correction["status"] != "blocked" else "fail"
    warnings = [*type_warnings, *signal_warnings]
    drivable = ((signal_grouping or {}).get("plain_finish") or {}).get("drivable") or {}
    if drivable.get("undrivable_path_count") or drivable.get("lost_turn_count"):
        warnings.append(f"{drivable['undrivable_path_count']} paths no car can follow lane by lane although every turn is there, "
                        f"{drivable['lost_turn_count']} turns lost in the final compile: "
                        "netconvert_signal_grouping.plain_finish.drivable")
    if drivable.get("roads_without_a_way_through_count"):
        warnings.append(f"{drivable['roads_without_a_way_through_count']} main roads that cars cannot enter or leave although a road goes on: "
                        + ", ".join(f"{row['edge']} ({row['fault']})" for row in drivable["roads_without_a_way_through"][:_STOP_LINE_CENTRE_LIMIT])
                        + ". See netconvert_signal_grouping.plain_finish.drivable")
    if filter_stats.get("roads_cut_at_the_box"):
        warnings.append("The extract ends these roads outside the box although they go on; every lane turns into the side "
                        "street there. Use an extract that reaches further: "
                        + ", ".join(filter_stats["roads_cut_at_the_box"][:_STOP_LINE_CENTRE_LIMIT]))
    pockets = filter_stats["dead_ends"]["pockets_left_open"]
    if pockets:
        warnings.append("Cars cannot reach and leave these main roads and the streets beside them, for the map closes every other way: "
                        + ", ".join(f"{', '.join(row['main_roads'])} ({row['metres']} m)" for row in pockets)
                        + ". See filter_stats.dead_ends.pockets_left_open")
    review_reason = None
    reverted = (access_correction.get("added_class_movements") or {}).get("reverted_by_class") or {}
    if reverted:
        warnings.append("OSM access correction reverted lane-class additions without a loaded movement: "
                        + ", ".join(f"{name} {count}" for name, count in reverted.items()) + ".")
    if status == "pass" and access_correction.get("status") == "review_required":
        status = "review_required"
        if access_correction.get("connectivity_review_required"):
            review_reason = "newly_allowed_modes_require_connectivity_review"
            warnings.append("Newly allowed vehicle classes without a loaded movement could not be reverted.")
        else:
            review_reason = "osm_access_findings_open"
            open_reasons = Counter(finding.get("reason", "unknown") for row in access_correction.get("review", [])
                                   for finding in row.get("findings", [row]))
            warnings.append("OSM access correction left findings open: "
                            + ", ".join(f"{name} {count}" for name, count in sorted(open_reasons.items())) + ".")
    claim_status = "diagnostic-demo" if status in {"pass", "review_required"} else "construction-invalid"
    if not net_file.exists():
        warnings.append(f"net file was not created: {net_file}")
    origin_name_output = _origin_name_output_summary(net_file)
    review_fields = {"reason": review_reason} if review_reason else {}
    build_manifest = {
        "schema": OSM_BUILD_PROVENANCE_SCHEMA,
        "status": status,
        "claim_status": claim_status,
        **review_fields,
        "build_scope": {
            "bbox": bbox,
            "geo_boundary": parsed_geo_boundary,
            "tls_join_distance_m": tls_join_distance_m,
            "clip_source_ways_to_bbox": clip_source_ways_to_bbox,
            "bbox_selection_mode": filter_stats.get("bbox_selection_mode", "unrestricted"),
            "road_classes": sorted(allowed),
            "allowed_way_ids_count": None if allowed_way_ids is None else len(allowed_way_ids),
            "include_railway": include_railway,
            "traffic_side": normalized_traffic_side,
        },
        "source_osm_snapshot": {
            "path": str(source_osm.resolve()),
            "sha256": source_osm_sha256,
        },
        "netconvert_input_osm_snapshot": {
            "path": str(filtered_osm.resolve()),
            "sha256": filtered_osm_sha256,
            "derivation": "filtered_from_source_osm_by_declared_build_scope",
        },
        "sumo_road_snapshot_import_contract": {
            "imported_from": "osm",
            "imported_source_sha256": filtered_osm_sha256,
            "source_snapshot_path": str(filtered_osm.resolve()),
            "status": "pass",
            "claim_boundary": (
                "This declares the exact filtered OSM bytes consumed by netconvert. "
                "It must be combined with parsed origId/origID output evidence before "
                "a specific SUMO edge is treated as observed OSM lineage."
            ),
        },
        "sumo_net_snapshot": {
            "path": str(net_file.resolve()),
            "sha256": _file_sha256(net_file) if net_file.is_file() else None,
        },
        "netconvert": {
            "command": command,
            "precision": effective_precision,
            "result": result,
            "profile": normalized_profile,
            "profile_options": profile_options,
            "multimodal_modes": resolved_multimodal_modes,
            **({"signal_grouping": signal_grouping} if signal_grouping is not None else {}),
            "type_options": type_options,
            "type_map_inputs": type_map_inputs,
            "output_original_names": origin_name_output,
            "crash_retries": crash_retries,
        },
        "osm_access_correction": access_correction,
        "tls_reference_cleanup": tls_cleanup,
        "artifacts": {
            "command_record": str(command_record.resolve()),
            "netconvert_log": str(netconvert_log.resolve()),
        },
        "claim_boundary": (
            "The original-name option requests explicit source-ID metadata in SUMO output. "
            "It does not establish complete OSM-to-SUMO conflation or authorize topology, "
            "lane, movement, or signal changes."
        ),
    }
    try:
        write_json_atomic(build_manifest_file, build_manifest, sort_keys=True)
    except OSError as exc:
        return _failure(
            f"could not write OSM-to-SUMO build provenance manifest: {exc}",
            artifacts={
                "source_osm_file": str(source_osm),
                "filtered_osm_file": str(filtered_osm),
                "net_file": str(net_file),
                "command_record": str(command_record),
                "netconvert_log": str(netconvert_log),
            },
        )
    return {
        "status": status,
        "claim_status": claim_status,
        **review_fields,
        "bbox": bbox,
        "geo_boundary": parsed_geo_boundary,
        "tls_join_distance_m": tls_join_distance_m,
        "road_classes": sorted(allowed),
        "allowed_way_ids_count": None if allowed_way_ids is None else len(allowed_way_ids),
        **forced_way_report,
        "include_railway": include_railway,
        "clip_source_ways_to_bbox": clip_source_ways_to_bbox,
        "bbox_selection_mode": filter_stats.get("bbox_selection_mode", "unrestricted"),
        "traffic_side": normalized_traffic_side,
        "allowed_railways": None if allowed_railways is None else sorted(allowed_railways),
        "source_osm_file": str(source_osm),
        "filtered_osm_file": str(filtered_osm),
        "net_file": str(net_file),
        "query_file": str(query_file),
        "command_record": str(command_record),
        "netconvert_log": str(netconvert_log),
        "build_manifest_file": str(build_manifest_file),
        "build_manifest_sha256": _file_sha256(build_manifest_file),
        "sumo_road_snapshot_import_contract": build_manifest[
            "sumo_road_snapshot_import_contract"
        ],
        "filter_stats": filter_stats,
        "overpass": overpass_report,
        "netconvert_profile": normalized_profile,
        "netconvert_precision": effective_precision,
        "netconvert_profile_options": profile_options,
        "netconvert_multimodal_modes": resolved_multimodal_modes,
        **({"netconvert_signal_grouping": signal_grouping} if signal_grouping is not None else {}),
        "netconvert_type_map_inputs": type_map_inputs,
        "netconvert_output_original_names": origin_name_output,
        "osm_access_correction": access_correction,
        "tls_reference_cleanup": tls_cleanup,
        **(
            {
                "forced_construction_type_overlay_file": str(
                    forced_construction_overlay_file
                )
            }
            if forced_construction_overlay_file is not None
            else {}
        ),
        "netconvert": result,
        "warnings": warnings,
    }


def google_maps_url(lat: float, lon: float) -> str:
    return f"https://www.google.com/maps/search/?api=1&query={lat:.6f},{lon:.6f}"


def is_mainland_china_coordinate(lat: float, lon: float) -> bool:
    if not (18.0 <= lat <= 54.0 and 73.0 <= lon <= 135.5):
        return False
    if 21.7 <= lat <= 22.7 and 113.4 <= lon <= 114.7:
        return False
    if 21.5 <= lat <= 25.7 and 119.0 <= lon <= 122.5:
        return False
    return True


def _gcj02_transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _gcj02_transform_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lat: float, lon: float) -> tuple[float, float]:
    if not is_mainland_china_coordinate(lat, lon):
        return lat, lon
    semi_major_axis = 6378245.0
    eccentricity_squared = 0.00669342162296594323
    dlat = _gcj02_transform_lat(lon - 105.0, lat - 35.0)
    dlon = _gcj02_transform_lon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - eccentricity_squared * magic * magic
    sqrt_magic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((semi_major_axis * (1 - eccentricity_squared)) / (magic * sqrt_magic) * math.pi)
    dlon = (dlon * 180.0) / (semi_major_axis / sqrt_magic * math.cos(radlat) * math.pi)
    return lat + dlat, lon + dlon


def amap_marker_url(lat: float, lon: float, *, label: str = "SUMO TLS candidate") -> str:
    marker_lat, marker_lon = wgs84_to_gcj02(lat, lon)
    encoded_label = parse.quote_plus(label)
    return f"https://uri.amap.com/marker?position={marker_lon:.6f},{marker_lat:.6f}&name={encoded_label}"


def regional_map_fields(lat: float, lon: float, *, label: str = "SUMO TLS candidate") -> dict[str, str]:
    if is_mainland_china_coordinate(lat, lon):
        return {
            "regional_map_provider": "Amap/Gaode",
            "regional_map_url": amap_marker_url(lat, lon, label=label),
            "regional_map_coordinate_system": "GCJ-02",
            "regional_map_source_coordinate_system": "WGS84",
            "regional_map_audit_status": "needs_amap_review",
            "regional_map_note": "Generated from WGS84 SUMO/OSM coordinates converted to GCJ-02 for Amap/Gaode visual review.",
        }
    return {
        "regional_map_provider": "Google Maps",
        "regional_map_url": google_maps_url(lat, lon),
        "regional_map_coordinate_system": "WGS84",
        "regional_map_source_coordinate_system": "WGS84",
        "regional_map_audit_status": "needs_google_review",
        "regional_map_note": "Use Google Maps only where it is reliable for the modeled region and time scope.",
    }


def regional_map_baseline_for_bbox(bbox: str, *, label: str = "SUMO network area") -> dict[str, str]:
    parsed = parse_bbox(bbox)
    center_lat = (parsed.south + parsed.north) / 2.0
    center_lon = (parsed.west + parsed.east) / 2.0
    fields = regional_map_fields(center_lat, center_lon, label=label)
    return {
        **fields,
        "regional_map_center_lat": f"{center_lat:.7f}",
        "regional_map_center_lon": f"{center_lon:.7f}",
    }


def regional_map_baseline_for_rows(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    if not rows:
        fields = regional_map_fields(0.0, 0.0)
        return {
            **fields,
            "regional_map_provider_counts": {fields["regional_map_provider"]: 0},
        }
    providers: dict[str, int] = {}
    selected: Mapping[str, Any] | None = None
    for row in rows:
        provider = str(row.get("regional_map_provider") or "")
        if not provider:
            lat = float(row["lat"])
            lon = float(row["lon"])
            row = {**row, **regional_map_fields(lat, lon)}
            provider = str(row["regional_map_provider"])
        providers[provider] = providers.get(provider, 0) + 1
        if selected is None or provider == "Amap/Gaode":
            selected = row
    assert selected is not None
    return {
        "regional_map_provider": str(selected.get("regional_map_provider", "")),
        "regional_map_url": str(selected.get("regional_map_url", "")),
        "regional_map_coordinate_system": str(selected.get("regional_map_coordinate_system", "")),
        "regional_map_source_coordinate_system": str(selected.get("regional_map_source_coordinate_system", "")),
        "regional_map_audit_status": str(selected.get("regional_map_audit_status", "")),
        "regional_map_note": str(selected.get("regional_map_note", "")),
        "regional_map_provider_counts": providers,
    }


def mapillary_url(lat: float, lon: float) -> str:
    return f"https://www.mapillary.com/app/?lat={lat:.6f}&lng={lon:.6f}&z=18"


def kartaview_url(lat: float, lon: float) -> str:
    return f"https://kartaview.org/map/@{lat:.6f},{lon:.6f},18z"


def google_maps_baseline_fields(
    temporal_scope: str = "unspecified",
    target_date: str | None = None,
) -> dict[str, str]:
    normalized_scope = temporal_scope.strip().lower() if temporal_scope else "unspecified"
    if normalized_scope not in {"unspecified", "current", "historical"}:
        raise ValueError("google_maps_temporal_scope must be one of: unspecified, current, historical")
    clean_target_date = (target_date or "").strip()
    needs_confirmation = normalized_scope == "unspecified" or (
        normalized_scope == "historical" and not clean_target_date
    )
    if normalized_scope == "current":
        note = "Use current Google Maps as the reality baseline for current-network modeling."
    elif normalized_scope == "historical":
        note = (
            "Use Google Maps only if its visible evidence matches the historical target period; "
            "otherwise use dated imagery, OSM history, or agency inventory."
        )
    else:
        note = "Ask whether the user needs the current map or a historical target date before deciding TLS actions."
    return {
        "google_maps_baseline_source": "Google Maps",
        "google_maps_temporal_scope": normalized_scope,
        "google_maps_target_date": clean_target_date,
        "google_maps_requires_time_confirmation": "yes" if needs_confirmation else "no",
        "google_maps_time_note": note,
    }


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    # Rounding can lift the term of two points on opposite sides of the globe a little above 1.
    a = min(1.0, math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2)
    return 2 * radius * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _row_lat(row: Mapping[str, Any]) -> float:
    return float(row["lat"])


def _row_lon(row: Mapping[str, Any]) -> float:
    return float(row["lon"])


def _road_names(rows: list[Mapping[str, Any]]) -> str:
    names = set()
    for row in rows:
        for field in ("incoming_road_names", "outgoing_road_names", "road_names"):
            for name in str(row.get(field, "")).split("; "):
                if name:
                    names.add(name)
    return "; ".join(sorted(names))


def _max_pair_distance_m(rows: list[Mapping[str, Any]]) -> float:
    max_distance = 0.0
    for index, row in enumerate(rows):
        for other in rows[index + 1:]:
            max_distance = max(
                max_distance,
                haversine_m(_row_lat(row), _row_lon(row), _row_lat(other), _row_lon(other)),
            )
    return max_distance


def _summarize_cluster(
    cluster_id: str,
    rows: list[Mapping[str, Any]],
    *,
    google_maps_temporal_scope: str = "unspecified",
    google_maps_target_date: str | None = None,
) -> dict[str, Any]:
    ordered = sorted(rows, key=lambda row: str(row.get("tls_id", "")))
    lat = sum(_row_lat(row) for row in ordered) / len(ordered)
    lon = sum(_row_lon(row) for row in ordered) / len(ordered)
    osm_signal_count = sum(1 for row in ordered if row.get("has_osm_signal_within_35m") == "yes")
    return {
        "cluster_id": cluster_id,
        "lat": f"{lat:.7f}",
        "lon": f"{lon:.7f}",
        "tls_count": len(ordered),
        "tls_ids": ";".join(str(row.get("tls_id", "")) for row in ordered),
        "max_pair_distance_m": f"{_max_pair_distance_m(ordered):.1f}",
        "osm_signal_count": osm_signal_count,
        "road_names": _road_names(ordered),
        "google_maps_url": google_maps_url(lat, lon),
        "google_audit_status": "needs_google_review",
        "google_audit_note": "",
        **regional_map_fields(lat, lon, label=f"SUMO TLS cluster {cluster_id}"),
        **google_maps_baseline_fields(google_maps_temporal_scope, google_maps_target_date),
    }


def cluster_tls_candidates(
    rows: list[Mapping[str, Any]],
    *,
    radius_m: float = 60.0,
    google_maps_temporal_scope: str = "unspecified",
    google_maps_target_date: str | None = None,
) -> list[dict[str, Any]]:
    if not rows:
        return []
    parent = list(range(len(rows)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for i, row in enumerate(rows):
        for j in range(i + 1, len(rows)):
            if haversine_m(_row_lat(row), _row_lon(row), _row_lat(rows[j]), _row_lon(rows[j])) <= radius_m:
                union(i, j)

    groups: dict[int, list[Mapping[str, Any]]] = {}
    for index, row in enumerate(rows):
        groups.setdefault(find(index), []).append(row)

    ordered_groups = sorted(
        groups.values(),
        key=lambda group: (
            _road_names(group),
            sum(_row_lat(row) for row in group) / len(group),
            sum(_row_lon(row) for row in group) / len(group),
        ),
    )
    return [
        _summarize_cluster(
            f"G{index:03d}",
            list(group),
            google_maps_temporal_scope=google_maps_temporal_scope,
            google_maps_target_date=google_maps_target_date,
        )
        for index, group in enumerate(ordered_groups, start=1)
    ]


def _iter_osm_signal_nodes(osm_file: Path) -> list[dict[str, Any]]:
    opener = gzip.open if osm_file.suffix == ".gz" else open
    signals = []
    with opener(osm_file, "rt", encoding="utf-8") as handle:
        # Every top-level element is dropped once read, so ways and relations do not pile up in the tree.
        for element in DirectChildren(read_blocks(handle)):
            for elem in element.iter("node"):
                tags = {tag.attrib.get("k"): tag.attrib.get("v") for tag in elem.findall("tag")}
                if tags.get("highway") == "traffic_signals":
                    signals.append(
                        {
                            "osm_signal_id": elem.attrib.get("id", ""),
                            "lat": float(elem.attrib["lat"]),
                            "lon": float(elem.attrib["lon"]),
                        }
                    )
    return signals


def _nearest_signal(lat: float, lon: float, signals: list[dict[str, Any]]) -> tuple[str, float | None]:
    if not signals:
        return "", None
    best = min(signals, key=lambda item: haversine_m(lat, lon, item["lat"], item["lon"]))
    return best["osm_signal_id"], haversine_m(lat, lon, best["lat"], best["lon"])


def _record_edge_name(names: dict[str, str], edge: ET.Element) -> None:
    """Name an edge by its name attribute, else by its first name or origId parameter, edge or lane level."""
    edge_id = edge.attrib.get("id")
    if edge.attrib.get("name"):
        names[edge_id] = edge.attrib["name"]
    if edge_id:
        for parameter in edge.iter("param"):
            if parameter.attrib.get("key") in {"name", "origId"}:
                names.setdefault(edge_id, parameter.attrib.get("value", ""))


def _sumolib_lane_position(lane_counts: Mapping[str, int], edge_id: str, spelled: str) -> int:
    """The lane list position sumolib's ``edge.getLane(int(spelled))`` reads, raising as it raises."""
    count = lane_counts[edge_id]
    index = int(spelled)
    if not -count <= index < count:
        raise IndexError("list index out of range")
    return index % count


class SumolibTlsView:
    """What ``sumolib.net.readNet(net_file, withPrograms=True)`` loads about traffic lights, fed one top-level
    element at a time with ``add`` and then ``finish``, both with the document root.

    It keeps the location, the coordinates of the first junction of each non-internal id, the junction ids sumolib
    creates (non-internal junctions and the end junctions of plain edges), the end junctions and lane count of each
    plain edge (a later edge of the same id only adds lanes) and, per traffic light in order of first appearance,
    its loaded connections as ``(from edge, lane position, to edge, lane position)`` in document order. Connections
    from internal edges or touching crossings, walking areas or macro connectors are not loaded. Each element is
    first checked as sumolib loads it, so a network sumolib cannot load raises the error sumolib raises.
    """

    def __init__(self) -> None:
        self.location: dict[str, str] | None = None
        self.coordinates: dict[str, tuple[float, float]] = {}
        self.node_ids: set[str] = set()
        self.edge_ends: dict[str, tuple[str | None, str | None]] = {}
        self.controllers: dict[str, list[tuple[str, int, str, int]]] = {}
        self._names: dict[str, str] = {}
        self._check = SumolibLoadCheck(with_programs=True)
        self.lane_counts = self._check.lane_counts
        self.unloaded_edges = self._check.unloaded_edges

    def _shared(self, value: str | None) -> str | None:
        return None if value is None else self._names.setdefault(value, value)

    def finish(self, root: ET.Element) -> None:
        self._check.finish(root)

    def add(self, element: ET.Element, root: ET.Element) -> None:
        self._check.add(element, root)
        attributes = element.attrib
        if element.tag == "edge":
            if attributes.get("function", "") == "":
                edge_id = attributes["id"]
                if edge_id not in self.edge_ends:
                    ends = (self._shared(attributes.get("from")), self._shared(attributes.get("to")))
                    self.edge_ends[edge_id] = ends
                    self.node_ids.update(node_id for node_id in ends if node_id is not None)
        elif element.tag == "junction":
            junction_id = attributes["id"]
            if junction_id[0] != ":":
                self.node_ids.add(self._shared(junction_id))
                if junction_id not in self.coordinates:
                    self.coordinates[junction_id] = (float(attributes["x"]), float(attributes["y"]))
        elif element.tag == "tlLogic":
            self.controllers.setdefault(attributes["id"], [])
        elif element.tag == "connection":
            first = attributes["from"]
            if first[0] == ":":
                return
            last = attributes["to"]
            if first in self.unloaded_edges or last in self.unloaded_edges:
                return
            first_lane = _sumolib_lane_position(self.lane_counts, first, attributes["fromLane"])
            last_lane = _sumolib_lane_position(self.lane_counts, last, attributes["toLane"])
            tl_id = attributes.get("tl", "")
            if tl_id:
                int(attributes["linkIndex"])
                self.controllers.setdefault(tl_id, []).append((first, first_lane, last, last_lane))
        elif element.tag == "location":
            self.location = dict(attributes)


def _streamed_tls_network(net_file: Path) -> tuple[SumolibTlsView, dict[str, str]]:
    """Read the sumolib traffic-light view and the edge names of a network in one streamed pass."""
    view = SumolibTlsView()
    names: dict[str, str] = {}
    stream = DirectChildren(binary_blocks(net_file))
    for element in stream:
        if element.tag == "edge":
            _record_edge_name(names, element)
        view.add(element, stream.root)
    view.finish(stream.root)
    return view, names


def _streamed_lane_shapes(net_file: Path, wanted: set[tuple[str, int]]) -> dict[tuple[str, int], list[tuple[float, float]]]:
    """The 2D shapes sumolib loads for the wanted ``(plain edge, lane position)`` lanes, read in one pass."""
    import sumolib.net  # type: ignore

    if not wanted:
        return {}
    wanted_edges = {edge_id for edge_id, _ in wanted}
    positions: dict[str, int] = {}
    shapes: dict[tuple[str, int], list[tuple[float, float]]] = {}
    for element in DirectChildren(binary_blocks(net_file)):
        if element.tag != "edge" or element.attrib.get("function", "") != "":
            continue
        edge_id = element.attrib["id"]
        if edge_id not in wanted_edges:
            continue
        for lane in element.findall("lane"):
            position = positions.get(edge_id, 0)
            positions[edge_id] = position + 1
            if (edge_id, position) in wanted:
                shapes[(edge_id, position)] = [
                    (x, y) for x, y, _z in sumolib.net.convertShape(lane.attrib.get("shape", ""))
                ]
    return shapes


def _parse_utm_zone(proj_parameter: str) -> int:
    for token in proj_parameter.split():
        if token.startswith("+zone="):
            return int(token.split("=", 1)[1])
    raise ValueError(f"Cannot parse UTM zone from projParameter: {proj_parameter}")


def _utm_to_latlon(easting: float, northing: float, zone: int, northern: bool = True) -> tuple[float, float]:
    a = 6378137.0
    ecc_squared = 0.00669438
    k0 = 0.9996
    ecc_prime_squared = ecc_squared / (1 - ecc_squared)
    x = easting - 500000.0
    y = northing
    if not northern:
        y -= 10000000.0
    lon_origin = (zone - 1) * 6 - 180 + 3
    m = y / k0
    mu = m / (a * (1 - ecc_squared / 4 - 3 * ecc_squared**2 / 64 - 5 * ecc_squared**3 / 256))
    e1 = (1 - math.sqrt(1 - ecc_squared)) / (1 + math.sqrt(1 - ecc_squared))
    j1 = 3 * e1 / 2 - 27 * e1**3 / 32
    j2 = 21 * e1**2 / 16 - 55 * e1**4 / 32
    j3 = 151 * e1**3 / 96
    j4 = 1097 * e1**4 / 512
    fp = mu + j1 * math.sin(2 * mu) + j2 * math.sin(4 * mu) + j3 * math.sin(6 * mu) + j4 * math.sin(8 * mu)
    sin_fp = math.sin(fp)
    cos_fp = math.cos(fp)
    tan_fp = math.tan(fp)
    c1 = ecc_prime_squared * cos_fp**2
    t1 = tan_fp**2
    n1 = a / math.sqrt(1 - ecc_squared * sin_fp**2)
    r1 = a * (1 - ecc_squared) / (1 - ecc_squared * sin_fp**2) ** 1.5
    d = x / (n1 * k0)
    lat = fp - (n1 * tan_fp / r1) * (
        d**2 / 2
        - (5 + 3 * t1 + 10 * c1 - 4 * c1**2 - 9 * ecc_prime_squared) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1**2 - 252 * ecc_prime_squared - 3 * c1**2) * d**6 / 720
    )
    lon = math.radians(lon_origin) + (
        d
        - (1 + 2 * t1 + c1) * d**3 / 6
        + (5 - 2 * c1 + 28 * t1 - 3 * c1**2 + 8 * ecc_prime_squared + 24 * t1**2) * d**5 / 120
    ) / cos_fp
    return math.degrees(lat), math.degrees(lon)


def _net_xy_to_latlon(net: Any, x: float, y: float) -> tuple[float, float]:
    try:
        lon, lat = net.convertXY2LonLat(x, y)
        return lat, lon
    except ModuleNotFoundError as exc:
        if exc.name != "pyproj":
            raise
    except RuntimeError as exc:
        if "geo-projection" not in str(exc) and "pyproj" not in str(exc):
            raise
    x_off, y_off = net.getLocationOffset()
    zone = _parse_utm_zone(net._location["projParameter"])
    return _utm_to_latlon(x - x_off, y - y_off, zone=zone, northern=True)


def extract_tls_candidates(
    *,
    net_file: Path,
    osm_file: Path | None = None,
    min_connections: int = 1,
    google_maps_temporal_scope: str = "unspecified",
    google_maps_target_date: str | None = None,
) -> list[dict[str, Any]]:
    try:
        import sumolib.net  # type: ignore
    except ModuleNotFoundError as exc:
        raise RuntimeError("sumolib is required for TLS coordinate extraction") from exc

    # A streamed pass replaces the sumolib object model of the whole network; the projection is sumolib's,
    # from the network location alone.
    network, edge_names = _streamed_tls_network(net_file)
    net = sumolib.net.Net()
    location = network.location
    if location is not None:
        net.setLocation(location["netOffset"], location["convBoundary"], location["origBoundary"], location["projParameter"])
    nodes = network.coordinates
    controllers = {
        tls_id: connections
        for tls_id, connections in network.controllers.items()
        if len(connections) >= min_connections
    }
    del network
    signals = _iter_osm_signal_nodes(osm_file) if osm_file is not None else []
    # Lane shapes are read only for controllers without a junction of their own id.
    shapes = _streamed_lane_shapes(
        net_file,
        {
            lane
            for tls_id, connections in controllers.items()
            if tls_id not in nodes
            for first, first_lane, last, last_lane in connections
            for lane in ((first, first_lane), (last, last_lane))
        },
    )
    rows = []
    for tls_id, connections in controllers.items():
        try:
            x, y = nodes[tls_id]
            lat, lon = _net_xy_to_latlon(net, x, y)
        except Exception:  # noqa: BLE001 - malformed third-party TLS objects use lane-shape fallback.
            lanes = [lane for first, first_lane, last, last_lane in connections for lane in ((first, first_lane), (last, last_lane))]
            if any(lane not in shapes for lane in lanes):
                shapes.update(_streamed_lane_shapes(net_file, set(lanes)))
            points = []
            for lane in lanes:
                shape = shapes[lane]
                if shape:
                    points.extend([shape[0], shape[-1]])
            if not points:
                continue
            x = sum(point[0] for point in points) / len(points)
            y = sum(point[1] for point in points) / len(points)
            lat, lon = _net_xy_to_latlon(net, x, y)
        signal_id, signal_distance = _nearest_signal(lat, lon, signals)
        incoming_edge_ids = sorted({first for first, _, _, _ in connections})
        outgoing_edge_ids = sorted({last for _, _, last, _ in connections})
        incoming_names = sorted({edge_names.get(edge_id, "") for edge_id in incoming_edge_ids if edge_names.get(edge_id, "")})
        outgoing_names = sorted({edge_names.get(edge_id, "") for edge_id in outgoing_edge_ids if edge_names.get(edge_id, "")})
        has_osm_signal = signal_distance is not None and signal_distance <= 35.0
        rows.append(
            {
                "tls_id": tls_id,
                "lat": f"{lat:.7f}",
                "lon": f"{lon:.7f}",
                "connection_count": len(connections),
                "nearest_osm_signal_id": signal_id,
                "nearest_osm_signal_distance_m": "" if signal_distance is None else f"{signal_distance:.1f}",
                "has_osm_signal_within_35m": "yes" if has_osm_signal else "no",
                "incoming_road_names": "; ".join(incoming_names[:8]),
                "outgoing_road_names": "; ".join(outgoing_names[:8]),
                "incoming_edge_ids": "; ".join(incoming_edge_ids[:12]),
                "outgoing_edge_ids": "; ".join(outgoing_edge_ids[:12]),
                "google_maps_url": google_maps_url(lat, lon),
                "google_audit_status": "needs_google_review",
                "google_audit_note": "",
                **regional_map_fields(lat, lon, label=f"SUMO TLS {tls_id}"),
                **google_maps_baseline_fields(google_maps_temporal_scope, google_maps_target_date),
            }
        )
    rows.sort(key=lambda row: (row["incoming_road_names"], row["tls_id"]))
    return rows


TLS_CANDIDATE_FIELDS = [
    "tls_id",
    "lat",
    "lon",
    "connection_count",
    "nearest_osm_signal_id",
    "nearest_osm_signal_distance_m",
    "has_osm_signal_within_35m",
    "incoming_road_names",
    "outgoing_road_names",
    "incoming_edge_ids",
    "outgoing_edge_ids",
    "google_maps_url",
    "google_audit_status",
    "google_audit_note",
    "regional_map_provider",
    "regional_map_url",
    "regional_map_coordinate_system",
    "regional_map_source_coordinate_system",
    "regional_map_audit_status",
    "regional_map_note",
    "google_maps_baseline_source",
    "google_maps_temporal_scope",
    "google_maps_target_date",
    "google_maps_requires_time_confirmation",
    "google_maps_time_note",
]


TLS_CLUSTER_FIELDS = [
    "cluster_id",
    "lat",
    "lon",
    "tls_count",
    "tls_ids",
    "max_pair_distance_m",
    "osm_signal_count",
    "road_names",
    "google_maps_url",
    "google_audit_status",
    "google_audit_note",
    "regional_map_provider",
    "regional_map_url",
    "regional_map_coordinate_system",
    "regional_map_source_coordinate_system",
    "regional_map_audit_status",
    "regional_map_note",
    "google_maps_baseline_source",
    "google_maps_temporal_scope",
    "google_maps_target_date",
    "google_maps_requires_time_confirmation",
    "google_maps_time_note",
]


def _write_csv(path: Path, rows: list[Mapping[str, Any]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def audit_tls(
    *,
    net_file: Path,
    output_dir: Path,
    prefix: str = "sumo_tls_audit",
    osm_file: Path | None = None,
    min_connections: int = 1,
    cluster_radius_m: float = 60.0,
    google_maps_temporal_scope: str = "unspecified",
    google_maps_target_date: str | None = None,
) -> dict[str, Any]:
    try:
        google_maps_baseline = google_maps_baseline_fields(
            google_maps_temporal_scope,
            google_maps_target_date,
        )
        rows = extract_tls_candidates(
            net_file=net_file,
            osm_file=osm_file,
            min_connections=min_connections,
            google_maps_temporal_scope=google_maps_temporal_scope,
            google_maps_target_date=google_maps_target_date,
        )
        clusters = cluster_tls_candidates(
            rows,
            radius_m=cluster_radius_m,
            google_maps_temporal_scope=google_maps_temporal_scope,
            google_maps_target_date=google_maps_target_date,
        )
        regional_map_baseline = regional_map_baseline_for_rows(rows)
    except (OSError, ET.ParseError, RuntimeError, ValueError) as exc:
        return _failure(f"{type(exc).__name__}: {exc}")

    candidates_file = output_dir / f"{prefix}_tls_candidates.csv"
    clusters_file = output_dir / f"{prefix}_tls_clusters.csv"
    _write_csv(candidates_file, rows, TLS_CANDIDATE_FIELDS)
    _write_csv(clusters_file, clusters, TLS_CLUSTER_FIELDS)
    return {
        "status": "pass",
        "claim_status": "diagnostic-demo",
        "net_file": str(net_file),
        "osm_file": str(osm_file) if osm_file else None,
        "tls_candidate_count": len(rows),
        "tls_cluster_count": len(clusters),
        "candidates_file": str(candidates_file),
        "clusters_file": str(clusters_file),
        "cluster_radius_m": cluster_radius_m,
        "google_maps_baseline": google_maps_baseline,
        "regional_map_baseline": regional_map_baseline,
        "warnings": (
            ["Google Maps baseline temporal scope is unspecified; ask whether current map or historical target date applies."]
            if google_maps_baseline["google_maps_requires_time_confirmation"] == "yes"
            else []
        ),
    }


def _lane_allows_passenger(lane: ET.Element) -> bool:
    from .osm_access import _permission_set

    return "passenger" in _permission_set(lane.attrib)


def read_net_edges(path: Path) -> tuple[dict[str, EdgeInfo], dict[str, set[str]]]:
    """Read the plain edges of a network and the edges each one connects to, one top-level element at a time.

    A connection counts when both of its edges are plain edges of the network. When an edge follows a
    connection in the file, the connections are read again once every edge is known. An edge without an id
    raises ``KeyError`` after the whole file has parsed, as for a parsed tree.
    """
    edges: dict[str, EdgeInfo] = {}
    connections: dict[str, set[str]] = {}

    def connect(connection: ET.Element) -> None:
        from_edge = connection.attrib.get("from")
        to_edge = connection.attrib.get("to")
        if from_edge in edges and to_edge in edges:
            connections.setdefault(from_edge, set()).add(to_edge)

    failure: KeyError | None = None
    connection_seen = edge_after_connection = False
    for element in DirectChildren(binary_blocks(path)):
        if failure is not None:
            continue
        if element.tag == "connection":
            connection_seen = True
            if not edge_after_connection:
                connect(element)
            continue
        if element.tag != "edge":
            continue
        edge_after_connection |= connection_seen
        try:
            edge_id = element.attrib["id"]
        except KeyError as exc:
            failure = exc
            continue
        if element.attrib.get("function") or edge_id.startswith(":"):
            continue
        params = [
            param.attrib.get("value", "")
            for param in element.findall("param")
            if param.attrib.get("key") in {"name", "bridge:name", "loc_name", "alt_name", "destination"}
            and param.attrib.get("value")
        ]
        if element.attrib.get("name"):
            params.append(element.attrib["name"])
        lanes = element.findall("lane")
        edges[edge_id] = EdgeInfo(
            edge_id=edge_id,
            from_node=element.attrib.get("from", ""),
            to_node=element.attrib.get("to", ""),
            name_values=tuple(params),
            allows_passenger=any(_lane_allows_passenger(lane) for lane in lanes),
        )
    if failure is not None:
        raise failure
    if edge_after_connection:
        connections.clear()
        for element in DirectChildren(binary_blocks(path)):
            if element.tag == "connection":
                connect(element)
    return edges, connections
