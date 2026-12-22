"""Paris hourly counts of motor vehicles by thermal cameras, as detector and count tables.

Source: Ville de Paris, dataset ``comptage-multimodal-comptages`` ("Comptage multimodal (Vélo, Trottinette, 2RM, VL, PL,
Autobus-car) - Comptages") on opendata.paris.fr; Open Database License (ODbL). A camera counts vehicles by class and
by trajectory, the lane where they enter and leave its view. ``t`` is the begin of the counted hour (field description).

One detector is one direction (``sens``) of one camera with a general traffic lane; its count is the sum of cars, vans,
heavy vehicles and buses over the general lane, the bus lane and the ``Coronapiste`` lane of that direction. The bus lane
belongs to it: on boulevard du Palais about four of five cars drive there (24 Nov 2026). Motorcycles go to a table of
their own, because a loop sees only some of them. ``screened.csv`` lists what is left out and why:

- a camera direction whose lanes counted nothing in any class, bicycles included: the lane is not observed;
- a direction with a bus lane only;
- motor vehicles on a cycle track, with their number;
- an hour in which a lane of the direction has no record: the hour is unknown and gets no row.

A camera is another instrument than the permanent loops of ``paris.py``, not another place: in the box of the example
(2.325,48.850,2.365,48.872) every camera stands on a street section with a loop. It checks a twin independently only
where that loop was not given to the twin.
"""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..core.artifact_io import atomic_writer, write_json_atomic
from .paris import API_BASE, INTERVAL_S, LICENCE, LICENCE_URL, OpendatasoftClient

SOURCE = "Ville de Paris, Comptage multimodal - Comptages (thermal cameras, ODbL)"
DATASET = "comptage-multimodal-comptages"
SELECT = "id_trajectoire,id_site,label,t,mode,nb_usagers,voie,sens,coordonnees_geo"
GENERAL, BUS_LANE, CORONA, CYCLE = "Voie de circulation générale", "Voie Bus", "Coronapiste", "Piste cyclable"
MOTOR = {"Véhicules légers < 3,5t", "van", "Véhicules lourds > 3,5t", "Autobus et autocars"}
MOTORCYCLES = "2 roues motorisées"
POINTS = {"N": 0, "NE": 45, "E": 90, "SE": 135, "S": 180, "SO": 225, "O": 270, "NO": 315}
DETECTOR_FIELDS = ["detector_id", "lon", "lat", "heading_deg", "heading_basis", "site", "site_name", "direction", "lanes"]


