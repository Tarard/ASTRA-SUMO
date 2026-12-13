"""Paris hourly motor-traffic counts of the permanent loop detectors as detector and count tables.

Source: Ville de Paris, Direction de la Voirie et des Déplacements, dataset ``comptages-routiers-permanents``
("Comptage routier - Données trafic issues des capteurs permanents") on opendata.paris.fr; Open Database License
(ODbL), as the dataset metadata states. It holds about the last 13 months, updated daily for the day before. One
record is one hour of one counted arc (``iu_ac``) between an upstream (``amont``) and a downstream (``aval``) node,
so each arc becomes one detector that counts its whole edge.

Checked on the service, December 2026:

- ``t_1h`` is the end of the counted hour, as the metadata says ("fin de la période d'élaboration"), and a true
  instant: the newest record of a daily update is stamped 00:00 Europe/Paris, and the night minimum stays at the
  same local hour in summer and winter. The count of ``t_1h`` therefore covers the hour before it.
- The coordinates of ``geo_shape`` run from the upstream to the downstream node, the direction of travel. In the
  geographic reference of the arcs (``referentiel-comptages-routiers``, 3,739 arcs, same geometry) the first point
  of an arc lies at the ends of the other arcs of its upstream node and the last point at those of its downstream
  node for 3,419 of the 3,436 arcs whose nodes a neighbour locates; 1,343 of 1,359 pairs of arcs between the same
  two nodes in opposite order have opposite geometry; Rue de Rivoli runs west and Boulevard Saint-Germain east, as
  their one-way traffic does. ``heading_deg`` is the bearing of the arc at half its length. About 15 arcs of the
  reference contradict their node labels, so a heading is evidence for the detector mapping, not a survey.
- ``etat_barre`` is ``Ouvert``, ``Barré`` (closed) or ``Invalide``. An invalid hour never carried a flow and gets
  no row. A closed arc can still report a flow, which is a count and is kept; ``count_rows_arc_closed`` says how
  many. ``etat_trafic`` classifies the occupancy, not the validity of the flow, and is not used. A null ``q`` is
  unknown and gets no row. ``q`` is not always whole (about 3 % of the flows of a day) and is rounded.
- The ``records`` endpoint returns at most 100 records per request and nothing beyond offset 10,000, so the
  adapter makes one request to the ``exports/json`` endpoint, filtered by the service to the bbox and the window.
"""
from __future__ import annotations

import csv
import gzip
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from ..core.artifact_io import atomic_writer, write_json_atomic

SOURCE = ("Ville de Paris, Direction de la Voirie et des Déplacements, Comptage routier - Données trafic issues "
          "des capteurs permanents (ODbL)")
LICENCE, LICENCE_URL = "Open Database License (ODbL)", "http://opendatacommons.org/licenses/odbl/"
PUBLISHER = "Direction de la Voirie et des Déplacements - Ville de Paris"
API_BASE = "https://opendata.paris.fr/api/explore/v2.1/catalog/datasets/"
DATASET = "comptages-routiers-permanents"
INTERVAL_S = 3600
SELECT = "iu_ac,libelle,t_1h,q,etat_barre,libelle_nd_amont,libelle_nd_aval,geo_point_2d,geo_shape"
DETECTOR_FIELDS = ["detector_id", "lon", "lat", "heading_deg", "heading_basis", "arc", "arc_name", "upstream_node",
                   "downstream_node"]


class OpendatasoftClient:
    """Reads a whole filtered dataset from the export endpoint of an Opendatasoft Explore API v2.1."""

    def __init__(self, base_url: str = API_BASE, *, timeout_seconds: float = 300.0) -> None:
        if not base_url.startswith("https://"):
            raise ValueError("base_url must be an absolute HTTPS URL")
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout_seconds = timeout_seconds

    def export(self, dataset: str, *, params: dict[str, str]) -> tuple[list[dict[str, Any]], list[str]]:
        url = f"{self.base_url}{dataset}/exports/json?{urlencode(params)}"
        request = Request(url, headers={"Accept": "application/json", "Accept-Encoding": "gzip",
                                        "User-Agent": "ASTRA-SUMO/1.0"})
        with urlopen(request, timeout=self.timeout_seconds) as response:
            payload = response.read()
            if response.headers.get("Content-Encoding") == "gzip":
                payload = gzip.decompress(payload)
        rows = json.loads(payload.decode("utf-8"))
        if not isinstance(rows, list):
            raise ValueError(f"the export is not a list of records: {url}")
        return rows, [url]


def middle_and_heading(line: list[list[float]]) -> tuple[float, float, float] | None:
    """Lon, lat and compass heading at half the length of a line that runs in the direction of travel."""
    steps = []
    for (lon, lat), (to_lon, to_lat) in zip(line, line[1:]):
        east, north = (to_lon - lon) * math.cos(math.radians(lat)), to_lat - lat
        if east or north:
            steps.append((lon, lat, to_lon, to_lat, math.hypot(east, north), math.degrees(math.atan2(east, north)) % 360.0))
    remaining = sum(step[4] for step in steps) / 2.0
    for lon, lat, to_lon, to_lat, length, heading in steps:
        if remaining <= length:
            share = remaining / length
            return lon + share * (to_lon - lon), lat + share * (to_lat - lat), heading
        remaining -= length
    return None


