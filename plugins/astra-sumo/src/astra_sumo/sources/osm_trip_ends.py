"""Where trips of a day begin and end, for any city: floor area of homes and of everything else, from OpenStreetMap.

Source: an OpenStreetMap extract (© OpenStreetMap contributors, Open Database License), such as the regional ``.osm.pbf``
files of download.geofabrik.de. Nothing is fetched here.

Every building in the box gives its footprint times its storeys to one 100 m cell. The home side of a trip gets the
floor area of homes, the activity side that of offices, shops, schools, industry and other places people go to:

- the ``building`` value decides where it names a use (``apartments``, ``office``); sheds, garages and roofs count
  for neither;
- a building without a use (``building=yes``) takes that of its own shop, office or amenity tag, else that of the
  land use around it, else half of each side;
- a shop, office or place such as a restaurant or a surgery mapped as a point inside a home turns one storey of that
  home into activity area;
- a building without ``building:levels`` gets the median storeys of the box's buildings of the same side.

Floor area is a stand-in for trips, not a count of them: a square metre of a supermarket draws more trips than one of
a warehouse. The table holds relative weights; ``source.json`` says how much of the area rests on which rule.
"""
from __future__ import annotations

import csv
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from typing import Any, NamedTuple

from pyproj import Transformer

from ..core.artifact_io import atomic_writer, write_json_atomic
from ..core.digests import file_sha256

SOURCE = "OpenStreetMap contributors (ODbL)"
LICENCE_URL = "https://www.openstreetmap.org/copyright"
CELL_M = 100
MAX_LEVELS = 60
FALLBACK_LEVELS = 1.0  # only where no building of the box states its storeys
FIELDS = ["place_id", "lon", "lat", "size_m", "origin_weight", "destination_weight", "source"]

HOMES = {"apartments", "residential", "house", "detached", "semidetached_house", "terrace", "dormitory", "bungalow",
         "farm", "houseboat", "static_caravan", "cabin"}
NO_TRIPS = {"roof", "shed", "garage", "garages", "carport", "hut", "service", "parking", "bridge", "ship", "construction",
            "toilets", "ruins", "greenhouse", "transformer_tower", "water_tower", "storage_tank", "silo", "no", "wall",
            "collapsed", "container", "tower", "bunker", "gatehouse", "elevator", "stairs", "sty", "stable", "barn"}
UNNAMED = {"yes", "", "building", "block", "tower_block", "mixed", "mixed_use"}
HOME_LAND, ACTIVITY_LAND = {"residential"}, {"commercial", "retail", "industrial", "institutional", "education", "port"}
# Amenities that are street furniture or parking, not places people travel to.
FURNITURE = {"bench", "bicycle_parking", "waste_basket", "vending_machine", "parking_entrance", "parking",
             "parking_space", "charging_station", "post_box", "atm", "recycling", "clock", "bicycle_rental", "toilets",
             "drinking_water", "telephone", "shelter", "waste_disposal", "motorcycle_parking", "fountain", "taxi",
             "car_sharing", "grit_bin", "hunting_stand", "parcel_locker", "letter_box", "bbq", "loading_dock"}


class _Building(NamedTuple):
    shape: Any
    use: str  # home, activity, open (nothing on the building says)
    levels: float | None


def _levels(value: str | None) -> float | None:
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return number if 0 < number <= MAX_LEVELS else None


def _visited(tags: Any) -> bool:
    amenity = tags.get("amenity")
    return bool(tags.get("shop") not in (None, "vacant", "no") or tags.get("office") not in (None, "vacant", "no")
                or (amenity and amenity not in FURNITURE) or tags.get("tourism") in {"hotel", "museum", "hostel"})


def _use(tags: Any) -> str | None:
    kind = tags.get("building")
    if kind in NO_TRIPS:
        return None
    if kind in HOMES:
        return "home"
    if kind not in UNNAMED or _visited(tags):
        return "activity"
    return "open"


def _read(osm_file: Path, box: list[float], project: Any) -> tuple[list[_Building], list[tuple[Any, str]], list[Any]]:
    """Buildings, land-use areas and visited points of the box, in metres."""
    import osmium
    import shapely
    from shapely.geometry import Point

    factory = osmium.geom.WKBFactory()
    buildings, land, points = [], [], []
    keys = osmium.filter.KeyFilter("building", "landuse", "shop", "office", "amenity")
    reader = osmium.FileProcessor(str(osm_file)).with_areas(osmium.filter.KeyFilter("building", "landuse")).with_filter(keys)
    for item in reader:
        if item.is_node():
            if _visited(item.tags) and box[0] <= item.location.lon <= box[2] and box[1] <= item.location.lat <= box[3]:
                points.append(Point(*project(item.location.lon, item.location.lat)))
            continue
        if not item.is_area():
            continue
        is_building, use_of_land = "building" in item.tags, item.tags.get("landuse")
        if not is_building and use_of_land not in HOME_LAND | ACTIVITY_LAND:
            continue
        try:
            degrees = shapely.from_wkb(factory.create_multipolygon(item), on_invalid="fix")
        except RuntimeError:  # an area whose ring does not close
            continue
        west, south, east, north = degrees.bounds
        if east < box[0] or west > box[2] or north < box[1] or south > box[3]:
            continue
        shape = shapely.transform(degrees, lambda xy: project(xy[:, 0], xy[:, 1]), interleaved=True)
        if is_building:
            middle = degrees.centroid
            use = _use(item.tags)
            if use and box[0] <= middle.x <= box[2] and box[1] <= middle.y <= box[3]:
                buildings.append(_Building(shape, use, _levels(item.tags.get("building:levels"))))
        else:
            land.append((shape, "home" if use_of_land in HOME_LAND else "activity"))
    return buildings, land, points


