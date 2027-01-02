from __future__ import annotations

from typing import Any

from astra_sumo.core.network.aerial_junctions import apply_aerial_edits, render_junction_views
from astra_sumo.core.network.aerial_queue_strips import render_queue_strips
from astra_sumo.core.network.approach_photos import render_approach_photos
from astra_sumo.core.network.lane_decisions import write_decision_page
from astra_sumo.core.network.lane_readings import audit_lane_readings

_ERRORS = (OSError, ValueError, KeyError)


def sumo_review_junction_views(
    net_file: str,
    output_dir: str,
    imagery: dict[str, Any],
    junction_ids: list[str] | None = None,
    margin_m: float = 45.0,
    width_px: int = 1100,
    limit: int | None = None,
) -> dict[str, Any]:
    """Draw each junction's aerial photo and the network at the same extent, with labels and a table of what is there."""
    try:
        return render_junction_views(net_file=net_file, output_dir=output_dir, imagery=imagery, junction_ids=junction_ids,
                                     margin_m=margin_m, width_px=width_px, limit=limit)
    except _ERRORS as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_imagery_error: {type(exc).__name__}: {exc}"}


def sumo_network_aerial_edits(
    edits_file: str,
    output_dir: str,
    min_confidence: float = 0.6,
    netconvert_binary: str = "netconvert",
) -> dict[str, Any]:
    """Apply edits read off aerial photos, one typed edit after the other, through the controlled edit path."""
    try:
        return apply_aerial_edits(edits_file=edits_file, output_dir=output_dir, min_confidence=min_confidence,
                                  netconvert_binary=netconvert_binary)
    except _ERRORS as exc:
        return {"status": "blocked", "reason": f"invalid_request: {type(exc).__name__}: {exc}"}


def sumo_review_queue_strips(
    net_file: str,
    output_dir: str,
    imagery: dict[str, Any],
    edge_ids: list[str] | None = None,
    times: list[str] | None = None,
    length_m: float = 60.0,
    min_car_lanes: int = 2,
    limit: int = 30,
    pixels_per_metre: int = 20,
) -> dict[str, Any]:
    """Draw signal approaches on aerial photos, turned to the driving direction with a metre grid, to read queues."""
    try:
        return render_queue_strips(net_file=net_file, output_dir=output_dir, imagery=imagery, edge_ids=edge_ids,
                                   times=times, length_m=length_m, min_car_lanes=min_car_lanes, limit=limit,
                                   pixels_per_metre=pixels_per_metre)
    except _ERRORS as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_imagery_error: {type(exc).__name__}: {exc}"}


def sumo_review_approach_photos(
    net_file: str,
    output_dir: str,
    imagery: dict[str, Any] | list[dict[str, Any]],
    edge_ids: list[str] | None = None,
    bbox: list[float] | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Draw every approach to a light on aerial photos, turned to the driving direction, for a blind count of its lanes."""
    try:
        return render_approach_photos(net_file=net_file, output_dir=output_dir, imagery=imagery, edge_ids=edge_ids, bbox=bbox, limit=limit)
    except _ERRORS as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_imagery_error: {type(exc).__name__}: {exc}"}


def sumo_network_lane_audit(
    network_file: str,
    readings_files: list[str],
    output_dir: str,
    third_file: str | None = None,
    checks_file: str | None = None,
    person_file: str | None = None,
    map_changes_file: str | None = None,
    photo_date: str | None = None,
    behind_files: list[str] | None = None,
    official_file: str | None = None,
) -> dict[str, Any]:
    """Hold blind readings of the lanes against each other and against the network, and write what the build may use as evidence."""
    try:
        return audit_lane_readings(network_file=network_file, readings_files=readings_files, output_dir=output_dir, third_file=third_file,
                                   checks_file=checks_file, person_file=person_file, map_changes_file=map_changes_file, photo_date=photo_date,
                                   behind_files=behind_files, official_file=official_file)
    except _ERRORS as exc:
        return {"status": "blocked", "reason": f"invalid_request: {type(exc).__name__}: {exc}"}


def sumo_review_lane_page(
    audit_file: str,
    photos_dir: str,
    output_dir: str,
    links: list[dict[str, str]] | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Write a page on which a person settles the lanes that photo, official table and network do not agree on."""
    try:
        return write_decision_page(audit_file=audit_file, photos_dir=photos_dir, output_dir=output_dir, links=links, limit=limit)
    except _ERRORS as exc:
        return {"status": "blocked", "reason": f"invalid_request: {type(exc).__name__}: {exc}"}
