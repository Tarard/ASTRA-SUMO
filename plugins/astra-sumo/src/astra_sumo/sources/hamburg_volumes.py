"""Hamburg's daily road volumes: the city model's volumes per road segment, and the yearly means of its gauges.

Source: Freie und Hansestadt Hamburg, Behörde für Verkehr und Mobilitätswende, datasets ``verkehrsmengen`` and
``verkehrsstaerken`` of the OGC API Features service api.hamburg.de; Datenlizenz Deutschland Namensnennung 2.0
(dl-de/by-2-0; for ``verkehrsmengen`` as stated by the city's transparency portal).

Three tables of one format, one row per value (a missing volume has no row):

- ``prior-volumes.csv``: main roads and motorways 2019, mean over all days, from the city's traffic model. The publisher
  says that counts up to 2019 went into the model and that it does not suit forecasts. A prior, not a measurement.
- ``gauge-volumes.csv``: points on a road where the city counts, latest year whose value the city did not mark as
  unusable, one row for all days and one for weekdays.
- ``junction-volumes.csv``: counts of single days at the arms of junctions since 2007, raised by the city to a weekday
  mean, one row per arm with its latest year. Old years stay in the table: read ``year``.

``stations`` names the 15-minute counting stations (``detector_id`` of ``astra source hamburg``) of the same
cross-section by the city's numbering: gauge 0296910 stands for hh_0296911 and hh_0296912, whether or not the service
publishes them. Such a value is not independent of those stations.

Checked on the service, December 2026, box 9.947503,53.540504,10.020347,53.578488 (614 segments, 49 gauges):

- A segment's volume is the total of both directions: 18 gauges at counting stations with a segment within 20 m have
  a median ratio of model to gauge of 1.01 for 2019. A road drawn as two parallel lines carries the total on each of
  them, so parallel lines must not be added (one exception found: Baumwall has half on each line).
- A junction arm is the total of both directions too: of 173 pairs of an arm and the cross-section on the same side in
  the same year 144 are equal, so the city takes one from the other. The number says which belong together: junction
  (four digits), 9, side (1 north-west, 2 north, then clockwise), 0. The side agrees with the street text for all 111
  cross-sections. An arm whose cross-section has such a number names its stations.
- The point of an arm is a mark, not a place on its road: all 1,659 pairs of opposite arms of the city lie 48 m apart, so each mark is 24 m from
  the middle of the junction, on one of eight sides. ``middle`` holds that middle, ``junction`` its number. Of 270 arms counted since 2019 in the
  centre the road nearest to the mark belonged to another arm, or lay inside the junction, for 41.
- The drawing direction says nothing about the direction of travel.
- Volumes are rounded to thousands, from 4,000 up. A road without a segment has an unknown volume, not a small one.
"""
from __future__ import annotations

import csv
import json
import math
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
JUNCTIONS = "kfz_temporaere_zaehlungen"
SIDES = {"Nordwest": 1, "Nord": 2, "Nordost": 3, "Ost": 4, "Südost": 5, "Süd": 6, "Südwest": 7, "West": 8}
UNUSABLE = "nicht verwendbar"
FIELDS = ["segment_id", "geometry", "directions", "vehicles_per_day", "day_type", "year", "kind", "stations", "name",
          "source"]
ARM_FIELDS = [*FIELDS, "junction", "middle"]
ARM_MARK_M = 24.0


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


def _stations(number: str) -> str:
    """Detector ids of the stations of a cross-section: its number ends in 0, those of its two directions in 1 and 2."""
    return f"hh_{number[:-1]}1 hh_{number[:-1]}2" if len(number) == 7 and number.endswith("0") else ""


def _middle(longitude: float, latitude: float, side: str) -> str:
    """The middle of the junction whose arm ``side`` is marked at a place."""
    turned = math.radians((SIDES[side] - 2) * 45)
    return (f"POINT ({longitude - ARM_MARK_M * math.sin(turned) / (111_320 * math.cos(math.radians(latitude))):.7f} "
            f"{latitude - ARM_MARK_M * math.cos(turned) / 111_320:.7f})")


def _latest(properties: dict[str, Any], field: str) -> tuple[int, int] | None:
    """The newest year and value of ``field`` (dtv, dtvw) that the city did not mark as unusable."""
    years = sorted((int(match[1]) for key in properties if (match := re.fullmatch(field + r"_(\d{4})", key))), reverse=True)
    for year in years:
        value = properties[f"{field}_{year}"]
        if value and UNUSABLE not in str(properties.get(f"anmerkung_{year}") or ""):
            return year, int(value)
    return None


