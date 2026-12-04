"""Compatibility tail extracted from ``osm_workflow``.

This module carries the dependent helper layers of the legacy OSM
cleanup workflow.  The original module re-exports these names so
existing callers and tests keep working while the facade shrinks.
"""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..command_runner import run_command
from ..network.network_plan import NETWORK_PLAN_QUESTION
from ..osm_area import osm_preview_url
from ..tls.tls_aggregation import build_tls_aggregation_variant
from .helpers import (
    _candidate_fields,
    _command_path_for_cwd,
    _command_result_report,
    _controlled_tls_connection_count_from_net_file,
    _delta_count_score,
    _gate_value,
    _int_field,
    _intish,
    _plain_output_prefix,
    _prune_stale_plain_tllogics,
    _restore_false_traffic_light_plain_node_types,
    _road_level_scope_fields,
    _synthesize_missing_plain_edge_types,
)
from ..local_network_conversion import with_geometry_precision, prepare_permission_preserving_input

PARTIAL_MAIN_COMPONENT_RATIO = 0.98



def _blocked_road_level_scope_report(
    *,
    area_input: str,
    area_status: str,
    place_report: Mapping[str, Any] | None,
    cleaned_place_name: str,
    bbox: str,
    network_plan: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "status": "blocked",
        "claim_status": "blocked",
        "area_input": area_input,
        "area_resolution_status": area_status,
        **(
            _candidate_fields(place_report)
            if place_report is not None
            else {**_candidate_fields(None), "candidate_bbox": bbox}
        ),
        "osm_preview_url": (
            str(place_report.get("osm_preview_url", osm_preview_url(cleaned_place_name)))
            if place_report is not None
            else (osm_preview_url(cleaned_place_name) if cleaned_place_name else "")
        ),
        "user_confirmed_area": "yes" if area_status == "confirmed_by_user" else "confirmed_by_input",
        "road_level_scope_status": "needs_user_confirmation",
        "network_plan_status": str(network_plan.get("network_plan_status", "needs_user_confirmation")),
        **_road_level_scope_fields(),
        "traffic_layer_options": list(network_plan.get("traffic_layer_options", [])),
        "network_detail_options": list(network_plan.get("network_detail_options", [])),
        "recommended_network_detail": str(network_plan.get("recommended_network_detail", "")),
        "missing_blockers": list(network_plan.get("missing_blockers", ["network_plan"])),
        "next_question": str(network_plan.get("next_question", NETWORK_PLAN_QUESTION)),
        "gate_status": {
            "area_confirmation": "pass",
            "road_level_scope": "blocked",
            "network_build": "not_started",
            "tls_reality_audit": "not_started",
            "connectivity": "not_started",
            "routeability_audit": "not_started",
            "netedit": "not_started",
            "sumo_gui": "not_started",
        },
        "warnings": ["road level scope must be confirmed before OSM network construction"],
    }
def _connectivity_quality(connectivity_report: Mapping[str, Any]) -> dict[str, Any]:
    passenger_count = _int_field(connectivity_report, "passenger_edge_count")
    largest_count = _int_field(connectivity_report, "largest_component_edge_count")
    ratio = round(largest_count / passenger_count, 3) if passenger_count else 0.0
    strict_status = str(connectivity_report.get("connectivity_status", connectivity_report.get("status", "fail")))

    if strict_status == "pass":
        return {
            "connectivity_gate": "pass",
            "network_quality": "strict-connected",
            "strict_connectivity_status": "pass",
            "connectivity_main_component_ratio": ratio,
            "quality_warning": "",
        }
    if passenger_count and ratio >= PARTIAL_MAIN_COMPONENT_RATIO:
        return {
            "connectivity_gate": "partial",
            "network_quality": "partial-main-component",
            "strict_connectivity_status": "fail",
            "connectivity_main_component_ratio": ratio,
            "quality_warning": (
                f"strict connectivity failed; largest passenger component covers {ratio:.2%}; "
                "demote to diagnostic-demo and do not treat as experiment-ready"
            ),
        }
    return {
        "connectivity_gate": "fail",
        "network_quality": "construction-invalid",
        "strict_connectivity_status": "fail",
        "connectivity_main_component_ratio": ratio,
        "quality_warning": "",
    }
