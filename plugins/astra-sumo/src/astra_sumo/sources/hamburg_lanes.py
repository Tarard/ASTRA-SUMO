"""Hamburg's signalised intersections lane by lane: which car lane at a stop line leads where.

Source: Freie und Hansestadt Hamburg, Urban Data Platform, SensorThings service ``HH_STA_traffic_lights``;
Datenlizenz Deutschland Namensnennung 2.0 (dl-de/by-2-0). A Thing of the service is one connection of an
intersection (``trafficLightsID``): an ingress lane, an egress lane and the path between them as three lines, the
kind of traffic that uses it (``laneType``) and, on its signal datastream, the signal group that controls it.

Each car connection becomes one row of ``movements.csv``: the intersection, the ingress lane, the point of that
lane at the stop line with the heading of travel there, and the point and heading at which the movement leaves
the junction (the end of the path). The ingress line is listed from the stop line upstream, so the heading runs
from its second point to its first. A lane with several connections has several rows.
"""
from __future__ import annotations

import csv
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.artifact_io import atomic_writer, write_json_atomic
from ..core.hamburg.hamburg_official import SensorThingsClient

SOURCE = "Freie und Hansestadt Hamburg, HH_STA_traffic_lights (dl-de/by-2-0)"
API_BASE = "https://tld.iot.hamburg.de/v1.1/"
CAR = "KFZ"
FIELDS = ["intersection", "lane", "lon", "lat", "heading_deg", "exit_lon", "exit_lat", "exit_heading_deg",
          "exit_lane", "signal_group", "connection"]


def _heading(first: list[float], second: list[float]) -> float:
    """Compass heading from one lon/lat point to another a few metres away."""
    east = (second[0] - first[0]) * math.cos(math.radians(first[1]))
    return math.degrees(math.atan2(east, second[1] - first[1])) % 360.0


def write_hamburg_movements(*, output_dir: Path, bbox: str, client: SensorThingsClient | None = None) -> dict[str, Any]:
    """Write ``movements.csv`` for the car connections of the signalised intersections in the bbox.

    ``bbox`` is ``west,south,east,north`` in WGS84; a connection belongs to the bbox when its stop line lies in it.
    The requests made are listed in ``source.json``.
    """
    output_dir = Path(output_dir).resolve()
    box = [float(part) for part in bbox.split(",")]
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox is west,south,east,north")
    targets = [output_dir / "movements.csv", output_dir / "source.json"]
    if any(path.exists() for path in targets):
        raise ValueError("output_dir already holds a movement table")
    client = client or SensorThingsClient(API_BASE)
    polygon = (f"POLYGON(({box[0]} {box[1]},{box[2]} {box[1]},{box[2]} {box[3]},{box[0]} {box[3]},"
               f"{box[0]} {box[1]}))")
    things, _pages, urls = client.collection("Things", params={
        "$top": 200, "$expand": "Locations($select=location),Datastreams($select=properties)",
        "$filter": f"st_intersects(Locations/location,geography'{polygon}')"})
    rows: list[dict[str, object]] = []
    other_traffic = without_lines = outside = 0
    for thing in sorted(things, key=lambda item: int(item["@iot.id"])):
        properties = thing.get("properties") or {}
        if CAR not in str(properties.get("laneType") or ""):
            other_traffic += 1
            continue
        location = ((thing.get("Locations") or [{}])[0].get("location") or {})
        lines = (location.get("geometry") or location).get("coordinates") or []
        if len(lines) != 3 or len(lines[0]) < 2 or len(lines[1]) < 2:
            without_lines += 1
            continue
        ingress, path, _egress = lines
        # The path runs from the stop line to the exit; its last two different points give the heading there.
        before = next((point for point in reversed(path[:-1]) if point[:2] != path[-1][:2]), None)
        if before is None:
            without_lines += 1
            continue
        if not (box[0] <= ingress[0][0] <= box[2] and box[1] <= ingress[0][1] <= box[3]):
            outside += 1
            continue
        group = next((str((stream.get("properties") or {}).get("signalGroupID") or "")
                      for stream in thing.get("Datastreams") or ()
                      if (stream.get("properties") or {}).get("layerName") == "primary_signal"), "")
        rows.append({"intersection": str(properties.get("trafficLightsID") or ""),
                     "lane": str(properties.get("ingressLaneID") or ""),
                     "lon": f"{ingress[0][0]:.7f}", "lat": f"{ingress[0][1]:.7f}",
                     "heading_deg": f"{_heading(ingress[1], ingress[0]):.1f}",
                     "exit_lon": f"{path[-1][0]:.7f}", "exit_lat": f"{path[-1][1]:.7f}",
                     "exit_heading_deg": f"{_heading(before, path[-1]):.1f}",
                     "exit_lane": str(properties.get("egressLaneID") or ""), "signal_group": group,
                     "connection": str(thing.get("name") or "")})
    if not rows:
        raise ValueError("no car connection of the service has its stop line in the bbox")
    rows.sort(key=lambda row: (str(row["intersection"]), str(row["lane"]), str(row["connection"])))
    output_dir.mkdir(parents=True, exist_ok=True)
    with atomic_writer(targets[0], mode="w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    report = {"status": "measured", "source": SOURCE, "api_base": API_BASE, "bbox": bbox,
              "retrieved_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "connections_of_the_service_in_the_area": len(things), "car_movements": len(rows),
              "intersections": len({row["intersection"] for row in rows}),
              "car_lanes": len({(row["intersection"], row["lane"]) for row in rows}),
              "connections_of_other_traffic_left_out": other_traffic,
              "connections_without_three_lines_left_out": without_lines,
              "connections_with_a_stop_line_outside_the_bbox": outside,
              "movements_csv": str(targets[0]), "source_json": str(targets[1])}
    write_json_atomic(targets[1], {**report, "request_urls": urls})
    return report
