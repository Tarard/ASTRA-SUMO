from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from astra_sumo.core.connection_mode_audit import (
    build_connection_mode_regression_audit,
    build_network_connection_mode_audit,
)
from astra_sumo.core.osm_area import resolve_osm_place
from astra_sumo.core.osm_workflow import run_osm_cleanup_workflow
from astra_sumo.core.routeability_audit import run_routeability_audit
from astra_sumo.core.overlapping_junction_audit import audit_overlapping_junctions
from astra_sumo.core.topology_audit import audit_topology_fragmentation
from astra_sumo.core.workflow_review_html import build_workflow_review_html


def _read_json_report(path: str | None) -> dict[str, Any] | None:
    if not path:
        return None
    report_path = Path(path)
    with report_path.open("r", encoding="utf-8") as handle:
        loaded = json.load(handle)
    if not isinstance(loaded, dict):
        raise ValueError(f"report file must contain a JSON object: {report_path}")
    return loaded


def sumo_network_routeability_audit(
    net_file: str,
    output_dir: str,
    prefix: str = "routeability_audit",
    vehicle_count: int = 100,
    seed: int = 42,
    initial_end: int = 300,
    max_end: int = 2400,
    timeout_seconds: float = 240.0,
) -> dict[str, Any]:
    return run_routeability_audit(
        net_file=Path(net_file),
        output_dir=Path(output_dir),
        prefix=prefix,
        vehicle_count=vehicle_count,
        seed=seed,
        initial_end=initial_end,
        max_end=max_end,
        timeout_seconds=timeout_seconds,
    )


def sumo_network_topology_audit(
    net_file: str,
    output_dir: str,
    prefix: str = "topology_audit",
    cluster_radius_m: float = 30.0,
    min_cluster_nodes: int = 3,
    osm_file: str | None = None,
) -> dict[str, Any]:
    return audit_topology_fragmentation(
        net_file=Path(net_file),
        output_dir=Path(output_dir),
        prefix=prefix,
        cluster_radius_m=cluster_radius_m,
        min_cluster_nodes=min_cluster_nodes,
        osm_file=Path(osm_file) if osm_file else None,
    )


def sumo_network_overlapping_junction_audit(
    net_file: str,
    output_dir: str,
    prefix: str = "overlapping_junction_audit",
    overlap_radius_m: float = 12.0,
    short_edge_length_m: float = 20.0,
    min_group_nodes: int = 2,
    reference_join_audit_report_file: str | None = None,
) -> dict[str, Any]:
    return audit_overlapping_junctions(
        net_file=Path(net_file),
        output_dir=Path(output_dir),
        prefix=prefix,
        overlap_radius_m=overlap_radius_m,
        short_edge_length_m=short_edge_length_m,
        min_group_nodes=min_group_nodes,
        reference_join_audit_report=_read_json_report(reference_join_audit_report_file),
    )


def sumo_network_connection_mode_audit(
    net_file: str,
    output_dir: str,
    prefix: str = "connection_mode_audit",
    junction_ids: list[str] | None = None,
    traffic_side: str = "auto",
    endpoint_tolerance_m: float = 2.0,
    normalized_lane_rank_tolerance: float = 0.5,
) -> dict[str, Any]:
    """Audit lane connections, internal paths, requests, foes, and TLS bindings in code."""
    return build_network_connection_mode_audit(
        Path(net_file),
        output_dir=Path(output_dir),
        prefix=prefix,
        junction_ids=junction_ids,
        traffic_side=traffic_side,
        endpoint_tolerance_m=endpoint_tolerance_m,
        normalized_lane_rank_tolerance=normalized_lane_rank_tolerance,
    )


def sumo_network_connection_mode_regression_audit(
    source_net_file: str,
    candidate_net_file: str,
    output_dir: str,
    prefix: str = "connection_mode_regression",
    target_source_junction_ids: list[str] | None = None,
    target_candidate_junction_ids: list[str] | None = None,
    traffic_side: str = "auto",
    endpoint_tolerance_m: float = 2.0,
    normalized_lane_rank_tolerance: float = 0.5,
) -> dict[str, Any]:
    """Compare source and candidate Connection Mode graphs and fail closed."""
    return build_connection_mode_regression_audit(
        Path(source_net_file),
        Path(candidate_net_file),
        output_dir=Path(output_dir),
        prefix=prefix,
        target_source_junction_ids=target_source_junction_ids or (),
        target_candidate_junction_ids=target_candidate_junction_ids or (),
        traffic_side=traffic_side,
        endpoint_tolerance_m=endpoint_tolerance_m,
        normalized_lane_rank_tolerance=normalized_lane_rank_tolerance,
    )


def sumo_network_review_html(
    output_dir: str,
    net_file: str | None = None,
    title: str = "SUMO Network Review",
    claim_status: str = "diagnostic-demo",
    raw_net_file: str | None = None,
    connected_core_file: str | None = None,
    tls_review_file: str | None = None,
    topology_audit_report_file: str | None = None,
    junction_aggregation_report_file: str | None = None,
    routeability_audit_report_file: str | None = None,
) -> dict[str, Any]:
    return build_workflow_review_html(
        output_dir=Path(output_dir),
        prefix="workflow_review",
        title=title,
        claim_status=claim_status,
        net_file=Path(net_file) if net_file else None,
        raw_net_file=Path(raw_net_file) if raw_net_file else None,
        connected_core_file=Path(connected_core_file) if connected_core_file else None,
        tls_review_file=Path(tls_review_file) if tls_review_file else None,
        topology_audit_report=_read_json_report(topology_audit_report_file),
        topology_audit_report_file=Path(topology_audit_report_file) if topology_audit_report_file else None,
        junction_aggregation_report=_read_json_report(junction_aggregation_report_file),
        junction_aggregation_report_file=Path(junction_aggregation_report_file)
        if junction_aggregation_report_file
        else None,
        routeability_audit_report=_read_json_report(routeability_audit_report_file),
        routeability_audit_report_file=Path(routeability_audit_report_file)
        if routeability_audit_report_file
        else None,
    )


def sumo_osm_resolve_place(
    place_name: str,
    limit: int = 1,
    nominatim_url: str = "https://nominatim.openstreetmap.org/search",
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    return resolve_osm_place(
        place_name,
        limit=limit,
        nominatim_url=nominatim_url,
        timeout_seconds=timeout_seconds,
    )


def sumo_osm_cleanup_workflow(
    output_dir: str,
    bbox: str,
    profile: Literal["standard"] = "standard",
    source_osm_path: str | None = None,
    traffic_layers: str | None = None,
    network_layers: str | None = None,
    timeout_seconds: float = 240.0,
    traffic_side: Literal["auto", "right", "left"] = "auto",
    one_stage_lights_keep_cycle: bool = False,
    scenario_window: str | None = None,
    lane_evidence_file: str | None = None,
) -> dict[str, Any]:
    return run_osm_cleanup_workflow(
        output_dir=Path(output_dir),
        bbox=bbox,
        profile=profile,
        source_osm_path=Path(source_osm_path) if source_osm_path else None,
        traffic_layers=traffic_layers,
        network_layers=network_layers,
        timeout_seconds=timeout_seconds,
        traffic_side=traffic_side,
        one_stage_lights_keep_cycle=one_stage_lights_keep_cycle,
        scenario_window=scenario_window,
        lane_evidence_file=Path(lane_evidence_file) if lane_evidence_file else None,
    )