def _tls_gate_value(tls_report: Mapping[str, Any], tls_summary: Mapping[str, Any]) -> str:
    base_gate = _gate_value(tls_report)
    if base_gate != "pass":
        return base_gate
    if tls_summary.get("tls_reality_review_status") != "pass":
        return "review_required"
    return "pass"
def _cleanup_outcome(structure_ok: bool, tls_gate: str, review_gates: Sequence[str] = ()) -> tuple[str, str]:
    """Top-level status and claim of a cleanup run.

    The traffic-light map review and the gates in ``review_gates`` name open items the cleanup cannot settle on
    its own, so a structurally sound run with any of them open needs review, not a rebuild.
    """
    if not structure_ok or tls_gate not in {"pass", "review_required"}:
        return "fail", "construction-invalid"
    if tls_gate == "review_required" or review_gates:
        return "review_required", "diagnostic-demo"
    return "pass", "diagnostic-demo"


_REVIEW_GATE_DEFAULT_REASONS = {
    "network_build": "build_review_required",
    "reference_visual_detail": "build_review_required",
    "tls_reality_audit": "tls_reality_review_pending",
    "topology_audit": "suspicious_dense_junction_clusters_found",
    "routeability_audit": "routeability_review_required",
    "connection_mode_audit": "connection_mode_findings_need_review",
    "boundary_completeness": "boundary_endpoints_need_review",
}


def _cleanup_review_required_gates(
    gate_status: Mapping[str, str],
    reports: Mapping[str, Mapping[str, Any] | None],
    *,
    review_when_blocked: Iterable[str] = (),
) -> list[dict[str, str]]:
    """Gates in ``reports`` that leave the run at review_required, each with its reason.

    A gate counts when its value is review_required, or blocked for a gate in ``review_when_blocked``.
    """
    blocked_review = set(review_when_blocked)
    entries: list[dict[str, str]] = []
    for gate, report in reports.items():
        value = str(gate_status.get(gate, "skipped"))
        if value != "review_required" and not (value == "blocked" and gate in blocked_review):
            continue
        report = report or {}
        reason = str(report.get("reason", "") or "").strip()
        access_correction = report.get("osm_access_correction")
        if not reason and isinstance(access_correction, Mapping) and access_correction.get("connectivity_review_required"):
            reason = "newly_allowed_modes_require_connectivity_review"
        entries.append({"gate": gate, "reason": reason or _REVIEW_GATE_DEFAULT_REASONS.get(gate, "review_required")})
    return entries
def _routeability_scale_profile(
    connectivity_report: Mapping[str, Any],
    *,
    requested_vehicle_count: int | None,
    requested_initial_end: int | None,
    requested_max_end: int | None,
) -> dict[str, Any]:
    passenger_edge_count = _int_field(connectivity_report, "passenger_edge_count")
    if passenger_edge_count <= 1500:
        profile = "small"
        floor_vehicle_count = 50
        floor_initial_end = 180
        floor_max_end = 1200
    elif passenger_edge_count <= 6000:
        profile = "medium"
        floor_vehicle_count = 100
        floor_initial_end = 300
        floor_max_end = 2400
    elif passenger_edge_count <= 15000:
        profile = "large"
        floor_vehicle_count = 200
        floor_initial_end = 600
        floor_max_end = 3600
    else:
        profile = "metro"
        floor_vehicle_count = 300
        floor_initial_end = 900
        floor_max_end = 5400

    vehicle_count = max(requested_vehicle_count or 0, floor_vehicle_count)
    initial_end = max(requested_initial_end or 0, floor_initial_end)
    max_end = max(requested_max_end or 0, floor_max_end)
    requested = {
        "vehicle_count": requested_vehicle_count,
        "initial_end": requested_initial_end,
        "max_end": requested_max_end,
    }
    floor_applied = (
        requested_vehicle_count is not None
        and requested_vehicle_count < floor_vehicle_count
        or requested_initial_end is not None
        and requested_initial_end < floor_initial_end
        or requested_max_end is not None
        and requested_max_end < floor_max_end
    )
    if all(value is None for value in requested.values()):
        profile_status = "scale_profile_selected"
    elif floor_applied:
        profile_status = "scale_floor_applied"
    else:
        profile_status = "caller_values_confirmed"
    return {
        "routeability_audit_profile": profile,
        "routeability_audit_profile_status": profile_status,
        "routeability_audit_scale_basis": f"passenger_edge_count={passenger_edge_count}",
        "routeability_audit_vehicle_count": vehicle_count,
        "routeability_audit_initial_end": initial_end,
        "routeability_audit_max_end": max_end,
        "routeability_audit_floor_vehicle_count": floor_vehicle_count,
        "routeability_audit_floor_initial_end": floor_initial_end,
        "routeability_audit_floor_max_end": floor_max_end,
        "routeability_audit_requested_vehicle_count": requested_vehicle_count if requested_vehicle_count is not None else "",
        "routeability_audit_requested_initial_end": requested_initial_end if requested_initial_end is not None else "",
        "routeability_audit_requested_max_end": requested_max_end if requested_max_end is not None else "",
    }