def write_paris_tables(*, output_dir: Path, bbox: str, window_begin: str, window_end: str,
                       client: OpendatasoftClient | None = None) -> dict[str, Any]:
    """Write ``detectors.csv`` and ``counts.csv`` for the counted arcs in the bbox and the hours in the window.

    ``window_begin`` and ``window_end`` are local times (Europe/Paris) on a full hour such as ``2026-11-24T00:00``;
    second 0 of the counts is ``window_begin``. ``bbox`` is ``west,south,east,north`` in WGS84 and selects the arcs
    by their ``geo_point_2d``. The request made is listed in ``source.json``.
    """
    output_dir = Path(output_dir).resolve()
    zone = ZoneInfo("Europe/Paris")
    begin = datetime.fromisoformat(window_begin).replace(tzinfo=zone).astimezone(UTC)
    end = datetime.fromisoformat(window_end).replace(tzinfo=zone).astimezone(UTC)
    seconds = (end - begin).total_seconds()
    if seconds <= 0 or seconds % INTERVAL_S or begin.minute or begin.second:
        raise ValueError("the window must start on a full hour and be a whole number of hours")
    box = [float(part) for part in bbox.split(",")]
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox is west,south,east,north")
    targets = [output_dir / "detectors.csv", output_dir / "counts.csv", output_dir / "source.json"]
    if any(path.exists() for path in targets):
        raise ValueError("output_dir already holds detector or count tables")
    client = client or OpendatasoftClient(API_BASE)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    # t_1h is the end of its hour: the hours of the window are stamped after its begin, up to its end.
    records, urls = client.export(DATASET, params={
        "select": SELECT, "timezone": "UTC", "order_by": "iu_ac,t_1h",
        "where": (f"in_bbox(geo_point_2d, {box[1]:.7f}, {box[0]:.7f}, {box[3]:.7f}, {box[2]:.7f}) and "
                  f"t_1h > date'{begin.strftime(stamp)}' and t_1h <= date'{end.strftime(stamp)}'")})
    detectors: dict[str, dict[str, object]] = {}
    counts: dict[tuple[str, int], dict[str, object]] = {}
    without_geometry: set[str] = set()
    invalid_hours = closed = 0
    for record in records:
        point = record.get("geo_point_2d") or {}
        if point.get("lon") is None or not (box[0] <= point["lon"] <= box[2] and box[1] <= point["lat"] <= box[3]):
            continue
        arc = str(record["iu_ac"])
        detector_id = f"paris_{arc}"
        if detector_id not in detectors:
            geometry = (record.get("geo_shape") or {}).get("geometry") or {}
            middle = middle_and_heading(geometry.get("coordinates") or []) if geometry.get("type") == "LineString" else None
            if middle is None:  # no line, no direction of travel: the mapping could not tell the two directions apart
                without_geometry.add(arc)
                continue
            detectors[detector_id] = {
                "detector_id": detector_id, "lon": f"{middle[0]:.7f}", "lat": f"{middle[1]:.7f}",
                "heading_deg": f"{middle[2]:.1f}", "heading_basis": "arc geometry, upstream to downstream node",
                "arc": arc, "arc_name": record.get("libelle") or "",
                "upstream_node": record.get("libelle_nd_amont") or "",
                "downstream_node": record.get("libelle_nd_aval") or ""}
        second = int((datetime.fromisoformat(str(record["t_1h"])) - begin).total_seconds()) - INTERVAL_S
        flow = record.get("q")
        state = record.get("etat_barre")
        if state == "Invalide":
            invalid_hours += 1
        if second % INTERVAL_S or not 0 <= second < seconds or state == "Invalide" or isinstance(flow, bool) \
                or not isinstance(flow, (int, float)) or flow < 0:
            continue  # not an hour of the window, or no count
        closed += state == "Barré" and (detector_id, second) not in counts
        counts[detector_id, second] = {"detector_id": detector_id, "begin": second, "end": second + INTERVAL_S,
                                       "count": round(flow)}
    if not detectors:
        raise ValueError("no counted arc of the dataset lies in the bbox and window")
    output_dir.mkdir(parents=True, exist_ok=True)
    for path, fields, rows in ((targets[0], DETECTOR_FIELDS, sorted(detectors.values(), key=lambda row: row["detector_id"])),
                               (targets[1], ["detector_id", "begin", "end", "count"],
                                sorted(counts.values(), key=lambda row: (row["detector_id"], row["begin"])))):
        with atomic_writer(path, mode="w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    expected = len(detectors) * int(seconds // INTERVAL_S)
    report = {"status": "measured", "source": SOURCE, "licence": LICENCE, "licence_url": LICENCE_URL,
              "publisher": PUBLISHER, "api_base": API_BASE, "dataset": DATASET,
              "retrieved_utc": datetime.now(UTC).strftime(stamp), "window_begin": window_begin,
              "window_end": window_end, "bbox": bbox, "interval_s": INTERVAL_S,
              "timestamp_basis": "t_1h is the end of the counted hour",
              "heading_basis": "geo_shape runs from the upstream to the downstream node",
              "records_of_the_request": len(records), "detectors": len(detectors),
              "arcs_without_geometry_left_out": len(without_geometry), "count_rows": len(counts),
              "detectors_without_count": len(detectors) - len({key[0] for key in counts}),
              "count_rows_arc_closed": closed, "hours_marked_invalid": invalid_hours,
              "unknown_intervals": expected - len(counts),
              "detectors_csv": str(targets[0]), "counts_csv": str(targets[1]), "source_json": str(targets[2])}
    write_json_atomic(targets[2], {**report, "request_urls": urls})
    return report
