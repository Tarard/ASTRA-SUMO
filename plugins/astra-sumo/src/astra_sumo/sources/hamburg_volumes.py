"""Hamburg's daily road volumes: the city model's volumes per road segment, and the yearly means of its gauges.

Source: Freie und Hansestadt Hamburg, Behörde für Verkehr und Mobilitätswende, datasets ``verkehrsmengen`` and
``verkehrsstaerken`` of the OGC API Features service api.hamburg.de; Datenlizenz Deutschland Namensnennung 2.0
(dl-de/by-2-0; for ``verkehrsmengen`` as stated by the city's transparency portal).

Two tables of one format, one row per value (a missing volume has no row):

- ``prior-volumes.csv``: main roads and motorways 2019, mean over all days, from the city's traffic model. The publisher
  says that counts up to 2019 went into the model and that it does not suit forecasts. A prior, not a measurement.
- ``gauge-volumes.csv``: points on a road where the city counts, latest year whose value the city did not mark as
  unusable, one row for all days and one for weekdays. ``stations`` names the 15-minute counting stations of the
  same cross-section: gauge 0296910 is the sum of stations 0296911 and 0296912. Not independent of them.

Checked on the service, December 2026, box 9.947503,53.540504,10.020347,53.578488 (614 segments, 49 gauges):

- A segment's volume is the total of both directions: 18 gauges at counting stations with a segment within 20 m have
  a median ratio of model to gauge of 1.01 for 2019. A road drawn as two parallel lines carries the total on each of
  them, so parallel lines must not be added (one exception found: Baumwall has half on each line).
- The drawing direction says nothing about the direction of travel.
- Volumes are rounded to thousands, from 4,000 up. A road without a segment has an unknown volume, not a small one.
"""
from __future__ import annotations

import csv
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..core.artifact_io import atomic_writer, write_json_atomic

SOURCE = ("Freie und Hansestadt Hamburg, Behörde für Verkehr und Mobilitätswende, Verkehrsmengen 2019 and "
          "Verkehrsstärken (dl-de/by-2-0)")
API_BASE = "https://api.hamburg.de/datasets/v1/"
MODEL_YEAR = 2019
SEGMENTS = ("verkehrsmengen_dtv_hvs_2019", "verkehrsmengen_dtv_bab_2019")
GAUGES = "verkehrsstaerken_dtv_dtvw"
UNUSABLE = "nicht verwendbar"
FIELDS = ["segment_id", "geometry", "directions", "vehicles_per_day", "day_type", "year", "kind", "stations", "name",
          "source"]


class FeaturesClient:
    """Reads the features of a collection in a bbox from an OGC API Features service, page by page."""

    def __init__(self, base_url: str = API_BASE, *, timeout_seconds: float = 120.0) -> None:
        if not base_url.startswith("https://"):
            raise ValueError("base_url must be an absolute HTTPS URL")
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout_seconds = timeout_seconds

    def features(self, dataset: str, collection: str, bbox: str) -> tuple[list[dict[str, Any]], list[str]]:
        url: str | None = (f"{self.base_url}{dataset}/collections/{collection}/items?"
                           f"{urlencode({'f': 'json', 'limit': 1000, 'bbox': bbox})}")
        found: list[dict[str, Any]] = []
        urls: list[str] = []
        while url:
            if not url.startswith(self.base_url) or url in urls:
                raise ValueError(f"the service names an unexpected next page: {url}")
            request = Request(url, headers={"Accept": "application/geo+json", "User-Agent": "ASTRA-SUMO/1.0"})
            with urlopen(request, timeout=self.timeout_seconds) as response:
                page = json.loads(response.read().decode("utf-8"))
            urls.append(url)
            found += page["features"]
            url = next((link["href"] for link in page.get("links") or () if link.get("rel") == "next"), None)
        return found, urls


def _wkt(geometry: dict[str, Any]) -> list[str]:
    """WKT of a point or of each line of a feature, lon lat in WGS84."""
    kind, points = geometry.get("type"), geometry.get("coordinates") or []
    if kind == "Point":
        return [f"POINT ({points[0]:.7f} {points[1]:.7f})"]
    lines = [points] if kind == "LineString" else points if kind == "MultiLineString" else []
    return ["LINESTRING (" + ", ".join(f"{point[0]:.7f} {point[1]:.7f}" for point in line) + ")"
            for line in lines if len(line) > 1]