def write_osm_trip_ends(*, osm_file: Path, output_dir: Path, bbox: str) -> dict[str, Any]:
    """Write ``trip-ends.csv``: per 100 m cell the floor area (m2) of homes and of places people go to.

    ``origin_weight`` is the home side of a trip and ``destination_weight`` the activity side; over a whole day most
    trips run both ways. A cell without any building has no row. ``bbox`` is ``west,south,east,north`` in WGS84.
    """
    import numpy as np
    from shapely import STRtree

    osm_file, output_dir = Path(osm_file).resolve(strict=True), Path(output_dir).resolve()
    box = [float(part) for part in bbox.split(",")]
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox is west,south,east,north")
    targets = [output_dir / "trip-ends.csv", output_dir / "source.json"]
    if any(path.exists() for path in targets):
        raise ValueError("output_dir already holds a trip-end table")
    zone = int(((box[0] + box[2]) / 2 + 180) // 6) + 1
    crs = f"EPSG:{(32600 if box[1] + box[3] >= 0 else 32700) + zone}"
    forward = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    back = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)

    def project(lon: Any, lat: Any) -> Any:
        x, y = forward.transform(lon, lat)
        return np.column_stack([x, y]) if isinstance(x, np.ndarray) else (x, y)

    buildings, land, points = _read(osm_file, box, project)
    if not buildings:
        raise ValueError("no building of the extract that people live in or go to lies in the bbox")
    land_tree = STRtree([shape for shape, _ in land]) if land else None
    building_tree = STRtree([building.shape for building in buildings])
    holds_place = {int(index) for point in points for index in building_tree.query(point, predicate="intersects")}
    stated: dict[str, list[float]] = defaultdict(list)
    for building in buildings:
        if building.levels:
            stated[building.use].append(building.levels)
    every = [level for levels in stated.values() for level in levels]
    usual = {use: median(stated[use]) if len(stated[use]) >= 20 else median(every) if every else FALLBACK_LEVELS
             for use in ("home", "activity", "open")}
    cells: dict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0, 0.0])
    basis: Counter[str] = Counter()
    for index, building in enumerate(buildings):
        footprint, middle = building.shape.area, building.shape.centroid
        floor = footprint * (building.levels or usual[building.use])
        use, rule = building.use, "building_tag"
        if use == "open":
            around = [] if land_tree is None else [land[i][1] for i in land_tree.query(middle, predicate="intersects")]
            use, rule = (around[0], "land_use") if len(set(around)) == 1 else ("half", "half_of_each")
        home = {"home": floor, "activity": 0.0, "half": floor / 2}[use]
        if index in holds_place and home:
            home -= min(home, footprint)
        basis[rule] += floor
        basis["storeys_not_stated"] += 0 if building.levels else floor
        cell = cells[math.floor(middle.x / CELL_M), math.floor(middle.y / CELL_M)]
        cell[0] += home
        cell[1] += floor - home
    output_dir.mkdir(parents=True, exist_ok=True)
    with atomic_writer(targets[0], mode="w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        for (column, row), (home, activity) in sorted(cells.items()):
            lon, lat = back.transform((column + 0.5) * CELL_M, (row + 0.5) * CELL_M)
            writer.writerow({"place_id": f"osm_{column}_{row}", "lon": f"{lon:.7f}", "lat": f"{lat:.7f}", "size_m": CELL_M,
                             "origin_weight": f"{home:.0f}", "destination_weight": f"{activity:.0f}",
                             "source": "osm floor area m2"})
    total = sum(home + activity for home, activity in cells.values())
    report = {"status": "measured", "source": SOURCE, "licence_url": LICENCE_URL, "osm_file": str(osm_file),
              "osm_sha256": file_sha256(osm_file), "bbox": bbox, "cell_crs": crs,
              "written_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "buildings": len(buildings), "cells": len(cells),
              "home_floor_m2": round(sum(cell[0] for cell in cells.values())),
              "activity_floor_m2": round(sum(cell[1] for cell in cells.values())),
              "share_of_floor_area": {key: round(basis[key] / total, 3)
                                      for key in ("building_tag", "land_use", "half_of_each", "storeys_not_stated")},
              "usual_storeys": usual, "shares_measurements": "none: no traffic count is in it",
              "claim_boundary": "Floor area stands in for trips; it is not a count of them.",
              "trip_ends_csv": str(targets[0]), "source_json": str(targets[1])}
    write_json_atomic(targets[1], report)
    return report
