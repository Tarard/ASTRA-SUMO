from __future__ import annotations

from pathlib import Path
from typing import Any

from astra_sumo.sources.hamburg import write_hamburg_lane_tables, write_hamburg_tables
from astra_sumo.sources.paris import write_paris_tables
from astra_sumo.sources.zurich import write_zurich_tables


def sumo_source_zurich_tables(
    counts_file: str,
    output_dir: str,
    window_begin: str,
    window_end: str,
    bbox: str | None = None,
) -> dict[str, Any]:
    """Write the detector and count tables of the twin from a Stadt Zürich hourly count file."""
    try:
        return write_zurich_tables(counts_file=Path(counts_file), output_dir=Path(output_dir),
                                   window_begin=window_begin, window_end=window_end, bbox=bbox)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request: {exc}"}


def sumo_source_hamburg_tables(
    output_dir: str,
    bbox: str,
    window_begin: str,
    window_end: str,
) -> dict[str, Any]:
    """Write the detector and count tables of the twin from Hamburg's counting stations (fetched online)."""
    try:
        return write_hamburg_tables(output_dir=Path(output_dir), bbox=bbox, window_begin=window_begin,
                                    window_end=window_end)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_service_error: {exc}"}


def sumo_source_paris_tables(
    output_dir: str,
    bbox: str,
    window_begin: str,
    window_end: str,
) -> dict[str, Any]:
    """Write the detector and count tables of the twin from Paris's permanent counting loops (fetched online)."""
    try:
        return write_paris_tables(output_dir=Path(output_dir), bbox=bbox, window_begin=window_begin,
                                  window_end=window_end)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_service_error: {exc}"}


def sumo_source_hamburg_lane_tables(
    output_dir: str,
    bbox: str,
    window_begin: str,
    window_end: str,
) -> dict[str, Any]:
    """Write detector and count tables from Hamburg's count fields, one lane each, 5-minute counts (fetched online)."""
    try:
        return write_hamburg_lane_tables(output_dir=Path(output_dir), bbox=bbox, window_begin=window_begin,
                                         window_end=window_end)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_service_error: {exc}"}
