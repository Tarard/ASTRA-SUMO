"""Hamburg 15-minute motor-traffic counts of the infrared counting stations as detector and count tables.

Source: Freie und Hansestadt Hamburg, Urban Data Platform, SensorThings service
``HH_STA_Verkehrsdaten_Kfz_Infrarotdetektoren``, layer ``Anzahl_Kfz_Zaehlstelle_15-Min``; Datenlizenz Deutschland
Namensnennung 2.0 (dl-de/by-2-0). A counting station (``Zählstelle``) counts all lanes of one direction of a road
arm, so each becomes one detector that counts its whole edge.

The service names the direction of a station in words such as ``Nord nach Süd``. The second compass word becomes
the heading; it is an eighth of the compass, enough to choose between the two directions of a road. A station
without a direction is the sum of both directions of its arm and is left out. An interval the service has no
observation for is unknown and gets no row.
"""
from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..core.artifact_io import atomic_writer, write_json_atomic
from ..core.hamburg.hamburg_official import SensorThingsClient

SOURCE = "Freie und Hansestadt Hamburg, Verkehrsdaten Kfz Infrarotdetektoren (dl-de/by-2-0)"
API_BASE = "https://iot.hamburg.de/v1.1/"
SERVICE, LAYER = "HH_STA_Verkehrsdaten_Kfz_Infrarotdetektoren", "Anzahl_Kfz_Zaehlstelle_15-Min"
INTERVAL_S = 900
COMPASS = {"nord": 0.0, "nordost": 45.0, "ost": 90.0, "südost": 135.0, "süd": 180.0, "südwest": 225.0, "west": 270.0,
           "nordwest": 315.0}
DETECTOR_FIELDS = ["detector_id", "lon", "lat", "heading_deg", "heading_basis", "station", "arm", "datastream_id"]


def heading_of(direction: str) -> float | None:
    """Compass heading of a direction text such as ``Nord nach Süd``: toward the word after ``nach``."""
    words = [word.strip().lower() for word in direction.split(" nach ")]
    return COMPASS.get(words[1]) if len(words) == 2 else None