def _latest(properties: dict[str, Any], field: str) -> tuple[int, int] | None:
    """The newest year and value of ``field`` (dtv, dtvw) that the city did not mark as unusable."""
    years = sorted((int(match[1]) for key in properties if (match := re.fullmatch(field + r"_(\d{4})", key))), reverse=True)
    for year in years:
        value = properties[f"{field}_{year}"]
        if value and UNUSABLE not in str(properties.get(f"anmerkung_{year}") or ""):
            return year, int(value)
    return None


def write_hamburg_volumes(*, output_dir: Path, bbox: str, client: FeaturesClient | None = None) -> dict[str, Any]:
    """Write ``prior-volumes.csv`` (modelled, per segment) and ``gauge-volumes.csv`` (measured, per gauge).

    ``bbox`` is ``west,south,east,north`` in WGS84; a segment belongs to it when it touches it. The requests made are
    listed in ``source.json``.
    """
    output_dir = Path(output_dir).resolve()
    box = [float(part) for part in bbox.split(",")]
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox is west,south,east,north")
    targets = [output_dir / "prior-volumes.csv", output_dir / "gauge-volumes.csv", output_dir / "source.json"]
    if any(path.exists() for path in targets):
        raise ValueError("output_dir already holds volume tables")
    client = client or FeaturesClient(API_BASE)
    urls: list[str] = []
    segments: list[dict[str, object]] = []
    without_volume = 0
    for collection in SEGMENTS:
        features, requests = client.features("verkehrsmengen", collection, bbox)
        urls += requests
        for feature in sorted(features, key=lambda item: int(item["id"])):
            volume, lines = feature["properties"].get("dtv"), _wkt(feature.get("geometry") or {})
            if not volume or not lines:
                without_volume += 1
                continue
            road = "bab" if "_bab_" in collection else "hvs"
            for index, line in enumerate(lines):
                segments.append({"segment_id": f"{road}_{feature['id']}" + (f"_{index}" if index else ""),
                                 "geometry": line, "directions": "both", "vehicles_per_day": int(volume),
                                 "day_type": "all", "year": MODEL_YEAR, "kind": "modelled", "stations": "", "name": "",
                                 "source": f"hamburg {collection}"})
    gauges: list[dict[str, object]] = []
    features, requests = client.features("verkehrsstaerken", GAUGES, bbox)
    urls += requests
    without_year = 0
    for feature in sorted(features, key=lambda item: str(item["properties"]["zaehlstelle"])):
        properties, gauge = feature["properties"], str(feature["properties"]["zaehlstelle"])
        # The last digit of a station is its direction; 0 stands for the whole cross-section.
        stations = f"{gauge[:-1]}1 {gauge[:-1]}2" if gauge.endswith("0") else gauge
        found = [(day, value) for day, field in (("all", "dtv"), ("weekday", "dtvw")) if (value := _latest(properties, field))]
        without_year += not found
        for day, (year, volume) in found:
            gauges.append({"segment_id": f"gauge_{gauge}_{day}", "geometry": _wkt(feature["geometry"])[0],
                           "directions": "both", "vehicles_per_day": volume, "day_type": day, "year": year,
                           "kind": "measured", "stations": stations, "name": properties.get("bezeichnung") or "",
                           "source": f"hamburg {GAUGES}"})
    if not segments and not gauges:
        raise ValueError("no road volume of the service lies in the bbox")
    output_dir.mkdir(parents=True, exist_ok=True)
    for path, rows in ((targets[0], segments), (targets[1], gauges)):
        with atomic_writer(path, mode="w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
    report = {"status": "measured", "source": SOURCE, "api_base": API_BASE, "bbox": bbox,
              "retrieved_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "segments": len(segments), "segments_without_volume_or_line_left_out": without_volume,
              "gauges": len(features) - without_year, "gauges_without_usable_year_left_out": without_year,
              "shares_measurements": "The modelled volumes used counts up to 2019, among them probably some at today's "
                                     "stations; which ones is not published. The gauges are the city's counting "
                                     "stations: leave a gauge out when one of its stations is held out.",
              "claim_boundary": "Modelled volumes are a prior for demand, never evidence of how close a twin is.",
              "prior_volumes_csv": str(targets[0]), "gauge_volumes_csv": str(targets[1]), "source_json": str(targets[2])}
    write_json_atomic(targets[2], {**report, "request_urls": urls})
    return report
