"""Stadt Zürich hourly motor-traffic counts as detector and count tables.

Source: "Daten der Verkehrszählung zum motorisierten Individualverkehr (Stundenwerte), seit 2012", Stadt Zürich
Open Data, licence CC0. One row is one hour of one measuring point (``MSID``); ``MessungDatZeit`` is the start of
the hour, coordinates are CH1903+/LV95 (EPSG:2056).

Only hours with ``AnzFahrzeugeStatus`` ``Gemessen`` become counts: an imputed or missing hour is unknown. The file
names the direction of a measuring point in words. ``einwärts`` and ``auswärts`` become a heading toward or away
from the city centre, which decides between the two directions of a road but is not a surveyed bearing; any other
direction text is a street or place the traffic drives toward and goes into ``toward_name`` without a heading.
"""
from __future__ import annotations

import csv
import math
from datetime import datetime
from pathlib import Path
from typing import Any

from pyproj import Transformer

from ..core.artifact_io import atomic_writer, write_json_atomic
from ..core.digests import file_sha256

SOURCE = "Stadt Zürich Open Data, Verkehrszählung MIV Stundenwerte (CC0)"
# Paradeplatz: the reference point for einwärts (toward) and auswärts (away).
CITY_CENTRE_LON_LAT = (8.5389, 47.3697)
DETECTOR_FIELDS = ["detector_id", "lon", "lat", "heading_deg", "heading_basis", "toward_name", "direction_name", "site_id",
                   "site_name", "street", "source_detector_count"]


def _bearing(lon: float, lat: float, to_lon: float, to_lat: float) -> float:
    east = (to_lon - lon) * math.cos(math.radians(lat))
    return math.degrees(math.atan2(east, to_lat - lat)) % 360.0


def write_zurich_tables(*, counts_file: Path, output_dir: Path, window_begin: str, window_end: str,
                        bbox: str | None = None) -> dict[str, Any]:
    """Write ``detectors.csv``, ``counts.csv`` and ``source.json`` for the measuring points in the bbox and the hours in the window.

    ``window_begin`` and ``window_end`` are local times such as ``2026-10-20T06:00``; second 0 of the counts is
    ``window_begin``. ``bbox`` is ``west,south,east,north`` in WGS84.
    """
    counts_file = Path(counts_file).resolve(strict=True)
    output_dir = Path(output_dir).resolve()
    begin, end = datetime.fromisoformat(window_begin), datetime.fromisoformat(window_end)
    if begin.tzinfo is not None or end.tzinfo is not None or end <= begin:
        raise ValueError("window_begin and window_end are local times without an offset, with end after begin")
    box = None if bbox is None else [float(part) for part in bbox.split(",")]
    if box is not None and (len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]):
        raise ValueError("bbox is west,south,east,north")
    targets = [output_dir / "detectors.csv", output_dir / "counts.csv", output_dir / "source.json"]
    if any(path.exists() for path in targets):
        raise ValueError("output_dir already holds detector or count tables")
    to_wgs84 = Transformer.from_crs(2056, 4326, always_xy=True)
    detectors: dict[str, dict[str, object]] = {}
    counts: list[dict[str, object]] = []
    statuses: dict[str, int] = {}
    with counts_file.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            # The local wall-clock time is the text before the UTC offset.
            hour = datetime.fromisoformat(row["MessungDatZeit"][:19])
            if not begin <= hour < end:
                continue
            lon, lat = to_wgs84.transform(float(row["EKoord"]), float(row["NKoord"]))
            if box is not None and not (box[0] <= lon <= box[2] and box[1] <= lat <= box[3]):
                continue
            direction = row["Richtung"].strip()
            heading, basis = "", ""
            if direction in {"einwärts", "auswärts"}:
                toward = _bearing(lon, lat, *CITY_CENTRE_LON_LAT)
                heading = f"{toward if direction == 'einwärts' else (toward + 180.0) % 360.0:.1f}"
                basis = f"{direction}: bearing {'to' if direction == 'einwärts' else 'from'} the city centre"
            detectors.setdefault(row["MSID"], {
                "detector_id": row["MSID"], "lon": f"{lon:.7f}", "lat": f"{lat:.7f}", "heading_deg": heading,
                "heading_basis": basis, "toward_name": "" if heading else direction, "direction_name": direction, "site_id": row["ZSID"],
                "site_name": row["ZSName"], "street": row["Achse"], "source_detector_count": row["AnzDetektoren"]})
            status = row["AnzFahrzeugeStatus"].strip()
            statuses[status] = statuses.get(status, 0) + 1
            if status == "Gemessen":
                second = int((hour - begin).total_seconds())
                counts.append({"detector_id": row["MSID"], "begin": second, "end": second + 3600,
                               "count": int(float(row["AnzFahrzeuge"]))})
    if not detectors:
        raise ValueError("no measuring point of the file lies in the bbox and window")
    output_dir.mkdir(parents=True, exist_ok=True)
    for path, fields, rows in ((targets[0], DETECTOR_FIELDS, sorted(detectors.values(), key=lambda r: r["detector_id"])),
                               (targets[1], ["detector_id", "begin", "end", "count"],
                                sorted(counts, key=lambda r: (r["detector_id"], r["begin"])))):
        with atomic_writer(path, mode="w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    report = {"status": "measured", "source": SOURCE, "source_file": str(counts_file),
            "source_sha256": file_sha256(counts_file), "window_begin": window_begin, "window_end": window_end,
            "bbox": bbox, "detectors": len(detectors),
            "detectors_with_heading": sum(bool(row["heading_deg"]) for row in detectors.values()),
            "count_rows": len(counts), "hours_by_status": statuses, "detectors_csv": str(targets[0]),
            "counts_csv": str(targets[1]), "source_json": str(targets[2])}
    write_json_atomic(targets[2], report)
    return report