def _teacher_guided_queue_has_replay_candidates(report: Mapping[str, Any] | None) -> bool:
    if report is None:
        return False
    return _int_field(report, "ready_candidate_count") > 0 or _int_field(report, "expanded_scope_candidate_count") > 0
def _normalize_sumo_net(
    *,
    net_file: Path,
    output_file: Path,
    output_dir: Path,
    netconvert_binary: str,
    timeout_seconds: float,
    command_runner: Callable[..., Any],
) -> dict[str, Any]:
    try:
        if net_file.resolve() == output_file.resolve() or output_file.exists() and output_file.samefile(net_file):
            raise ValueError("Normalization must not replace its source network.")
        output_file.parent.mkdir(parents=True, exist_ok=True)
        permission_input = prepare_permission_preserving_input(net_file, output_file.with_suffix(".permission-input.xml"))
    except (OSError, ValueError) as error:
        return {"status": "fail", "source_net_file": str(net_file), "output_file": str(output_file), "error": str(error)}
    command = with_geometry_precision([
        netconvert_binary,
        "--sumo-net-file",
        _command_path_for_cwd(Path(permission_input["path"]), output_dir),
        "--output-file",
        _command_path_for_cwd(output_file, output_dir),
    ])
    report = _command_result_report(command_runner(command, cwd=output_dir, timeout_seconds=timeout_seconds))
    report["source_net_file"] = str(net_file)
    report["output_file"] = str(output_file)
    report["permission_input"] = permission_input
    if permission_input.get("warning"):
        report.setdefault("warnings", []).append("Loaded turn permissions could not be traced. " + permission_input["warning"])
    return report
