from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

from astra_sumo.core.lane_movements import bind_lane_detectors, restate_connections
from astra_sumo.core.observed_signals import observed_programs
from astra_sumo.sources.hamburg import write_hamburg_lane_tables, write_hamburg_tables
from astra_sumo.sources.hamburg_lanes import write_hamburg_movements
from astra_sumo.sources.hamburg_signals import write_hamburg_signal_states
from astra_sumo.sources.hamburg_volumes import write_hamburg_volumes
from astra_sumo.sources.osm_trip_ends import write_osm_trip_ends
from astra_sumo.sources.paris import write_paris_tables
from astra_sumo.sources.paris_cameras import write_paris_camera_tables
from astra_sumo.sources.population import write_population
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


def sumo_source_hamburg_movements(output_dir: str, bbox: str) -> dict[str, Any]:
    """Write the movement table of the car lanes of Hamburg's signalised intersections (fetched online)."""
    try:
        return write_hamburg_movements(output_dir=Path(output_dir), bbox=bbox)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_service_error: {exc}"}


def sumo_network_lane_movements(
    net_file: str,
    movements_csv: str,
    output_dir: str,
    timeout_seconds: float = 900.0,
) -> dict[str, Any]:
    """Write a candidate network whose approaches with the observed number of lanes have the observed connections."""
    try:
        return restate_connections(net_file=Path(net_file), movements_csv=Path(movements_csv),
                                   output_dir=Path(output_dir), timeout_seconds=timeout_seconds)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request: {exc}"}


def sumo_calibrate_lane_detectors(
    net_file: str,
    detectors_csv: str,
    movements_csv: str,
    output_dir: str,
    counts_csv: str | None = None,
    interval_s: int | None = None,
) -> dict[str, Any]:
    """Give detectors that count one lane each their edge and lane of the network, through a movement table."""
    try:
        return bind_lane_detectors(net_file=Path(net_file), detectors_csv=Path(detectors_csv),
                                   movements_csv=Path(movements_csv), output_dir=Path(output_dir),
                                   counts_csv=None if counts_csv is None else Path(counts_csv), interval_s=interval_s)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request: {exc}"}


def sumo_source_hamburg_signal_states(output_dir: str, bbox: str, window_begin: str, window_end: str) -> dict[str, Any]:
    """Write the switches of Hamburg's car signal groups in a bbox and a time window (fetched online)."""
    try:
        return write_hamburg_signal_states(output_dir=Path(output_dir), bbox=bbox, window_begin=window_begin,
                                           window_end=window_end)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_service_error: {exc}"}


def sumo_network_observed_signals(
    net_file: str,
    movements_csv: str,
    states_csv: str,
    output_dir: str,
    begin: float = 0.0,
    end: float = 86400.0,
) -> dict[str, Any]:
    """Write the recorded signal programs of the junctions whose car links all find their signal group."""
    try:
        return observed_programs(net_file=Path(net_file), movements_csv=Path(movements_csv), states_csv=Path(states_csv),
                                 output_dir=Path(output_dir), begin=begin, end=end)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request: {exc}"}


def sumo_source_hamburg_volumes(output_dir: str, bbox: str) -> dict[str, Any]:
    """Write Hamburg's daily road volumes: the city model's per segment and the gauges' yearly means (fetched online)."""
    try:
        return write_hamburg_volumes(output_dir=Path(output_dir), bbox=bbox)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_service_error: {exc}"}


def sumo_source_osm_trip_ends(osm_file: str, output_dir: str, bbox: str) -> dict[str, Any]:
    """Write where trips begin and end, per 100 m cell, from the buildings of an OpenStreetMap extract (any city)."""
    try:
        return write_osm_trip_ends(osm_file=Path(osm_file), output_dir=Path(output_dir), bbox=bbox)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        return {"status": "blocked", "reason": f"invalid_request: {exc}"}


def sumo_source_population(country: str, output_dir: str, bbox: str, grid_file: str | None = None) -> dict[str, Any]:
    """Write the residents per census cell of a box in Germany or France (fetched online unless a file is given)."""
    try:
        return write_population(country=country, output_dir=Path(output_dir), bbox=bbox,
                                grid_file=None if grid_file is None else Path(grid_file))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_service_error: {exc}"}


def sumo_source_paris_camera_tables(output_dir: str, bbox: str, window_begin: str, window_end: str) -> dict[str, Any]:
    """Write detector and count tables from Paris's thermal cameras, hourly motor vehicles (fetched online)."""
    try:
        return write_paris_camera_tables(output_dir=Path(output_dir), bbox=bbox, window_begin=window_begin,
                                         window_end=window_end)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request_or_service_error: {exc}"}