def write_hamburg_volumes(*, output_dir: Path, bbox: str, client: FeaturesClient | None = None) -> dict[str, Any]:
    """Write ``prior-volumes.csv`` (modelled segments), ``gauge-volumes.csv`` and ``junction-volumes.csv`` (measured).

    ``bbox`` is ``west,south,east,north`` in WGS84; a segment belongs to it when it touches it. The requests made are
    listed in ``source.json``.
    """
    output_dir = Path(output_dir).resolve()
    box = [float(part) for part in bbox.split(",")]
    if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox is west,south,east,north")
    targets = [output_dir / "prior-volumes.csv", output_dir / "gauge-volumes.csv",
               output_dir / "junction-volumes.csv", output_dir / "source.json"]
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
        found = [(day, value) for day, field in (("all", "dtv"), ("weekday", "dtvw")) if (value := _latest(properties, field))]
        without_year += not found
        for day, (year, volume) in found:
            gauges.append({"segment_id": f"gauge_{gauge}_{day}", "geometry": _wkt(feature["geometry"])[0],
                           "directions": "both", "vehicles_per_day": volume, "day_type": day, "year": year,
                           "kind": "measured", "stations": _stations(gauge), "name": properties.get("bezeichnung") or "",
                           "source": f"hamburg {GAUGES}"})
    arms, requests = client.features("verkehrsstaerken", JUNCTIONS, bbox)
    urls += requests
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for arm in arms:
        properties = arm["properties"]
        key = str(properties["zaehlstelle"]), str(properties.get("richtung") or "")
        if properties.get("dtvw_kfz") and (key not in latest or properties["jahr"] > latest[key]["properties"]["jahr"]):
            latest[key] = arm
    sections = {str(item["properties"]["zaehlstelle"]) for item in [*features, *arms]}
    junctions: list[dict[str, object]] = []
    for (number, side), arm in sorted(latest.items()):
        properties, whole = arm["properties"], side == "Querschnitt"
        section = number if whole else f"{number}9{SIDES.get(side, '')}0"
        junctions.append({"segment_id": f"junction_{number}_{side}", "geometry": _wkt(arm["geometry"])[0],
                          "directions": "both", "vehicles_per_day": int(properties["dtvw_kfz"]), "day_type": "weekday",
                          "year": int(properties["jahr"]), "kind": "measured",
                          "stations": _stations(section) if section in sections else "",
                          "name": (properties.get("bezeichnung") or "") + ("" if whole else f", {side}"),
                          "source": f"hamburg {JUNCTIONS}", "junction": number if side in SIDES else "",
                          "middle": _middle(*arm["geometry"]["coordinates"][:2], side) if side in SIDES else ""})
    if not segments and not gauges and not junctions:
        raise ValueError("no road volume of the service lies in the bbox")
    output_dir.mkdir(parents=True, exist_ok=True)
    for path, rows, fields in ((targets[0], segments, FIELDS), (targets[1], gauges, FIELDS), (targets[2], junctions, ARM_FIELDS)):
        with atomic_writer(path, mode="w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    report = {"status": "measured", "source": SOURCE, "api_base": API_BASE, "bbox": bbox,
              "retrieved_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "segments": len(segments), "segments_without_volume_or_line_left_out": without_volume,
              "gauges": len(features) - without_year, "gauges_without_usable_year_left_out": without_year,
              "junction_arms": len(junctions),
              "junction_arms_by_first_year": {str(year): sum(int(str(row["year"])) >= year for row in junctions)
                                              for year in (2019, 2022, 2025)},
              "junction_arms_at_a_station": sum(bool(row["stations"]) for row in junctions),
              "shares_measurements": "The modelled volumes used counts up to 2019, among them probably some at today's "
                                     "stations; which ones is not published. The gauges are the city's counting "
                                     "stations, and some junction counts are the source of a gauge: leave a row out "
                                     "when one of its stations is held out.",
              "claim_boundary": "Modelled volumes are a prior for demand, never evidence of how close a twin is.",
              "prior_volumes_csv": str(targets[0]), "gauge_volumes_csv": str(targets[1]),
              "junction_volumes_csv": str(targets[2]), "source_json": str(targets[3])}
    write_json_atomic(targets[3], {**report, "request_urls": urls})
    return report