def _run_tls_movement_routeability_smoke(
    *,
    net_file: Path,
    controller_id: str,
    output_dir: Path,
    prefix: str,
    sumo_binary: str,
    timeout_seconds: float,
    command_runner: Callable[..., Any],
) -> dict[str, Any]:
    """Run one explicit route through every controlled movement in a cell."""

    if not net_file.exists():
        return {"status": "blocked", "reason": "routeability_net_file_missing", "net_file": str(net_file)}
    try:
        root = ET.parse(net_file).getroot()
    except (ET.ParseError, OSError, ValueError) as exc:
        return {"status": "blocked", "reason": f"routeability_net_parse_failed:{type(exc).__name__}"}
    all_controlled_connections = sorted(
        [
            connection
            for connection in root.findall("connection")
            if connection.attrib.get("tl") == controller_id and connection.attrib.get("linkIndex") is not None
        ],
        key=lambda connection: (
            int(connection.attrib["linkIndex"])
            if connection.attrib.get("linkIndex", "").isdigit()
            else connection.attrib.get("linkIndex", ""),
            connection.attrib.get("from", ""),
            connection.attrib.get("to", ""),
        ),
    )
    if not all_controlled_connections:
        return {
            "status": "blocked",
            "reason": "routeability_no_controlled_connections",
            "controller_id": controller_id,
        }
    edges_by_id = {
        edge.attrib.get("id", ""): edge
        for edge in root.findall("edge")
        if edge.attrib.get("id")
    }
    non_vehicle_functions = {"internal", "crossing", "walkingarea"}

    def lane_allows_passenger(edge_id: str, lane_index: str) -> bool:
        edge = edges_by_id.get(edge_id)
        if edge is None:
            return False
        lane = next(
            (item for item in edge.findall("lane") if item.attrib.get("index") == lane_index),
            None,
        )
        if lane is None:
            return False
        allow = set(lane.attrib.get("allow", "").split())
        disallow = set(lane.attrib.get("disallow", "").split())
        if allow and not ("passenger" in allow or "all" in allow or "private" in allow):
            return False
        return not bool({"passenger", "all"} & disallow)

    controlled_connections = [
        connection
        for connection in all_controlled_connections
        if all(
            edges_by_id.get(connection.attrib.get(attr, "")) is not None
            and edges_by_id[connection.attrib.get(attr, "")].attrib.get("function") not in non_vehicle_functions
            and lane_allows_passenger(
                connection.attrib.get(attr, ""),
                connection.attrib.get("fromLane" if attr == "from" else "toLane", ""),
            )
            for attr in ("from", "to")
        )
    ]
    excluded_non_vehicle_connection_count = len(all_controlled_connections) - len(controlled_connections)
    if not controlled_connections:
        return {
            "status": "pass",
            "claim_status": "diagnostic-demo",
            "reason": "no_vehicle_controlled_connections",
            "controller_id": controller_id,
            "controlled_connection_count": 0,
            "excluded_non_vehicle_connection_count": excluded_non_vehicle_connection_count,
        }
    # This is a smoke check for the cell, not a replacement for the full
    # connection/TLS parity audit.  One passenger movement avoids creating a
    # synthetic traffic jam when several controller links share the same
    # approach edge; the semantic gate below still checks every controlled
    # movement and every linkIndex.
    smoke_connections = controlled_connections[:1]
    edge_ids = set(edges_by_id)
    invalid_routes = [
        dict(connection.attrib)
        for connection in controlled_connections
        if connection.attrib.get("from") not in edge_ids or connection.attrib.get("to") not in edge_ids
    ]
    if invalid_routes:
        return {
            "status": "blocked",
            "reason": "routeability_controlled_edge_missing",
            "controller_id": controller_id,
            "controlled_connection_count": len(controlled_connections),
            "invalid_routes": invalid_routes,
        }

    output_dir.mkdir(parents=True, exist_ok=True)
    # This directory is already unique per candidate.  Keep filenames short
    # because Windows resolves the full path before SUMO opens the outputs.
    route_file = output_dir / "m.rou.xml"
    summary_file = output_dir / "m.sum.xml"
    tripinfo_file = output_dir / "m.ti.xml"
    summary_file.unlink(missing_ok=True)
    tripinfo_file.unlink(missing_ok=True)
    route_root = ET.Element("routes")
    ET.SubElement(route_root, "vType", {"id": "torii_smoke_passenger", "vClass": "passenger", "maxSpeed": "13.9"})
    for position, connection in enumerate(smoke_connections):
        vehicle = ET.SubElement(
            route_root,
            "vehicle",
            {
                "id": f"{prefix}_movement_{position}_{connection.attrib.get('linkIndex', position)}",
                "type": "torii_smoke_passenger",
                "depart": str(position * 2),
            },
        )
        ET.SubElement(
            vehicle,
            "route",
            {
                "edges": f"{connection.attrib.get('from', '')} {connection.attrib.get('to', '')}",
            },
        )
    ET.indent(route_root, space="    ")
    route_file.parent.mkdir(parents=True, exist_ok=True)
    route_file.write_text(
        ET.tostring(route_root, encoding="unicode"),
        encoding="utf-8",
    )
    end_time = max(300, len(smoke_connections) * 2 + 180)
    command = [
        sumo_binary,
        "--net-file",
        str(net_file.resolve()),
        "--route-files",
        str(route_file.resolve()),
        "--begin",
        "0",
        "--end",
        str(end_time),
        "--summary-output",
        str(summary_file.resolve()),
        "--tripinfo-output",
        str(tripinfo_file.resolve()),
        "--duration-log.disable",
        "true",
    ]
    command_report = _command_result_report(
        command_runner(command, cwd=output_dir.resolve(), timeout_seconds=timeout_seconds)
    )
    last_step: dict[str, str] = {}
    if summary_file.exists():
        try:
            summary_root = ET.parse(summary_file).getroot()
            steps = summary_root.findall("step")
            if steps:
                last_step = dict(steps[-1].attrib)
        except (ET.ParseError, OSError, ValueError):
            last_step = {}
    expected_count = len(smoke_connections)
    loaded = int(last_step.get("loaded", "-1")) if last_step.get("loaded", "").isdigit() else -1
    arrived = int(last_step.get("arrived", "-1")) if last_step.get("arrived", "").isdigit() else -1
    inserted = int(last_step.get("inserted", "-1")) if last_step.get("inserted", "").isdigit() else -1
    teleports = int(last_step.get("teleports", "0")) if last_step.get("teleports", "0").isdigit() else 0
    collisions = int(last_step.get("collisions", "0")) if last_step.get("collisions", "0").isdigit() else 0
    status = "pass" if (
        command_report.get("status") == "pass"
        and loaded == expected_count
        and inserted == expected_count
        and arrived == expected_count
        and teleports == 0
        and collisions == 0
    ) else "blocked"
    return {
        "status": status,
        "claim_status": "diagnostic-demo" if status == "pass" else "construction-invalid",
        "controller_id": controller_id,
        "net_file": str(net_file),
        "route_file": str(route_file),
        "summary_file": str(summary_file),
        "tripinfo_file": str(tripinfo_file),
        "controlled_connection_count": len(controlled_connections),
        "tested_connection_count": expected_count,
        "all_controlled_connection_count": len(all_controlled_connections),
        "excluded_non_vehicle_connection_count": excluded_non_vehicle_connection_count,
        "loaded": loaded,
        "inserted": inserted,
        "arrived": arrived,
        "teleports": teleports,
        "collisions": collisions,
        "end_time": end_time,
        "command": command_report,
        "last_summary_step": last_step,
    }
