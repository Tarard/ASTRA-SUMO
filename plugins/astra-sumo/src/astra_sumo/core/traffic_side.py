"""Driving side of an OSM build area: left-hand or right-hand traffic.

SUMO builds right-hand traffic unless netconvert gets ``--lefthand``; OSM ways do not carry the driving side. The
side is resolved once per build: an explicit ``right`` or ``left`` is used as given; ``auto`` reads it from the
bundled country boundaries (``traffic_side_regions``), which needs no network. Only an area next to a border
between left-hand and right-hand countries asks Overpass for the country (admin_level 2 boundary) at the bbox
centre and takes its ``driving_side`` tag, else looks its ISO 3166-1 code up in LEFT_HAND_COUNTRIES. When that
finds no country the build stays right-hand and the result says review_required, so a left-hand area is never
built right-hand without a reason in the report.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from .osm_network import download_osm, parse_bbox
from .traffic_side_regions import side_of_area

# ISO 3166-1 alpha-2 codes of countries and territories that drive on the left.
LEFT_HAND_COUNTRIES = frozenset({
    "AG", "AI", "AU", "BB", "BD", "BM", "BN", "BS", "BT", "BW", "CC", "CK", "CX", "CY", "DM", "FJ", "FK", "GB", "GD",
    "GG", "GY", "HK", "ID", "IE", "IM", "IN", "IO", "JE", "JM", "JP", "KE", "KI", "KN", "KY", "LC", "LK", "LS", "MO",
    "MS", "MT", "MU", "MV", "MW", "MY", "MZ", "NA", "NF", "NP", "NR", "NU", "NZ", "PG", "PK", "PN", "SB", "SC", "SG",
    "SH", "SR", "SZ", "TC", "TH", "TK", "TL", "TO", "TT", "TV", "TZ", "UG", "VC", "VG", "VI", "WS", "ZA", "ZM", "ZW",
})
TRAFFIC_SIDES = ("auto", "right", "left")


def country_query(lat: float, lon: float, *, timeout: int = 60) -> str:
    """Overpass query for the tags of the country boundary containing one point."""
    return (f"[out:json][timeout:{timeout}];is_in({lat:.6f},{lon:.6f})->.a;"
            'rel(pivot.a)["boundary"="administrative"]["admin_level"="2"];out tags;')


def side_from_country_tags(tags: dict[str, str]) -> tuple[str | None, str | None]:
    """The driving side a country boundary's tags give, and the ISO code read from them."""
    code = (tags.get("ISO3166-1:alpha2") or tags.get("ISO3166-1") or "").strip().upper() or None
    tagged = (tags.get("driving_side") or "").strip().lower()
    if tagged in {"left", "right"}:
        return tagged, code
    if code:
        return ("left" if code in LEFT_HAND_COUNTRIES else "right"), code
    return None, None


def resolve_traffic_side(
    requested: str,
    bbox: str,
    *,
    overpass_url: str,
    user_agent: str = "ASTRA local OSM builder",
    timeout_seconds: float = 60.0,
    download_func: Callable[..., bytes] = download_osm,
    retry_pauses_seconds: tuple[float, ...] = (10.0, 30.0, 60.0),
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """The side to build and how it was found; ``gate`` is pass, or review_required when auto found no country."""
    requested = (requested or "auto").strip().lower()
    if requested not in TRAFFIC_SIDES:
        raise ValueError("traffic_side must be 'auto', 'right' or 'left'")
    if requested != "auto":
        return {"requested": requested, "traffic_side": requested, "source": "request", "status": "not_applicable",
                "gate": "pass"}
    box = parse_bbox(bbox)
    regions = side_of_area(box.west, box.south, box.east, box.north)
    if regions["traffic_side"] is not None:
        return {"requested": "auto", "traffic_side": regions["traffic_side"], "source": "country_boundaries",
                "country_boundaries": regions, "status": "measured", "gate": "pass"}
    lat, lon = (box.south + box.north) / 2.0, (box.west + box.east) / 2.0
    report: dict[str, Any] = {"requested": "auto", "point": [round(lon, 6), round(lat, 6)], "overpass_url": overpass_url,
                              "country_boundaries": regions}
    elements, errors = None, []
    # Overpass answers 502/504 under load; one failed request must not build Dublin right-hand.
    for attempt, pause in enumerate((0.0, *retry_pauses_seconds)):
        if pause:
            sleep(pause)
        try:
            payload = download_func(country_query(lat, lon, timeout=int(timeout_seconds)), url=overpass_url,
                                    user_agent=user_agent, timeout_seconds=timeout_seconds + 30)
            elements = json.loads(payload).get("elements", [])
            break
        except Exception as error:  # network or parse failure: retried, then reported
            errors.append(f"{type(error).__name__}: {error}"[:200])
    report["attempts"] = len(errors) + (elements is not None)
    if elements is None:  # the build stays right-hand, with the reason in the review gate
        return {**report, "traffic_side": "right", "source": "default", "status": "blocked", "gate": "review_required",
                "reason": f"country_lookup_failed: {errors[-1]}"[:300], "errors": errors}
    for element in elements:
        side, code = side_from_country_tags(element.get("tags") or {})
        if side is not None:
            return {**report, "traffic_side": side, "country": code, "source": "osm_country_boundary",
                    "country_name": (element.get("tags") or {}).get("name:en") or (element.get("tags") or {}).get("name"),
                    "status": "measured", "gate": "pass"}
    return {**report, "traffic_side": "right", "source": "default", "status": "blocked", "gate": "review_required",
            "reason": "no_country_boundary_at_bbox_centre"}
