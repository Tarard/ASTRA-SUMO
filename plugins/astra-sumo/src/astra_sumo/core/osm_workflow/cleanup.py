"""run_osm_cleanup_workflow: the OSM cleanup workflow from download to the workflow record."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Mapping

from ..osm_area import osm_map_url_bbox
from ..connectivity import extract_largest_passenger_component_core, summarize_passenger_connectivity
from .record import write_osm_workflow_record
from ..connection_mode_audit import build_network_connection_mode_audit
from ..boundary_completeness import run_boundary_completeness_audit
from ..network.network_layers import (
    routes_through_controllers,
)
from ..network.network_permissions import apply_service_passenger_permissions
from ..network.network_plan import derive_network_plan, resolve_network_layers
from ..osm_network import audit_tls, build_osm_network, regional_map_baseline_for_bbox
from ..traffic_side import TRAFFIC_SIDES, resolve_traffic_side
from ..routeability_audit import run_routeability_audit
from ..standard_nema_binding import build_standard_nema_phase_binding
from ..tls.tls_aggregation import (
    build_tls_aggregation_variant,
)
from ..topology_audit import audit_topology_fragmentation
from ..workflow_review_html import build_workflow_review_html

from .helpers import (
    _boundary_completeness_gate_value,
    _build_gate_value,
    _candidate_fields,
    _connection_mode_gate_value,
    _gate_value,
    _junction_aggregation_summary,
    _load_review_decisions_file,
    _road_level_scope_fields,
    _supports_keyword,
    _tls_aggregation_preserves_controlled_connections,
    _tls_review_summary,
)

from .stages import (
    _blocked_road_level_scope_report,
    _connectivity_quality,
    _routeability_scale_profile,
    _should_run_tls_aggregation,
    _cleanup_outcome,
    _cleanup_review_required_gates,
    _tls_gate_value,
)
from .network_layers_section import _workflow_network_layers_section
from ._shared import _NETWORK_LAYER_ERRORS


def _routeability_long_signal_cycles(
    net_file: Path,
    routeability_report: Mapping[str, Any] | None,
    master_tls_cycles: Mapping[str, Any],
) -> dict[str, Any]:
    """Unfinished routeability vehicles whose routes pass a signal program with a long cycle.

    A vehicle can wait most of a long cycle at each such signal, so these routes may not finish inside the audit
    window for a reason the cycle report already names. Empty when the audit passed or no cycle is long.
    """
    long_cycle_ids = [str(row.get("tl_id", "")) for row in master_tls_cycles.get("long_cycle_controllers") or []]
    if not routeability_report or routeability_report.get("status") == "pass" or not long_cycle_ids:
        return {}
    vehicle_routes = (routeability_report.get("final_attempt") or {}).get("vehicle_routes") or {}
    unfinished = [*map(str, vehicle_routes.get("missing_vehicle_ids") or []),
                  *(str(row.get("vehicle_id", "")) for row in vehicle_routes.get("failures") or [])]
    route_file = Path(str(routeability_report.get("route_file", "") or ""))
    if not unfinished or not route_file.is_file():
        return {}
    try:
        context = routes_through_controllers(net_file, route_file, unfinished, long_cycle_ids)
    except _NETWORK_LAYER_ERRORS as exc:
        return {"status": "blocked", "reason": "routes_not_read", "error": f"{type(exc).__name__}: {exc}"}
    if context["vehicles_through_controllers_count"]:
        context["reason"] = "unfinished_routes_cross_long_signal_cycles"
    return context


# Gates of a run that stopped before its build.
_NOT_STARTED_GATES = {gate: "not_started" for gate in (
    "road_level_scope", "network_build", "tls_reality_audit", "connectivity", "routeability_audit", "netedit", "sumo_gui")}


def run_osm_cleanup_workflow(
    *,
    output_dir: Path,
    bbox: str,
    profile: Literal["standard"] = "standard",
    source_osm_path: Path | None = None,
    traffic_layers: str | set[str] | None = None,
    network_layers: str | set[str] | None = None,
    timeout_seconds: float = 240.0,
    traffic_side: Literal["auto", "right", "left"] = "auto",
) -> dict[str, Any]:
    if profile != "standard":
        raise ValueError("profile must be 'standard'; compare with a reference network after the build")
    if traffic_side not in TRAFFIC_SIDES:
        raise ValueError("traffic_side must be 'auto', 'right' or 'left'")
    if not traffic_layers:
        raise ValueError("traffic_layers is required")
    # Layers are cut from one master build; None takes the planned layers.
    requested_network_layers = resolve_network_layers(network_layers, traffic_layers)

    prefix = "sumo_osm_cleanup"
    overpass_url = "https://overpass-api.de/api/interpreter"
    netconvert_binary = "netconvert"
    sumo_binary = "sumo"

    area_input = (bbox or "").strip()
    bbox = osm_map_url_bbox(area_input) or area_input
    if not bbox:
        return {
            "status": "fail",
            "claim_status": "construction-invalid",
            "area_input": area_input,
            "area_resolution_status": "blocked",
            **_candidate_fields(None),
            "gate_status": {"area_confirmation": "fail", **_NOT_STARTED_GATES},
            "warnings": ["bbox is required for OSM network construction"],
        }
    area_status = "confirmed_by_input"
    network_plan = derive_network_plan(traffic_layers=traffic_layers, network_profile=profile)
    if network_plan.get("status") == "blocked":
        return _blocked_road_level_scope_report(
            area_input=area_input,
            area_status=area_status,
            place_report=None,
            cleaned_place_name="",
            bbox=bbox,
            network_plan=network_plan,
        )
    if network_plan.get("status") != "pass":
        return {
            "status": "fail",
            "claim_status": "construction-invalid",
            "area_input": area_input,
            "area_resolution_status": area_status,
            **_candidate_fields(None),
            "candidate_bbox": bbox,
            "user_confirmed_area": "confirmed_by_input",
            "network_plan_status": network_plan.get("network_plan_status", "failed"),
            "network_profile": network_plan.get("network_profile", ""),
            "network_detail_target": network_plan.get("network_detail_target", ""),
            "movement_layers": network_plan.get("movement_layers", []),
            "selected_highway_classes": network_plan.get("highway_classes", []),
            "service_passenger_policy": network_plan.get("service_passenger_policy", "sumo_default"),
            "network_plan": network_plan,
            "gate_status": {"area_confirmation": "pass", "road_level_scope": "fail",
                            **{gate: value for gate, value in _NOT_STARTED_GATES.items() if gate != "road_level_scope"}},
            "warnings": list(network_plan.get("warnings", [])),
        }
    selected_highway_classes = set(network_plan.get("highway_classes", []))
    build_kwargs: dict[str, Any] = {
        "bbox": bbox,
        "output_dir": output_dir,
        "prefix": prefix,
        "source_osm_path": source_osm_path,
        "allowed_highways": selected_highway_classes,
        "overpass_url": overpass_url,
        "timeout_seconds": timeout_seconds,
        "netconvert_profile": str(network_plan.get("netconvert_profile") or "vehicle_core"),
    }
    if build_kwargs["netconvert_profile"] == "multimodal":
        build_kwargs["multimodal_modes"] = list(network_plan.get("multimodal_modes", []))
    if _supports_keyword(build_osm_network, "netconvert_binary"):
        build_kwargs["netconvert_binary"] = netconvert_binary
    if _supports_keyword(build_osm_network, "clip_source_ways_to_bbox"):
        build_kwargs["clip_source_ways_to_bbox"] = True
    # SUMO builds right-hand traffic unless told otherwise; the side is resolved from the area's country.
    traffic_side_report = resolve_traffic_side(traffic_side, bbox, overpass_url=overpass_url,
                                               timeout_seconds=min(float(timeout_seconds), 120.0))
    if _supports_keyword(build_osm_network, "traffic_side"):
        build_kwargs["traffic_side"] = traffic_side_report["traffic_side"]
    build_report = build_osm_network(**build_kwargs)
    build_gate = _build_gate_value(build_report)
    if build_gate not in {"pass", "review_required"}:
        return {
            "status": "fail",
            "claim_status": "construction-invalid",
            "area_input": area_input,
            "area_resolution_status": area_status,
            **_candidate_fields(None),
            "user_confirmed_area": "confirmed_by_input",
            "network_plan_status": network_plan.get("network_plan_status", "confirmed"),
            "network_profile": network_plan.get("network_profile", ""),
            "reference_target": network_plan.get("reference_target", ""),
            "reference_net_file": network_plan.get("reference_net_file", ""),
            "network_detail_target": network_plan.get("network_detail_target", ""),
            "primary_network_layer": network_plan.get("primary_network_layer", ""),
            "auxiliary_modal_layers": network_plan.get("auxiliary_modal_layers", []),
            "movement_layers": network_plan.get("movement_layers", []),
            "selected_highway_classes": network_plan.get("highway_classes", []),
            "service_passenger_policy": network_plan.get("service_passenger_policy", "sumo_default"),
            "reference_policy": network_plan.get("reference_policy", {}),
            "build": build_report,
            "gate_status": {
                "area_confirmation": "pass",
                "road_level_scope": "pass",
                "network_build": build_gate,
                "tls_reality_audit": "not_started",
                "connectivity": "not_started",
                "routeability_audit": "not_started",
                "netedit": "not_started",
                "sumo_gui": "not_started",
            },
            "warnings": list(build_report.get("warnings", [])),
        }
    raw_net_file = Path(str(build_report["net_file"]))
    service_permission_report = apply_service_passenger_permissions(
        raw_net_file,
        policy=str(network_plan.get("service_passenger_policy", "sumo_default")),
        output_dir=output_dir / "service_permissions",
        netconvert_binary=netconvert_binary, sumo_binary=sumo_binary, timeout_seconds=timeout_seconds,
    )
    if service_permission_report.get("status") != "pass":
        return {
            "status": "fail",
            "claim_status": "construction-invalid",
            "area_input": area_input,
            "area_resolution_status": area_status,
            **_candidate_fields(None),
            "user_confirmed_area": "confirmed_by_input",
            "network_plan_status": network_plan.get("network_plan_status", "confirmed"),
            "network_profile": network_plan.get("network_profile", ""),
            "reference_target": network_plan.get("reference_target", ""),
            "reference_net_file": network_plan.get("reference_net_file", ""),
            "network_detail_target": network_plan.get("network_detail_target", ""),
            "primary_network_layer": network_plan.get("primary_network_layer", ""),
            "auxiliary_modal_layers": network_plan.get("auxiliary_modal_layers", []),
            "movement_layers": network_plan.get("movement_layers", []),
            "selected_highway_classes": network_plan.get("highway_classes", []),
            "service_passenger_policy": network_plan.get("service_passenger_policy", "sumo_default"),
            "reference_policy": network_plan.get("reference_policy", {}),
            "build": build_report,
            "service_passenger_permissions": service_permission_report,
            "gate_status": {
                "area_confirmation": "pass",
                "road_level_scope": "pass",
                "network_build": build_gate,
                "tls_reality_audit": "not_started",
                "connectivity": "not_started",
                "routeability_audit": "not_started",
                "netedit": "not_started",
                "sumo_gui": "not_started",
            },
            "warnings": list(build_report.get("warnings", [])) + list(service_permission_report.get("warnings", [])),
        }
    net_file = Path(str(service_permission_report.get("net_file") or raw_net_file))
    filtered_osm_value = build_report.get("filtered_osm_file") or build_report.get("source_osm_file")
    osm_file = Path(str(filtered_osm_value)) if filtered_osm_value else None
    tls_report = audit_tls(
        net_file=net_file,
        output_dir=output_dir / "tls_audit",
        prefix=f"{prefix}_tls_audit",
        osm_file=osm_file,
        google_maps_temporal_scope="current",
        google_maps_target_date=None,
    )
    tls_aggregation_report = None
    if _should_run_tls_aggregation(tls_report, build_tls_aggregation_variant):
        tls_aggregation_report = build_tls_aggregation_variant(
            net_file=net_file,
            tls_audit_report=tls_report,
            output_dir=output_dir / "tls_aggregation",
            prefix=f"{prefix}_tls_aggregation",
            timeout_seconds=timeout_seconds,
        )
        tls_variant_value = tls_aggregation_report.get("tls_aggregation_variant_file", "") if tls_aggregation_report else ""
        if (
            tls_aggregation_report.get("status") == "pass"
            and tls_variant_value
            and _tls_aggregation_preserves_controlled_connections(tls_aggregation_report)
        ):
            candidate_tls_net_file = Path(str(tls_variant_value))
            if candidate_tls_net_file.exists():
                net_file = candidate_tls_net_file
    # The traffic-light audit and aggregation above ran once on the master; every layer is cut from its result.
    master_net_file = net_file
    network_layers_section: dict[str, Any] | None = None
    if requested_network_layers:
        network_layers_section = _workflow_network_layers_section(
            master_net_file=master_net_file,
            layers=requested_network_layers,
            multimodal_master=build_kwargs["netconvert_profile"] == "multimodal",
            multimodal_modes=list(network_plan.get("multimodal_modes", [])),
            output_dir=output_dir,
            netconvert_binary=netconvert_binary,
            sumo_binary=sumo_binary,
            timeout_seconds=timeout_seconds,
            osm_file=osm_file,
        )
        # The passenger gates below run on the vehicle layer.
        net_file = network_layers_section["gate_net_file"]
    raw_connectivity_report = summarize_passenger_connectivity(net_file)
    connectivity_report = raw_connectivity_report
    connectivity_quality = _connectivity_quality(connectivity_report)
    connected_core_report = None
    connected_core_connectivity_report = None
    if connectivity_quality["strict_connectivity_status"] != "pass":
        connected_core_report = extract_largest_passenger_component_core(
            net_file,
            output_dir=output_dir / "connected_core",
            prefix=prefix,
            timeout_seconds=timeout_seconds,
        )
        core_file_value = connected_core_report.get("connected_core_file", "") if connected_core_report else ""
        if connected_core_report.get("status") == "pass" and core_file_value:
            candidate_core_file = Path(str(core_file_value))
            connected_core_connectivity_report = summarize_passenger_connectivity(candidate_core_file)
            connected_core_quality = _connectivity_quality(connected_core_connectivity_report)
            if connected_core_quality["strict_connectivity_status"] == "pass":
                net_file = candidate_core_file
                connectivity_report = connected_core_connectivity_report
                connectivity_quality = dict(connected_core_quality)
                connectivity_quality["network_quality"] = "connected-core"
    topology_audit_report = None
    topology_audit_report = audit_topology_fragmentation(
        net_file=net_file,
        output_dir=output_dir / "topology_audit",
        prefix=f"{prefix}_topology_audit",
        cluster_radius_m=30.0,
        min_cluster_nodes=3,
        osm_file=osm_file,
    )
    routeability_audit_report = None
    routeability_profile = _routeability_scale_profile(
        connectivity_report,
        requested_vehicle_count=None,
        requested_initial_end=None,
        requested_max_end=None,
    )
    routeability_audit_report = run_routeability_audit(
        net_file=net_file,
        output_dir=output_dir / "routeability_audit",
        prefix=f"{prefix}_routeability_audit",
        vehicle_count=routeability_profile["routeability_audit_vehicle_count"],
        initial_end=routeability_profile["routeability_audit_initial_end"],
        max_end=routeability_profile["routeability_audit_max_end"],
        timeout_seconds=timeout_seconds,
        # The question here is whether the network lets every trip through. A collision inside a junction whose
        # vehicles all finish their routes is a review item (SUMO's handling of large joined junctions, signal
        # programs without clearance), not a broken network. The two driver settings of the TUM Ingolstadt
        # model are not used: with --ignore-junction-blocker 15 this sample had one more junction collision in
        # Ingolstadt (2 against 1) and in central Dresden (1 against 0), and driving on after yellow raised the
        # junction collisions of the 1x Dresden load from 26 to 34; its signal programs have 2-3 s of all-red
        # after the yellow, the programs netconvert makes mostly have none.
        junction_collisions="review_required",
    )
    routeability_long_signal_cycles = _routeability_long_signal_cycles(
        net_file, routeability_audit_report, (network_layers_section or {}).get("master_tls_cycles") or {})
    connection_mode_audit_report = None
    connection_mode_audit_report = build_network_connection_mode_audit(
        net_file,
        output_dir=output_dir / "connection_mode_audit",
        prefix=f"{prefix}_connection_mode",
    )
    boundary_completeness_report = None
    # Every entry and exit of the request cut is loaded; the bbox decides which endpoints the cut created.
    boundary_completeness_report = run_boundary_completeness_audit(
        net_file=net_file,
        output_dir=output_dir / "boundary_completeness",
        prefix=f"{prefix}_boundary_completeness",
        boundary=bbox,
        timeout_seconds=timeout_seconds,
    )
    standard_nema_scan_report = None
    standard_nema_scan_report = build_standard_nema_phase_binding(
        net_file,
        output_dir=output_dir / "standard_nema_review",
        prefix=f"{prefix}_standard_nema",
        junction_id=None,
        run_runtime_checks=False,
        run_routeability=False,
    )
    # This workflow never opens a window; the review page and the NetEdit review files are its hand-over.
    netedit_report = {
        "status": "blocked",
        "claim_status": "diagnostic-demo",
        "netedit_status": "skipped",
        "netedit_network_file": str(net_file),
        "warnings": ["netedit launch disabled by caller"],
    }
    sumo_gui_report = {
        "status": "blocked",
        "claim_status": "diagnostic-demo",
        "sumo_gui_status": "skipped",
        "sumo_gui_binary": None,
        "sumo_gui_process_id": None,
        "sumo_gui_config_file": "",
        "sumo_gui_network_file": str(net_file),
        "warnings": ["sumo-gui launch disabled by caller"],
    }
    supplied_review_decisions, review_decisions_source_status, review_decisions_source_error = (
        _load_review_decisions_file(None)
    )
    tls_summary = _tls_review_summary(tls_report, review_decisions=supplied_review_decisions)
    junction_aggregation_summary = _junction_aggregation_summary(topology_audit_report)
    warnings = []
    for child in (
        build_report,
        service_permission_report,
        tls_report,
        tls_aggregation_report or {},
        network_layers_section or {},
        raw_connectivity_report,
        connected_core_report or {},
        connected_core_connectivity_report or {},
        connectivity_report,
        topology_audit_report or {},
        routeability_audit_report or {},
        connection_mode_audit_report or {},
        boundary_completeness_report or {},
        standard_nema_scan_report or {},
        netedit_report,
        sumo_gui_report,
    ):
        warnings.extend(str(item) for item in child.get("warnings", []))
    if routeability_long_signal_cycles.get("vehicles_through_controllers_count"):
        warnings.append(
            f"{routeability_long_signal_cycles['vehicles_through_controllers_count']} of "
            f"{routeability_long_signal_cycles['vehicle_count']} unfinished routeability vehicles pass a signal "
            "program with a long cycle; inspect routeability_long_signal_cycles and master_tls_cycles."
        )
    if tls_summary["tls_review_complete"] == "no":
        warnings.append("TLS reality review still requires human Google Maps/current-or-user-targeted map inspection")
    if tls_aggregation_report is not None and tls_aggregation_report.get("tls_aggregation_status") == "variant_created_for_review":
        warnings.append(
            "TLS aggregation created a separate review variant; compare physical TLS clusters in Netedit and Google Maps "
            "before adopting it as the clean signal network"
        )
    if connectivity_quality["quality_warning"]:
        warnings.append(str(connectivity_quality["quality_warning"]))
    if topology_audit_report is not None and topology_audit_report.get("topology_fragmentation_status") == "needs_review":
        warnings.append("topology fragmentation audit needs human review before treating the network as clean")
    if junction_aggregation_summary["junction_aggregation_candidate_count"]:
        warnings.append(
            "junction aggregation audit identified "
            f"{junction_aggregation_summary['junction_aggregation_candidate_count']} possible physical-intersection "
            "aggregation candidate(s); inspect the candidate CSV and map-review links before destructive joining"
        )
    warnings = list(dict.fromkeys(warnings))
    gate_status = {
        "area_confirmation": "pass",
        "road_level_scope": "pass",
        "network_build": build_gate,
        "tls_reality_audit": _tls_gate_value(tls_report, tls_summary),
        "connectivity": str(connectivity_quality["connectivity_gate"]),
        "netedit": _gate_value(netedit_report),
        "sumo_gui": _gate_value(sumo_gui_report),
    }
    if tls_aggregation_report is not None:
        gate_status["tls_aggregation"] = "blocked" if tls_aggregation_report.get("status") == "pass" else _gate_value(tls_aggregation_report)
    if topology_audit_report is not None:
        gate_status["topology_audit"] = _gate_value(topology_audit_report)
    if routeability_audit_report is not None:
        gate_status["routeability_audit"] = (
            "review_required"
            if routeability_audit_report.get("status") == "review_required"
            else _gate_value(routeability_audit_report)
        )
    gate_status["connection_mode_audit"] = _connection_mode_gate_value(
        connection_mode_audit_report
    )
    gate_status["boundary_completeness"] = _boundary_completeness_gate_value(boundary_completeness_report)
    gate_status["standard_nema_scan"] = (
        "skipped" if standard_nema_scan_report is None else _gate_value(standard_nema_scan_report)
    )
    if network_layers_section is not None:
        gate_status["network_layers"] = network_layers_section["gate"]
        gate_status["master_tls_cycles"] = str(network_layers_section["master_tls_cycles"].get("gate", "blocked"))
    gate_status["traffic_side"] = str(traffic_side_report.get("gate", "review_required"))
    # A blocked topology audit means suspicious dense junction clusters were found: a review item, not a broken
    # network.
    topology_review_when_blocked = ("topology_audit",)
    structure_ok = (
        gate_status["network_build"] in {"pass", "review_required"}
        and gate_status["connectivity"] in {"pass", "partial"}
        and gate_status.get("topology_audit", "skipped") in {"pass", "blocked", "skipped"}
        and gate_status.get("routeability_audit", "skipped") in {"pass", "blocked", "review_required", "skipped"}
        and gate_status.get("connection_mode_audit", "skipped")
        in {"pass", "review_required", "skipped"}
        and gate_status.get("boundary_completeness", "skipped") in {"pass", "blocked", "review_required", "skipped"}
        and gate_status.get("standard_nema_scan", "skipped") in {"pass", "skipped"}
        and gate_status.get("network_layers", "skipped") in {"pass", "review_required", "skipped"}
        and gate_status.get("master_tls_cycles", "skipped") in {"pass", "review_required", "skipped"}
        and gate_status.get("traffic_side", "skipped") in {"pass", "review_required", "skipped"}
        and gate_status["netedit"] in {"pass", "blocked"}
        and gate_status["sumo_gui"] in {"pass", "blocked"}
    )
    review_required_gates = _cleanup_review_required_gates(
        gate_status,
        {
            "network_build": build_report,
            "tls_reality_audit": tls_summary,
            "topology_audit": topology_audit_report,
            "routeability_audit": routeability_audit_report,
            "connection_mode_audit": connection_mode_audit_report,
            "boundary_completeness": boundary_completeness_report,
            "network_layers": network_layers_section,
            "master_tls_cycles": (None if network_layers_section is None
                                  else network_layers_section["master_tls_cycles"]),
            "traffic_side": traffic_side_report,
        },
        review_when_blocked=topology_review_when_blocked,
    )
    if gate_status.get("network_layers") == "blocked":
        # A blocked layer fails the run; the layers under review keep their reasons.
        review_required_gates.extend({"gate": "network_layers", "layer": layer, "reason": reason}
                                     for layer, reason in network_layers_section["review_layers"].items())
    workflow_status, workflow_claim = _cleanup_outcome(
        structure_ok,
        gate_status["tls_reality_audit"],
        [entry["gate"] for entry in review_required_gates],
    )
    bbox_regional_map_baseline = regional_map_baseline_for_bbox(bbox, label="SUMO network area")
    tls_regional_map_baseline = dict(tls_summary.get("regional_map_baseline") or {})
    provider_counts = tls_regional_map_baseline.get("regional_map_provider_counts")
    has_tls_regional_rows = not isinstance(provider_counts, dict) or any(int(count) > 0 for count in provider_counts.values())
    regional_map_baseline = tls_regional_map_baseline if tls_regional_map_baseline and has_tls_regional_rows else bbox_regional_map_baseline
    report = {
        "status": workflow_status,
        "claim_status": workflow_claim,
        "review_required_gates": review_required_gates,
        "traffic_side": traffic_side_report,
        "area_input": area_input,
        "area_resolution_status": area_status,
        **_candidate_fields(None),
            "candidate_bbox": bbox,
        "user_confirmed_area": "confirmed_by_input",
        "road_level_scope_status": "confirmed",
        "network_plan_status": network_plan.get("network_plan_status", "confirmed"),
        "network_profile": network_plan.get("network_profile", ""),
        "network_detail_target": network_plan.get("network_detail_target", ""),
        "primary_network_layer": network_plan.get("primary_network_layer", ""),
        "movement_layers": network_plan.get("movement_layers", []),
        "selected_highway_classes": network_plan.get("highway_classes", []),
        "vehicle_core_highway_classes": network_plan.get("vehicle_core_highway_classes", network_plan.get("highway_classes", [])),
        "service_passenger_policy": network_plan.get("service_passenger_policy", "sumo_default"),
        "network_plan": network_plan,
        **_road_level_scope_fields(),
        "map_baseline_source": regional_map_baseline["regional_map_provider"],
        "regional_map_baseline": regional_map_baseline,
        "map_temporal_scope": "current",
        **tls_summary,
        "tls_physical_cluster_count": tls_aggregation_report.get("tls_physical_cluster_count", tls_summary["tls_cluster_count"])
        if tls_aggregation_report is not None
        else tls_summary["tls_cluster_count"],
        "tls_aggregation_status": "skipped"
        if tls_aggregation_report is None
        else tls_aggregation_report.get("tls_aggregation_status", tls_aggregation_report.get("status", "fail")),
        "tls_aggregation_variant_file": ""
        if tls_aggregation_report is None
        else str(tls_aggregation_report.get("tls_aggregation_variant_file", "")),
        "tls_aggregation_plan_file": ""
        if tls_aggregation_report is None
        else str(tls_aggregation_report.get("tls_aggregation_plan_file", "")),
        "tls_aggregation_representatives_file": ""
        if tls_aggregation_report is None
        else str(tls_aggregation_report.get("tls_aggregation_representatives_file", "")),
        "tls_aggregated_traffic_light_junction_count": ""
        if tls_aggregation_report is None
        else tls_aggregation_report.get("tls_aggregated_traffic_light_junction_count", ""),
        "tls_aggregated_tl_logic_count": ""
        if tls_aggregation_report is None
        else tls_aggregation_report.get("tls_aggregated_tl_logic_count", ""),
        "tls_aggregated_controlled_connection_count": ""
        if tls_aggregation_report is None
        else tls_aggregation_report.get("tls_aggregated_controlled_connection_count", ""),
        "tls_aggregated_tl_connection_missing_linkindex_count": ""
        if tls_aggregation_report is None
        else tls_aggregation_report.get("tls_aggregated_tl_connection_missing_linkindex_count", ""),
        "tls_controlled_connection_preservation_status": "skipped"
        if tls_aggregation_report is None
        else str(tls_aggregation_report.get("tls_controlled_connection_preservation_status", "pass")),
        "tls_controlled_connection_regression_count": 0
        if tls_aggregation_report is None
        else tls_aggregation_report.get("tls_controlled_connection_regression_count", 0),
        "connectivity_status": connectivity_report.get("connectivity_status", connectivity_report.get("status", "fail")),
        "raw_connectivity_status": raw_connectivity_report.get("connectivity_status", raw_connectivity_report.get("status", "fail")),
        "strict_connectivity_status": connectivity_quality["strict_connectivity_status"],
        "connectivity_main_component_ratio": connectivity_quality["connectivity_main_component_ratio"],
        "network_quality": connectivity_quality["network_quality"],
        "passenger_edge_count": connectivity_report.get("passenger_edge_count", 0),
        "passenger_component_count": connectivity_report.get("passenger_component_count", 0),
        "largest_component_edge_count": connectivity_report.get("largest_component_edge_count", 0),
        "raw_passenger_edge_count": raw_connectivity_report.get("passenger_edge_count", 0),
        "raw_passenger_component_count": raw_connectivity_report.get("passenger_component_count", 0),
        "raw_largest_component_edge_count": raw_connectivity_report.get("largest_component_edge_count", 0),
        "topology_fragmentation_status": "skipped" if topology_audit_report is None else topology_audit_report.get("topology_fragmentation_status", topology_audit_report.get("status", "fail")),
        "suspicious_topology_cluster_count": 0 if topology_audit_report is None else topology_audit_report.get("suspicious_cluster_count", 0),
        "max_topology_cluster_node_count": 0 if topology_audit_report is None else topology_audit_report.get("max_cluster_node_count", 0),
        "topology_audit_clusters_file": "" if topology_audit_report is None else str(topology_audit_report.get("clusters_file", "")),
        **junction_aggregation_summary,
        **routeability_profile,
        "routeability_audit_status": "skipped" if routeability_audit_report is None else routeability_audit_report.get("routeability_status", routeability_audit_report.get("status", "fail")),
        "routeability_audit_report_file": "" if routeability_audit_report is None else str(routeability_audit_report.get("report_file", "")),
        "connection_mode_audit_status": "skipped"
        if connection_mode_audit_report is None
        else str(connection_mode_audit_report.get("status", "fail")),
        "connection_mode_audit_pass_count": 0
        if connection_mode_audit_report is None
        else int(connection_mode_audit_report.get("pass_count", 0)),
        "connection_mode_audit_review_required_count": 0
        if connection_mode_audit_report is None
        else int(connection_mode_audit_report.get("review_required_count", 0)),
        "connection_mode_audit_report_file": ""
        if connection_mode_audit_report is None
        else str(connection_mode_audit_report.get("report_file", "")),
        "connection_mode_review_overlay_file": ""
        if connection_mode_audit_report is None
        else str(connection_mode_audit_report.get("review_overlay_file", "")),
        "connection_mode_manifest_file": ""
        if connection_mode_audit_report is None
        else str(connection_mode_audit_report.get("manifest_file", "")),
        "boundary_completeness_status": gate_status["boundary_completeness"],
        "boundary_completeness_reasons": []
        if boundary_completeness_report is None
        else list(boundary_completeness_report.get("reasons", [])),
        "boundary_completeness_finding_count": 0
        if boundary_completeness_report is None
        else int(boundary_completeness_report.get("finding_count", 0)),
        "boundary_completeness_vehicle_count": 0
        if boundary_completeness_report is None
        else int((boundary_completeness_report.get("load") or {}).get("vehicle_count", 0)),
        "boundary_completeness_arrived_count": 0
        if boundary_completeness_report is None
        else int((boundary_completeness_report.get("load") or {}).get("arrived_count", 0)),
        "boundary_completeness_report_file": ""
        if boundary_completeness_report is None
        else str(boundary_completeness_report.get("report_file", "")),
        "boundary_completeness_endpoints_file": ""
        if boundary_completeness_report is None
        else str(boundary_completeness_report.get("endpoints_file", "")),
        "boundary_completeness_review_overlay_file": ""
        if boundary_completeness_report is None
        else str(boundary_completeness_report.get("review_overlay_file", "")),
        "standard_nema_scan_status": "skipped"
        if standard_nema_scan_report is None
        else str(standard_nema_scan_report.get("nema_binding_status", standard_nema_scan_report.get("status", "fail"))),
        "standard_nema_eligible_count": 0
        if standard_nema_scan_report is None
        else int((standard_nema_scan_report.get("scan_counts") or {}).get("eligible_count", 0)),
        "standard_nema_review_required_count": 0
        if standard_nema_scan_report is None
        else int((standard_nema_scan_report.get("scan_counts") or {}).get("review_required_count", 0)),
        "standard_nema_report_file": ""
        if standard_nema_scan_report is None
        else str(standard_nema_scan_report.get("report_file", "")),
        "standard_nema_connection_mode_report_file": ""
        if standard_nema_scan_report is None
        else str(standard_nema_scan_report.get("connection_mode_report_file", "")),
        "standard_nema_review_overlay_file": ""
        if standard_nema_scan_report is None
        else str(standard_nema_scan_report.get("review_overlay_file", "")),
        "standard_nema_review_html_file": ""
        if standard_nema_scan_report is None
        else str(standard_nema_scan_report.get("review_html_file", "")),
        "netedit_network_file": netedit_report.get("netedit_network_file", str(net_file)),
        "sumo_gui_network_file": sumo_gui_report.get("sumo_gui_network_file", str(net_file)),
        "net_file": str(net_file),
        "raw_net_file": str(raw_net_file),
        "master_net_file": str(master_net_file),
        "network_layers": {} if network_layers_section is None else network_layers_section["network_layers"],
        "master_tls_cycles": {} if network_layers_section is None else network_layers_section["master_tls_cycles"],
        # The network the passenger gates started from, before any connected-core pruning.
        "passenger_gate_net_file": (
            "" if network_layers_section is None else str(network_layers_section["gate_net_file"])
        ),
        "connected_core_file": "" if connected_core_report is None else str(connected_core_report.get("connected_core_file", "")),
        "connected_core_discarded_components_review_file": ""
        if connected_core_report is None
        else str(connected_core_report.get("discarded_components_review_file", "")),
        "filtered_osm_file": str(filtered_osm_value) if filtered_osm_value else "",
        "build": build_report,
        "service_passenger_permissions": service_permission_report,
        "tls_audit": tls_report,
        "tls_aggregation": tls_aggregation_report or {},
        "raw_connectivity": raw_connectivity_report,
        "connected_core": connected_core_report or {},
        "connected_core_connectivity": connected_core_connectivity_report or {},
        "connectivity": connectivity_report,
        "topology_audit": topology_audit_report or {},
        "routeability_audit": routeability_audit_report or {},
        "connection_mode_audit": connection_mode_audit_report or {},
        "boundary_completeness": boundary_completeness_report or {},
        "standard_nema_scan": standard_nema_scan_report or {},
        "netedit": netedit_report,
        "sumo_gui": sumo_gui_report,
        "gate_status": gate_status,
        "warnings": warnings,
        "osm_preview_url": "",
        "default_routeability_layer": network_plan.get("default_routeability_layer", ""),
        "default_netedit_comparison_layer": network_plan.get("default_netedit_comparison_layer", ""),
        "comparison_scope_mode": network_plan.get("comparison_scope_mode", ""),
        "auxiliary_modal_layers": network_plan.get("auxiliary_modal_layers", []),
        "auxiliary_modal_highway_classes": network_plan.get("auxiliary_modal_highway_classes", {}),
        "experiment_readiness": "no",
        "small_component_count": connectivity_report.get("small_component_count", 0),
        "isolated_passenger_edge_count": connectivity_report.get("isolated_passenger_edge_count", 0),
        "raw_isolated_passenger_edge_count": raw_connectivity_report.get("isolated_passenger_edge_count", 0),
        "connection_mode_audit_fail_count": 0
        if connection_mode_audit_report is None
        else int(connection_mode_audit_report.get("fail_count", 0)),
        "netedit_status": netedit_report.get("netedit_status", "failed"),
        "sumo_gui_status": sumo_gui_report.get("sumo_gui_status", "failed"),
        "routeability_long_signal_cycles": routeability_long_signal_cycles,
    }
    report["review_decisions_source_file"] = ""
    report["review_decisions_source_status"] = review_decisions_source_status
    report["review_decisions_source_error"] = review_decisions_source_error
    if supplied_review_decisions is not None:
        report["review_decisions"] = supplied_review_decisions
    workflow_review_html_report = build_workflow_review_html(
        output_dir=output_dir / "review",
        prefix=f"{prefix}_workflow_review",
        title="SUMO Network Review",
        claim_status=str(report["claim_status"]),
        summary=report,
        net_file=report.get("net_file"),
        raw_net_file=report.get("raw_net_file"),
        connected_core_file=report.get("connected_core_file"),
        tls_review_file=report.get("tls_review_file"),
        topology_audit_report=topology_audit_report,
        topology_audit_report_file=report.get("topology_audit_clusters_file"),
        routeability_audit_report=routeability_audit_report,
        routeability_audit_report_file=report.get("routeability_audit_report_file"),
        gate_status=gate_status,
        warnings=warnings,
    )
    netedit_review_sumocfg = workflow_review_html_report.get("netedit_review_sumocfg_file", "")
    netedit_review_selection_files = list(workflow_review_html_report.get("netedit_review_selection_files", []) or [])
    netedit_review_viewsettings_files = list(workflow_review_html_report.get("netedit_review_viewsettings_files", []) or [])
    netedit_review_launch_report = {
        "status": "blocked",
        "claim_status": "diagnostic-demo",
        "netedit_status": "skipped",
        "netedit_input_file": str(netedit_review_sumocfg),
        "netedit_open_mode": "sumocfg",
        "warnings": ["netedit review launch disabled by caller" if netedit_review_sumocfg
                     else "netedit review config was not generated"],
    }
    report.update(
        {
            "workflow_review_html_status": workflow_review_html_report.get("workflow_review_html_status", "fail"),
            "workflow_review_html_file": workflow_review_html_report.get("workflow_review_html_file", ""),
            "workflow_review_net_file": workflow_review_html_report.get("workflow_review_net_file", ""),
            "workflow_report_file": workflow_review_html_report.get("workflow_report_file", ""),
            "review_manifest_file": workflow_review_html_report.get("review_manifest_file", ""),
            "artifact_hash_gate": workflow_review_html_report.get("artifact_hash_gate", {}),
            "artifact_hash_gate_status": workflow_review_html_report.get("artifact_hash_gate_status", "fail"),
            "artifact_hashes": workflow_review_html_report.get("artifact_hashes", {}),
            "network_overview_png": workflow_review_html_report.get("network_overview_png", ""),
            "problem_overlay_png": workflow_review_html_report.get("problem_overlay_png", ""),
            "reference_comparison_png": workflow_review_html_report.get("reference_comparison_png", ""),
            "cluster_zoom_pngs": workflow_review_html_report.get("cluster_zoom_pngs", []),
            "netedit_review_additional_file": workflow_review_html_report.get("netedit_review_additional_file", ""),
            "netedit_review_sumocfg_file": workflow_review_html_report.get("netedit_review_sumocfg_file", ""),
            "netedit_review_command": workflow_review_html_report.get("netedit_review_command", ""),
            "netedit_review_selection_files": netedit_review_selection_files,
            "netedit_review_viewsettings_files": netedit_review_viewsettings_files,
            "claim_tiers": workflow_review_html_report.get("claim_tiers", {}),
            "review_decisions_file": workflow_review_html_report.get("review_decisions_file", ""),
            "review_decisions_status": workflow_review_html_report.get("review_decisions_status", "pending"),
            "review_overlay_location_count": workflow_review_html_report.get("review_overlay_location_count", 0),
            "review_overlay_category_counts": workflow_review_html_report.get(
                "review_overlay_category_counts", {}
            ),
            "netedit_review_launch_status": netedit_review_launch_report.get("netedit_status", "not_started"),
            "netedit_review_launch_process_id": netedit_review_launch_report.get("netedit_process_id"),
            "netedit_review_launch_file": netedit_review_launch_report.get("netedit_input_file", ""),
            "netedit_review_launch": netedit_review_launch_report,
            "human_review_required_count": workflow_review_html_report.get("human_review_required_count", 0),
            "workflow_review_html": workflow_review_html_report,
        }
    )
    # The one-screen project record: stage rows, first incomplete stage, next action and the network handoff.
    report.update(write_osm_workflow_record(report, output_dir=output_dir))
    return report