def write_paris_camera_tables(*, output_dir: Path, bbox: str, window_begin: str, window_end: str,
                              client: OpendatasoftClient | None = None) -> dict[str, Any]:
    """Write ``detectors.csv``, ``counts.csv``, ``motorcycles.csv`` and ``screened.csv`` for the cameras in the bbox.

    ``window_begin`` and ``window_end`` are local times (Europe/Paris) on a full hour; second 0 of the counts is
    ``window_begin``. ``heading_deg`` is the compass point the city names for the direction, up to 45 degrees off.
    """
    output_dir, zone = Path(output_dir).resolve(), ZoneInfo("Europe/Paris")
    begin = datetime.fromisoformat(window_begin).replace(tzinfo=zone).astimezone(UTC)
    end = datetime.fromisoformat(window_end).replace(tzinfo=zone).astimezone(UTC)
    seconds = (end - begin).total_seconds()
    if seconds <= 0 or seconds % INTERVAL_S or begin.minute or begin.second:
        raise ValueError("the window must start on a full hour and be a whole number of hours")
    box = [float(part) for part in bbox.split(",")]
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox is west,south,east,north")
    names = ["detectors.csv", "counts.csv", "motorcycles.csv", "screened.csv", "source.json"]
    targets = [output_dir / name for name in names]
    if any(path.exists() for path in targets):
        raise ValueError("output_dir already holds camera tables")
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    records, urls = (client or OpendatasoftClient(API_BASE)).export(DATASET, params={
        "select": SELECT, "timezone": "UTC", "order_by": "id_trajectoire,t",
        "where": (f"in_bbox(coordonnees_geo, {box[1]:.7f}, {box[0]:.7f}, {box[3]:.7f}, {box[2]:.7f}) and "
                  f"t >= date'{begin.strftime(stamp)}' and t < date'{end.strftime(stamp)}'")})
    directions: dict[tuple[str, str], dict[str, Any]] = {}
    for record in records:
        second = int((datetime.fromisoformat(str(record["t"])) - begin).total_seconds())
        number = record.get("nb_usagers")
        if second % INTERVAL_S or not 0 <= second < seconds or number is None:
            continue
        direction = directions.setdefault((str(record["id_site"]), str(record["sens"])), {
            "label": record.get("label") or "", "point": record["coordonnees_geo"],
            "lanes": defaultdict(lambda: defaultdict(dict))})
        # One hour of a trajectory holds one record per class.
        direction["lanes"][record["voie"]][record["id_trajectoire"]].setdefault(second, {})[record["mode"]] = int(number)
    detectors, counts, motorcycles, screened = [], [], [], []
    for (site, sens), direction in sorted(directions.items()):
        lanes, detector_id = direction["lanes"], f"paris_camera_{site}_{sens}"

        def leave_out(what: str, reason: str, vehicles: object = "") -> None:
            screened.append({"detector_id": detector_id, "site_name": direction["label"], "what": what, "reason": reason,
                             "motor_vehicles": vehicles})

        if GENERAL not in lanes:
            if BUS_LANE in lanes:
                leave_out("direction", "bus_lane_only", _total(lanes[BUS_LANE]))
            continue
        if not any(number for paths in lanes.values() for hours in paths.values() for modes in hours.values()
                   for number in modes.values()):
            leave_out("direction", "nothing_counted_in_any_class")
            continue
        heading = POINTS.get(sens.split("-")[-1])
        if heading is None:
            leave_out("direction", "direction_not_stated")
            continue
        used = [lane for lane in (GENERAL, BUS_LANE, CORONA) if lane in lanes]
        paths = [hours for lane in used for hours in lanes[lane].values()]
        if CYCLE in lanes and (on_track := _total(lanes[CYCLE])):
            leave_out(CYCLE, "motor_vehicles_on_a_cycle_track", on_track)
        rows = 0
        for second in range(0, int(seconds), INTERVAL_S):
            if any(second not in hours for hours in paths):
                leave_out(f"hour from second {second}", "a_lane_has_no_record")
                continue
            hour = {"detector_id": detector_id, "begin": second, "end": second + INTERVAL_S}
            counts.append({**hour, "count": sum(hours[second].get(mode, 0) for hours in paths for mode in MOTOR)})
            motorcycles.append({**hour, "count": sum(hours[second].get(MOTORCYCLES, 0) for hours in paths)})
            rows += 1
        if rows:
            point = direction["point"]
            detectors.append({"detector_id": detector_id, "lon": f"{point['lon']:.7f}", "lat": f"{point['lat']:.7f}",
                              "heading_deg": heading, "heading_basis": "compass point named by the city", "site": site,
                              "site_name": direction["label"], "direction": sens, "lanes": "; ".join(used)})
    if not detectors:
        raise ValueError("no camera with a general traffic lane counted in the bbox and window")
    output_dir.mkdir(parents=True, exist_ok=True)
    count_fields = ["detector_id", "begin", "end", "count"]
    for path, fields, table in ((targets[0], DETECTOR_FIELDS, detectors), (targets[1], count_fields, counts),
                                (targets[2], count_fields, motorcycles),
                                (targets[3], ["detector_id", "site_name", "what", "reason", "motor_vehicles"], screened)):
        with atomic_writer(path, mode="w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(table)
    report = {"status": "measured", "source": SOURCE, "licence": LICENCE, "licence_url": LICENCE_URL,
              "api_base": API_BASE, "dataset": DATASET, "retrieved_utc": datetime.now(UTC).strftime(stamp),
              "window_begin": window_begin, "window_end": window_end, "bbox": bbox, "interval_s": INTERVAL_S,
              "timestamp_basis": "t is the begin of the counted hour", "detectors": len(detectors),
              "count_rows": len(counts), "screened": len(screened),
              "shares_measurements": "Another instrument than the permanent loops, often on the same street section.",
              "detectors_csv": str(targets[0]), "counts_csv": str(targets[1]), "motorcycles_csv": str(targets[2]),
              "screened_csv": str(targets[3]), "source_json": str(targets[4])}
    write_json_atomic(targets[4], {**report, "request_urls": urls})
    return report


def _total(paths: dict[str, dict[int, dict[str, int]]]) -> int:
    return sum(number for hours in paths.values() for modes in hours.values() for mode, number in modes.items() if mode in MOTOR)