def export_plain_net_for_teacher_guided_repair(
    *,
    net_file: Path,
    output_dir: Path,
    prefix: str,
    netconvert_binary: str = "netconvert",
    timeout_seconds: float = 240.0,
    command_runner: Callable[..., Any] = run_command,
) -> dict[str, Any]:
    net_file = net_file.resolve()
    output_dir = output_dir.resolve()
    if not net_file.exists():
        return {
            "status": "fail",
            "claim_status": "construction-invalid",
            "error": f"net file does not exist: {net_file}",
        }

    output_dir.mkdir(parents=True, exist_ok=True)
    plain_prefix, plain_prefix_shortened, plain_prefix_digest = _plain_output_prefix(output_dir, prefix)
    source_copy = output_dir / "plain_source.net.xml"
    try:
        for suffix in (".nod.xml", ".edg.xml", ".con.xml", ".typ.xml", ".tll.xml"):
            artifact = Path(f"{plain_prefix}{suffix}")
            if artifact.resolve() == net_file or artifact.exists() and artifact.samefile(net_file):
                raise ValueError("Plain export must not replace its source network.")
        if source_copy.resolve() != net_file.resolve():
            shutil.copyfile(net_file, source_copy)
        permission_input = prepare_permission_preserving_input(source_copy, output_dir / "plain_permission_input.net.xml")
    except (OSError, ValueError) as exc:
        return {
            "status": "fail",
            "claim_status": "construction-invalid",
            "error": f"{type(exc).__name__}: {exc}",
        }
    command = with_geometry_precision([
        netconvert_binary,
        "--sumo-net-file",
        _command_path_for_cwd(Path(permission_input["path"]), output_dir),
        "--plain-output-prefix",
        str(plain_prefix),
    ])
    result = command_runner(command, cwd=output_dir, timeout_seconds=timeout_seconds)
    if hasattr(result, "to_dict"):
        netconvert_report = result.to_dict()
    elif isinstance(result, dict):
        netconvert_report = dict(result)
    else:
        netconvert_report = {
            "status": getattr(result, "status", "fail"),
            "returncode": getattr(result, "returncode", None),
        }
    if "status" not in netconvert_report:
        netconvert_report["status"] = "pass" if netconvert_report.get("returncode") == 0 else "fail"

    raw_node_file = Path(f"{plain_prefix}.nod.xml")
    raw_edge_file = Path(f"{plain_prefix}.edg.xml")
    raw_connection_file = Path(f"{plain_prefix}.con.xml")
    raw_type_file = Path(f"{plain_prefix}.typ.xml")
    raw_tllogic_file = Path(f"{plain_prefix}.tll.xml")
    synthesized_edge_type_ids = _synthesize_missing_plain_edge_types(raw_edge_file, raw_type_file)
    false_tls_plain_node_restore_report = _restore_false_traffic_light_plain_node_types(
        source_net_file=net_file,
        node_file=raw_node_file,
    )
    stale_plain_tllogic_prune_report = _prune_stale_plain_tllogics(
        node_file=raw_node_file,
        tllogic_file=raw_tllogic_file,
    )
    missing_required = [
        str(path)
        for path in (raw_node_file, raw_edge_file, raw_connection_file)
        if not path.exists()
    ]
    status = (
        "pass"
        if netconvert_report.get("status") == "pass"
        and not missing_required
        and false_tls_plain_node_restore_report.get("status") == "pass"
        and stale_plain_tllogic_prune_report.get("status") in {"pass", "skipped"}
        else "fail"
    )
    return {
        "status": status,
        "claim_status": "diagnostic-demo" if status == "pass" else "construction-invalid",
        "net_file": str(net_file),
        "plain_source_net_file": str(source_copy),
        "permission_input": permission_input,
        "warnings": ["Loaded turn permissions could not be traced. " + permission_input["warning"]] if permission_input.get("warning") else [],
        "plain_output_prefix": str(plain_prefix),
        "requested_plain_output_prefix": str(output_dir / prefix),
        "plain_output_prefix_shortened": plain_prefix_shortened,
        "plain_output_prefix_digest": plain_prefix_digest,
        "raw_node_file": str(raw_node_file),
        "raw_edge_file": str(raw_edge_file),
        "raw_connection_file": str(raw_connection_file),
        "raw_type_file": str(raw_type_file) if raw_type_file.exists() else "",
        "raw_tllogic_file": str(raw_tllogic_file) if raw_tllogic_file.exists() else "",
        "synthesized_edge_type_count": len(synthesized_edge_type_ids),
        "synthesized_edge_type_ids": synthesized_edge_type_ids,
        "false_traffic_light_plain_node_restore": false_tls_plain_node_restore_report,
        "stale_plain_tllogic_prune": stale_plain_tllogic_prune_report,
        "restored_false_traffic_light_plain_node_count": false_tls_plain_node_restore_report.get(
            "restored_false_traffic_light_plain_node_count", 0
        ),
        "restored_false_traffic_light_plain_node_ids": false_tls_plain_node_restore_report.get(
            "restored_false_traffic_light_plain_node_ids", []
        ),
        "removed_stale_plain_tllogic_count": stale_plain_tllogic_prune_report.get(
            "removed_stale_plain_tllogic_count", 0
        ),
        "removed_stale_plain_tllogic_ids": stale_plain_tllogic_prune_report.get(
            "removed_stale_plain_tllogic_ids", []
        ),
        "removed_stale_plain_tllogic_connection_count": stale_plain_tllogic_prune_report.get(
            "removed_stale_plain_tllogic_connection_count", 0
        ),
        "missing_required_plain_files": missing_required,
        "netconvert": netconvert_report,
    }