def write_hamburg_tables(*, output_dir: Path, bbox: str, window_begin: str, window_end: str,
                         client: SensorThingsClient | None = None) -> dict[str, Any]:
    """Write ``detectors.csv`` and ``counts.csv`` for the counting stations in the bbox and the window.

    ``window_begin`` and ``window_end`` are local times (Europe/Berlin) such as ``2026-12-01T06:00``; second 0 of
    the counts is ``window_begin``. ``bbox`` is ``west,south,east,north`` in WGS84. The requests made are listed
    in ``source.json``.
    """
    output_dir = Path(output_dir).resolve()
    zone = ZoneInfo("Europe/Berlin")
    begin = datetime.fromisoformat(window_begin).replace(tzinfo=zone)
    end = datetime.fromisoformat(window_end).replace(tzinfo=zone)
    # Elapsed seconds: two times of one zone subtract as wall clock, an hour off on the days the clock changes.
    seconds = (end.astimezone(UTC) - begin.astimezone(UTC)).total_seconds()
    if seconds <= 0 or seconds % INTERVAL_S or begin.minute % 15 or begin.second:
        raise ValueError("the window must start on a quarter hour and be a whole number of 15-minute intervals")
    box = [float(part) for part in bbox.split(",")]
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox is west,south,east,north")
    targets = [output_dir / "detectors.csv", output_dir / "counts.csv", output_dir / "source.json"]
    if any(path.exists() for path in targets):
        raise ValueError("output_dir already holds detector or count tables")
    client = client or SensorThingsClient(API_BASE)
    streams, _pages, urls = client.collection("Datastreams", params={
        "$top": 200, "$expand": "Thing($expand=Locations)",
        "$filter": f"properties/serviceName eq '{SERVICE}' and properties/layerName eq '{LAYER}'"})
    detectors: list[dict[str, object]] = []
    counts: list[dict[str, object]] = []
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    without_direction = 0
    for stream in sorted(streams, key=lambda item: int(item["@iot.id"])):
        point = ((stream.get("observedArea") or {}).get("coordinates") or [None, None])[:2]
        if point[0] is None or not (box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]):
            continue
        thing = (stream.get("Thing") or {}).get("properties") or {}
        station = str(thing.get("assetID") or stream["@iot.id"])
        direction = str(thing.get("richtung") or "")
        heading = heading_of(direction)
        if heading is None:  # "Keine Richtung": the sum of both directions of the arm, not the count of one edge
            without_direction += 1
            continue
        detector_id = f"hh_{station}"
        detectors.append({"detector_id": detector_id, "lon": f"{point[0]:.7f}", "lat": f"{point[1]:.7f}",
                          "heading_deg": "" if heading is None else f"{heading:g}", "heading_basis": direction,
                          "station": station, "arm": (stream.get("properties") or {}).get("knotenarm", ""),
                          "datastream_id": stream["@iot.id"]})
        observations, _pages, more = client.collection(f"Datastreams({stream['@iot.id']})/Observations", params={
            "$top": 1000, "$orderby": "phenomenonTime asc", "$select": "phenomenonTime,result",
            "$filter": (f"phenomenonTime ge {begin.astimezone(UTC).strftime(stamp)} and "
                        f"phenomenonTime lt {end.astimezone(UTC).strftime(stamp)}")})
        urls.extend(more)
        for observation in observations:
            start = datetime.fromisoformat(str(observation["phenomenonTime"]).split("/")[0].replace("Z", "+00:00"))
            second = int((start - begin).total_seconds())
            result = observation.get("result")
            if second % INTERVAL_S or not 0 <= second < seconds or isinstance(result, bool) \
                    or not isinstance(result, (int, float)) or result < 0:
                continue  # not a whole interval of the window, or no count
            counts.append({"detector_id": detector_id, "begin": second, "end": second + INTERVAL_S, "count": int(result)})
    if len({row["detector_id"] for row in detectors}) != len(detectors):
        raise ValueError("two datastreams of the layer name the same station")
    if not detectors:
        raise ValueError("no counting station of the service lies in the bbox")
    unique = {(row["detector_id"], row["begin"]): row for row in counts}
    output_dir.mkdir(parents=True, exist_ok=True)
    for path, fields, rows in ((targets[0], DETECTOR_FIELDS, detectors),
                               (targets[1], ["detector_id", "begin", "end", "count"],
                                sorted(unique.values(), key=lambda row: (row["detector_id"], row["begin"])))):
        with atomic_writer(path, mode="w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    expected = len(detectors) * int(seconds // INTERVAL_S)
    report = {"status": "measured", "source": SOURCE, "api_base": API_BASE, "service": SERVICE, "layer": LAYER,
              "retrieved_utc": (datetime.now(UTC) + timedelta(0)).strftime(stamp), "window_begin": window_begin,
              "window_end": window_end, "bbox": bbox, "stations_of_the_service": len(streams),
              "detectors": len(detectors), "stations_without_direction_left_out": without_direction,
              "count_rows": len(unique), "unknown_intervals": expected - len(unique),
              "detectors_csv": str(targets[0]), "counts_csv": str(targets[1]), "source_json": str(targets[2])}
    write_json_atomic(targets[2], {**report, "request_urls": urls})
    return report


FIELD_LAYER, FIELD_INTERVAL_S = "Anzahl_Kfz_Zaehlfeld_5-Min", 300
FIELD_FIELDS = ["detector_id", "lon", "lat", "heading_deg", "lane_use", "signal", "field", "datastream_id"]


def write_hamburg_lane_tables(*, output_dir: Path, bbox: str, window_begin: str, window_end: str,
                              client: SensorThingsClient | None = None) -> dict[str, Any]:
    """Write ``detectors.csv`` and ``counts.csv`` for the count fields in the bbox: one lane each, 5-minute counts.

    A count field (``Zählfeld``, layer ``Anzahl_Kfz_Zaehlfeld_5-Min`` of the same service) is a point on one lane
    at a signalised intersection. The service gives its position, the signal (``knotenName``), the field
    (``assetID``) and, where the city filled it, what the lane is for (``fahrspur``: ``Links``, ``Geradeaus``,
    ``Rechts``), but no direction of travel: ``heading_deg`` stays blank, and the lane must be found by position.
    The service keeps these counts for about eight weeks. Second 0 of the counts is ``window_begin`` (local time, on
    a 5-minute mark); an interval without an observation is unknown and gets no row.
    """
    output_dir = Path(output_dir).resolve()
    zone = ZoneInfo("Europe/Berlin")
    begin = datetime.fromisoformat(window_begin).replace(tzinfo=zone)
    end = datetime.fromisoformat(window_end).replace(tzinfo=zone)
    # Elapsed seconds: two times of one zone subtract as wall clock, an hour off on the days the clock changes.
    seconds = (end.astimezone(UTC) - begin.astimezone(UTC)).total_seconds()
    if seconds <= 0 or seconds % FIELD_INTERVAL_S or begin.minute % 5 or begin.second:
        raise ValueError("the window must start on a 5-minute mark and be a whole number of 5-minute intervals")
    box = [float(part) for part in bbox.split(",")]
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox is west,south,east,north")
    targets = [output_dir / "detectors.csv", output_dir / "counts.csv", output_dir / "source.json"]
    if any(path.exists() for path in targets):
        raise ValueError("output_dir already holds detector or count tables")
    client = client or SensorThingsClient(API_BASE)
    polygon = (f"POLYGON(({box[0]} {box[1]},{box[2]} {box[1]},{box[2]} {box[3]},{box[0]} {box[3]},"
               f"{box[0]} {box[1]}))")
    streams, _pages, urls = client.collection("Datastreams", params={
        "$top": 500, "$orderby": "@iot.id asc",
        "$filter": (f"properties/serviceName eq '{SERVICE}' and properties/layerName eq '{FIELD_LAYER}' and "
                                 f"st_intersects(observedArea,geography'{polygon}')")})
    detectors: list[dict[str, object]] = []
    counts: dict[tuple[str, int], dict[str, object]] = {}
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    # A page boundary can serve a stream twice: one entry per stream.
    for stream in sorted({int(item["@iot.id"]): item for item in streams}.values(), key=lambda item: int(item["@iot.id"])):
        point = ((stream.get("observedArea") or {}).get("coordinates") or [None, None])[:2]
        properties = stream.get("properties") or {}
        signal, field = str(properties.get("knotenName") or ""), str(properties.get("assetID") or "")
        if point[0] is None or not signal or not field or not (box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]):
            continue
        detector_id = f"hhf_{signal}_{field.replace('.', '-')}"
        detectors.append({"detector_id": detector_id, "lon": f"{point[0]:.7f}", "lat": f"{point[1]:.7f}", "heading_deg": "",
                          "lane_use": str(properties.get("fahrspur") or ""), "signal": signal, "field": field,
                          "datastream_id": stream["@iot.id"]})
        observations, _pages, more = client.collection(f"Datastreams({stream['@iot.id']})/Observations", params={
            "$top": 10000, "$orderby": "phenomenonTime asc", "$select": "phenomenonTime,result",
            "$filter": (f"phenomenonTime ge {begin.astimezone(UTC).strftime(stamp)} and "
                        f"phenomenonTime lt {end.astimezone(UTC).strftime(stamp)}")})
        urls.extend(more)
        for observation in observations:
            start = datetime.fromisoformat(str(observation["phenomenonTime"]).split("/")[0].replace("Z", "+00:00"))
            second = int((start - begin).total_seconds())
            result = observation.get("result")
            if second % FIELD_INTERVAL_S or not 0 <= second < seconds or isinstance(result, bool) \
                    or not isinstance(result, (int, float)) or result < 0:
                continue
            # The service holds a few observations twice; the later one is the corrected value.
            counts[(detector_id, second)] = {"detector_id": detector_id, "begin": second, "end": second + FIELD_INTERVAL_S,
                                             "count": int(result)}
    if len({row["detector_id"] for row in detectors}) != len(detectors):
        raise ValueError("two datastreams of the layer name the same count field")
    if not detectors:
        raise ValueError("no count field of the service lies in the bbox")
    output_dir.mkdir(parents=True, exist_ok=True)
    for path, fields, rows in ((targets[0], FIELD_FIELDS, detectors),
                               (targets[1], ["detector_id", "begin", "end", "count"],
                                sorted(counts.values(), key=lambda row: (row["detector_id"], row["begin"])))):
        with atomic_writer(path, mode="w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    expected = len(detectors) * int(seconds // FIELD_INTERVAL_S)
    with_counts = len({key[0] for key in counts})
    report = {"status": "measured", "source": SOURCE, "api_base": API_BASE, "service": SERVICE, "layer": FIELD_LAYER,
              "retrieved_utc": datetime.now(UTC).strftime(stamp), "window_begin": window_begin, "window_end": window_end,
              "bbox": bbox, "detectors": len(detectors), "detectors_with_counts": with_counts,
              "detectors_with_a_lane_use": sum(bool(row["lane_use"]) for row in detectors),
              "count_rows": len(counts), "unknown_intervals": expected - len(counts),
              "claim_boundary": "A count field counts one lane. A detector without lane_index is bound to every lane "
                                "of its edge: give each field its edge and lane before a twin uses these tables.",
              "detectors_csv": str(targets[0]), "counts_csv": str(targets[1]), "source_json": str(targets[2])}
    write_json_atomic(targets[2], {**report, "request_urls": urls})
    return report
