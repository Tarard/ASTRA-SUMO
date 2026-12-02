"""Validation helpers shared by the road-network contracts and source adapters."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse


def _require_aware(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")


def _validate_optional_time(value: datetime | None, field_name: str) -> None:
    if value is not None:
        _require_aware(value, field_name)


def _time_alignment_status(
    target_time: datetime,
    valid_from: datetime | None,
    valid_to: datetime | None,
) -> tuple[str, str]:
    if valid_from is None and valid_to is None:
        return "review_required", "source_validity_not_declared"
    if valid_from is None or valid_to is None:
        return "blocked", "source_validity_interval_incomplete"
    if not valid_from <= target_time < valid_to:
        return "blocked", "target_time_outside_declared_validity"
    return "pass", "target_time_inside_declared_validity"


def _validate_bbox(value: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    if len(value) != 4:
        raise ValueError("bbox must contain west, south, east, north")
    bbox = tuple(float(item) for item in value)
    if not all(math.isfinite(item) for item in bbox):
        raise ValueError("bbox values must be finite")
    west, south, east, north = bbox
    if not west < east or not south < north:
        raise ValueError("bbox must satisfy west < east and south < north")
    return west, south, east, north


def _normalized_url(value: str) -> str:
    parsed = urlparse(value)
    query = urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True)))
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", query, ""))


def _feature_collection_errors(payload: Mapping[str, Any]) -> list[str]:
    errors: list[str] = []
    if payload.get("type") != "FeatureCollection":
        errors.append("feature_collection_type_required")
    features = payload.get("features")
    if not isinstance(features, list):
        errors.append("features_list_required")
        return errors
    number_matched = payload.get("numberMatched")
    number_returned = payload.get("numberReturned")
    if not isinstance(number_matched, int) or not isinstance(number_returned, int):
        errors.append("number_matched_and_returned_required")
    elif number_matched != number_returned or number_returned != len(features):
        errors.append("incomplete_or_inconsistent_feature_collection")
    return errors


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None