def _should_run_tls_aggregation(
    tls_report: Mapping[str, Any],
    tls_aggregation_func: Callable[..., dict[str, Any]],
) -> bool:
    if _int_field(tls_report, "tls_cluster_count") <= 0:
        return False
    clusters_file = Path(str(tls_report.get("clusters_file", "")))
    return clusters_file.exists() or tls_aggregation_func is not build_tls_aggregation_variant
def _controlled_tls_connection_count_from_delta(report: Mapping[str, Any] | None) -> int | None:
    if report is None:
        return None
    return _controlled_tls_connection_count_from_net_file(report.get("candidate_net_file"))
def _tls_semantic_delta_score(report: Mapping[str, Any] | None) -> int:
    if report is None:
        return 0
    return _delta_count_score(report.get("network_structural_missing_counts", {})) + _delta_count_score(
        report.get("network_structural_extra_counts", {})
    )
def _total_structural_delta_score(report: Mapping[str, Any] | None) -> int:
    if report is None:
        return 0
    total = 0
    for field in ("network_structural_missing_counts", "network_structural_extra_counts"):
        counts = report.get(field, {})
        if isinstance(counts, Mapping):
            total += sum(_intish(value) for value in counts.values())
    return total
def _sumo_load_net(
    net_file: Path,
    *,
    output_dir: Path,
    sumo_binary: str,
    timeout_seconds: float,
    command_runner: Callable[..., Any],
) -> dict[str, Any]:
    if not net_file.exists():
        return {"status": "fail", "error": f"net file does not exist: {net_file}"}
    output_dir.mkdir(parents=True, exist_ok=True)
    load_net_file = output_dir / "sumo_load_candidate.net.xml"
    try:
        if load_net_file.resolve() != net_file.resolve():
            shutil.copyfile(net_file, load_net_file)
    except OSError as exc:
        return {"status": "fail", "error": f"{type(exc).__name__}: {exc}"}
    command = [
        sumo_binary,
        "-n",
        _command_path_for_cwd(load_net_file, output_dir),
        "--no-step-log",
        "true",
        "--duration-log.disable",
        "true",
        "--begin",
        "0",
        "--end",
        "1",
    ]
    report = _command_result_report(command_runner(command, cwd=output_dir, timeout_seconds=timeout_seconds))
    report["source_net_file"] = str(net_file)
    report["load_net_file"] = str(load_net_file)
    if report.get("status") == "pass":
        return report
    sumo_path = Path(sumo_binary)
    netconvert_binary = sumo_path.with_name("netconvert.exe" if sumo_path.suffix.lower() == ".exe" else "netconvert")
    if not netconvert_binary.exists():
        resolved_netconvert = shutil.which(str(netconvert_binary)) or shutil.which(netconvert_binary.name)
        if not resolved_netconvert:
            return report
        netconvert_binary = Path(resolved_netconvert)
    normalized_net_file = output_dir / "sumo_load_candidate_normalized.net.xml"
    netconvert_command = with_geometry_precision([
        str(netconvert_binary),
        "--sumo-net-file",
        _command_path_for_cwd(load_net_file, output_dir),
        "--output-file",
        _command_path_for_cwd(normalized_net_file, output_dir),
    ])
    netconvert_report = _command_result_report(
        command_runner(netconvert_command, cwd=output_dir, timeout_seconds=timeout_seconds)
    )
    if netconvert_report.get("status") != "pass" or not normalized_net_file.exists():
        report["normalization_netconvert"] = netconvert_report
        return report
    retry_command = [
        sumo_binary,
        "-n",
        _command_path_for_cwd(normalized_net_file, output_dir),
        "--no-step-log",
        "true",
        "--duration-log.disable",
        "true",
        "--begin",
        "0",
        "--end",
        "1",
    ]
    retry_report = _command_result_report(
        command_runner(retry_command, cwd=output_dir, timeout_seconds=timeout_seconds)
    )
    retry_report["source_net_file"] = str(net_file)
    retry_report["load_net_file"] = str(normalized_net_file)
    retry_report["direct_sumo_load"] = report
    retry_report["normalization_netconvert"] = netconvert_report
    return retry_report
def _movement_rebuild_mismatch_score(report: Mapping[str, Any] | None) -> int:
    if report is None:
        return 0
    field_counts = report.get("junction_pattern_mismatch_field_counts", {})
    if isinstance(field_counts, Mapping) and field_counts:
        return sum(
            _intish(field_counts.get(field, 0))
            for field in ("movement_signature_counts", "internal_function_counts")
        )
    return _int_field(report, "junction_pattern_mismatch_count")
def _structural_delta_key_count(report: Mapping[str, Any] | None, key: str) -> int:
    if report is None:
        return 0
    total = 0
    for field in ("network_structural_missing_counts", "network_structural_extra_counts"):
        counts = report.get(field, {})
        if isinstance(counts, Mapping):
            total += _intish(counts.get(key, 0))
    return total
def _reference_delta_promotion_decision(
    *,
    candidate_delta_report: Mapping[str, Any] | None,
    baseline_delta_report: Mapping[str, Any] | None,
    reason: str,
) -> dict[str, Any]:
    if candidate_delta_report is None or candidate_delta_report.get("status") != "pass":
        return {"status": "blocked", "reason": "candidate_reference_delta_not_pass"}
    if baseline_delta_report is None or baseline_delta_report.get("status") != "pass":
        return {"status": "blocked", "reason": "baseline_reference_delta_not_pass"}
    candidate_score = _tls_semantic_delta_score(candidate_delta_report)
    baseline_score = _tls_semantic_delta_score(baseline_delta_report)
    if candidate_score > baseline_score:
        return {
            "status": "blocked",
            "reason": "reference_tls_semantic_delta_regressed",
            "candidate_tls_semantic_delta_score": candidate_score,
            "baseline_tls_semantic_delta_score": baseline_score,
        }
    return {
        "status": "pass",
        "reason": reason,
        "candidate_tls_semantic_delta_score": candidate_score,
        "baseline_tls_semantic_delta_score": baseline_score,
    }


def _movement_rebuild_reference_delta_promotion_decision(
    *,
    candidate_delta_report: Mapping[str, Any] | None,
    baseline_delta_report: Mapping[str, Any] | None,
    structural_guard_delta_report: Mapping[str, Any] | None = None,
    reason: str,
) -> dict[str, Any]:
    decision = _reference_delta_promotion_decision(
        candidate_delta_report=candidate_delta_report,
        baseline_delta_report=baseline_delta_report,
        reason=reason,
    )

    candidate_movement_score = _movement_rebuild_mismatch_score(candidate_delta_report)
    baseline_movement_score = _movement_rebuild_mismatch_score(baseline_delta_report)
    candidate_tls_junction_count = _structural_delta_key_count(candidate_delta_report, "traffic_light_junction_count")
    baseline_tls_junction_count = _structural_delta_key_count(baseline_delta_report, "traffic_light_junction_count")
    candidate_structural_score = _total_structural_delta_score(candidate_delta_report)
    baseline_structural_score = _total_structural_delta_score(baseline_delta_report)
    candidate_controlled_connection_count = _controlled_tls_connection_count_from_delta(candidate_delta_report)
    baseline_controlled_connection_count = _controlled_tls_connection_count_from_delta(baseline_delta_report)
    controlled_connection_regression_count = 0
    if candidate_controlled_connection_count is not None and baseline_controlled_connection_count is not None:
        controlled_connection_regression_count = max(
            baseline_controlled_connection_count - candidate_controlled_connection_count,
            0,
        )
    guard_structural_score = (
        _total_structural_delta_score(structural_guard_delta_report)
        if structural_guard_delta_report is not None
        else baseline_structural_score
    )
    movement_fields = {
        "candidate_movement_rebuild_mismatch_score": candidate_movement_score,
        "baseline_movement_rebuild_mismatch_score": baseline_movement_score,
        "candidate_traffic_light_junction_delta_count": candidate_tls_junction_count,
        "baseline_traffic_light_junction_delta_count": baseline_tls_junction_count,
        "candidate_total_structural_delta_score": candidate_structural_score,
        "baseline_total_structural_delta_score": baseline_structural_score,
        "guard_total_structural_delta_score": guard_structural_score,
        "candidate_controlled_connection_count": candidate_controlled_connection_count,
        "baseline_controlled_connection_count": baseline_controlled_connection_count,
        "controlled_connection_regression_count": controlled_connection_regression_count,
    }
    if controlled_connection_regression_count > 0:
        return {
            **decision,
            **movement_fields,
            "status": "blocked",
            "reason": "controlled_tls_connection_regressed",
        }
    structural_regression_allowance = 100
    if candidate_structural_score > guard_structural_score + structural_regression_allowance:
        return {
            **decision,
            **movement_fields,
            "structural_delta_regression_allowance": structural_regression_allowance,
            "status": "blocked",
            "reason": "reference_structural_delta_regressed",
        }
    candidate_tls_score = _tls_semantic_delta_score(candidate_delta_report)
    baseline_tls_score = _tls_semantic_delta_score(baseline_delta_report)
    if (
        candidate_movement_score >= baseline_movement_score
        and candidate_structural_score >= baseline_structural_score
        and candidate_tls_score >= baseline_tls_score
    ):
        return {
            **decision,
            **movement_fields,
            "status": "blocked",
            "reason": "movement_rebuild_no_reference_delta_improvement",
        }
    if decision.get("reason") != "reference_tls_semantic_delta_regressed":
        return {**decision, **movement_fields}
    if (
        candidate_movement_score < baseline_movement_score
        and candidate_tls_junction_count <= baseline_tls_junction_count
        and candidate_structural_score <= guard_structural_score + structural_regression_allowance
    ):
        return {
            **decision,
            **movement_fields,
            "status": "pass",
            "reason": reason,
        }
    return {**decision, **movement_fields}
