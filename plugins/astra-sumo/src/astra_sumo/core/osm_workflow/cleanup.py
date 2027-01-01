"""run_osm_cleanup_workflow: the OSM cleanup workflow from download to the workflow record."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Mapping

from ..osm_area import osm_map_url_bbox
from ..connectivity import extract_largest_passenger_component_core, summarize_passenger_connectivity
from .record import write_osm_workflow_record
from ..car_network import one_road_for_cars
from ..connection_mode_audit import build_network_connection_mode_audit
from ..boundary_completeness import run_boundary_completeness_audit
from ..junction_lights import one_light_per_junction
from ..network.network_layers import (
    routes_through_controllers,
)
from ..network.network_permissions import apply_service_passenger_permissions
from ..network.network_plan import derive_network_plan, resolve_network_layers
from ..one_stage_lights import keep_planned_cycles
from ..osm_time_bans import read_window, write_time_bans
from ..osm_network import audit_tls, build_osm_network, regional_map_baseline_for_bbox
from ..traffic_side import TRAFFIC_SIDES, resolve_traffic_side
from ..routeability_audit import run_routeability_audit
from ..standard_nema_binding import build_standard_nema_phase_binding
from ..tls.tls_aggregation import (
    build_tls_aggregation_variant,
)
from ..topology_audit import audit_topology_fragmentation
from ..twin_supply import replanned_network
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


class _Run:
    """The state of one workflow run: its request and whatever the stages so far have produced."""

    result: dict[str, Any] | None = None

    def __init__(self, **request: Any) -> None:
        self.__dict__.update(request)


def _plan(r: _Run) -> None:
    """Check the request, resolve the area and derive the network plan."""
    if r.profile != "standard":
        raise ValueError("profile must be 'standard'; compare with a reference network after the build")
    if r.traffic_side not in TRAFFIC_SIDES:
        raise ValueError("traffic_side must be 'auto', 'right' or 'left'")
    if not r.traffic_layers:
        raise ValueError("traffic_layers is required")
    if r.scenario_window is not None:
        read_window(r.scenario_window)
    # Layers are cut from one master build; None takes the planned layers.
    r.requested_network_layers = resolve_network_layers(r.network_layers, r.traffic_layers)

    r.prefix = "sumo_osm_cleanup"
    r.overpass_url = "https://overpass-api.de/api/interpreter"
    r.netconvert_binary = "netconvert"
    r.sumo_binary = "sumo"

    r.area_input = (r.bbox or "").strip()
    r.bbox = osm_map_url_bbox(r.area_input) or r.area_input
    if not r.bbox:
        r.result = {
            "status": "fail",
            "claim_status": "construction-invalid",
            "area_input": r.area_input,
            "area_resolution_status": "blocked",
            **_candidate_fields(None),
            "gate_status": {"area_confirmation": "fail", **_NOT_STARTED_GATES},
            "warnings": ["bbox is required for OSM network construction"],
        }
        return
    r.area_status = "confirmed_by_input"
    r.network_plan = derive_network_plan(traffic_layers=r.traffic_layers, network_profile=r.profile)
    if r.network_plan.get("status") == "blocked":
        r.result = _blocked_road_level_scope_report(
            area_input=r.area_input,
            area_status=r.area_status,
            place_report=None,
            cleaned_place_name="",
            bbox=r.bbox,
            network_plan=r.network_plan,
        )
        return
    if r.network_plan.get("status") != "pass":
        r.result = {
            "status": "fail",
            "claim_status": "construction-invalid",
            "area_input": r.area_input,
            "area_resolution_status": r.area_status,
            **_candidate_fields(None),
            "candidate_bbox": r.bbox,
            "user_confirmed_area": "confirmed_by_input",
            "network_plan_status": r.network_plan.get("network_plan_status", "failed"),
            "network_profile": r.network_plan.get("network_profile", ""),
            "network_detail_target": r.network_plan.get("network_detail_target", ""),
            "movement_layers": r.network_plan.get("movement_layers", []),
            "selected_highway_classes": r.network_plan.get("highway_classes", []),
            "service_passenger_policy": r.network_plan.get("service_passenger_policy", "sumo_default"),
            "network_plan": r.network_plan,
            "gate_status": {"area_confirmation": "pass", "road_level_scope": "fail",
                            **{gate: value for gate, value in _NOT_STARTED_GATES.items() if gate != "road_level_scope"}},
            "warnings": list(r.network_plan.get("warnings", [])),
        }
        return


def _build_master(r: _Run) -> None:
    """Build the master network from OSM and apply the service-road permissions."""
    r.selected_highway_classes = set(r.network_plan.get("highway_classes", []))
    r.build_kwargs: dict[str, Any] = {
        "bbox": r.bbox,
        "output_dir": r.output_dir,
        "prefix": r.prefix,
        "source_osm_path": r.source_osm_path,
        "allowed_highways": r.selected_highway_classes,
        "overpass_url": r.overpass_url,
        "timeout_seconds": r.timeout_seconds,
        "netconvert_profile": str(r.network_plan.get("netconvert_profile") or "vehicle_core"),
    }
    if r.build_kwargs["netconvert_profile"] == "multimodal":
        r.build_kwargs["multimodal_modes"] = list(r.network_plan.get("multimodal_modes", []))
    if _supports_keyword(build_osm_network, "netconvert_binary"):
        r.build_kwargs["netconvert_binary"] = r.netconvert_binary
    if _supports_keyword(build_osm_network, "clip_source_ways_to_bbox"):
        r.build_kwargs["clip_source_ways_to_bbox"] = True
    # SUMO builds right-hand traffic unless told otherwise; the side is resolved from the area's country.
    r.traffic_side_report = resolve_traffic_side(r.traffic_side, r.bbox, overpass_url=r.overpass_url,
                                               timeout_seconds=min(float(r.timeout_seconds), 120.0))
    if _supports_keyword(build_osm_network, "traffic_side"):
        r.build_kwargs["traffic_side"] = r.traffic_side_report["traffic_side"]
    if r.lane_evidence_file is not None:
        r.build_kwargs["lane_evidence_file"] = Path(r.lane_evidence_file).resolve(strict=True)
    r.build_report = build_osm_network(**r.build_kwargs)
    r.build_gate = _build_gate_value(r.build_report)
    if r.build_gate not in {"pass", "review_required"}:
        r.result = {
            "status": "fail",
            "claim_status": "construction-invalid",
            "area_input": r.area_input,
            "area_resolution_status": r.area_status,
            **_candidate_fields(None),
            "user_confirmed_area": "confirmed_by_input",
            "network_plan_status": r.network_plan.get("network_plan_status", "confirmed"),
            "network_profile": r.network_plan.get("network_profile", ""),
            "reference_target": r.network_plan.get("reference_target", ""),
            "reference_net_file": r.network_plan.get("reference_net_file", ""),
            "network_detail_target": r.network_plan.get("network_detail_target", ""),
            "primary_network_layer": r.network_plan.get("primary_network_layer", ""),
            "auxiliary_modal_layers": r.network_plan.get("auxiliary_modal_layers", []),
            "movement_layers": r.network_plan.get("movement_layers", []),
            "selected_highway_classes": r.network_plan.get("highway_classes", []),
            "service_passenger_policy": r.network_plan.get("service_passenger_policy", "sumo_default"),
            "reference_policy": r.network_plan.get("reference_policy", {}),
            "build": r.build_report,
            "gate_status": {
                "area_confirmation": "pass",
                "road_level_scope": "pass",
                "network_build": r.build_gate,
                "tls_reality_audit": "not_started",
                "connectivity": "not_started",
                "routeability_audit": "not_started",
                "netedit": "not_started",
                "sumo_gui": "not_started",
            },
            "warnings": list(r.build_report.get("warnings", [])),
        }
        return
    r.raw_net_file = Path(str(r.build_report["net_file"]))
    r.service_permission_report = apply_service_passenger_permissions(
        r.raw_net_file,
        policy=str(r.network_plan.get("service_passenger_policy", "sumo_default")),
        output_dir=r.output_dir / "service_permissions",
        netconvert_binary=r.netconvert_binary, sumo_binary=r.sumo_binary, timeout_seconds=r.timeout_seconds,
    )
    if r.service_permission_report.get("status") != "pass":
        r.result = {
            "status": "fail",
            "claim_status": "construction-invalid",
            "area_input": r.area_input,
            "area_resolution_status": r.area_status,
            **_candidate_fields(None),
            "user_confirmed_area": "confirmed_by_input",
            "network_plan_status": r.network_plan.get("network_plan_status", "confirmed"),
            "network_profile": r.network_plan.get("network_profile", ""),
            "reference_target": r.network_plan.get("reference_target", ""),
            "reference_net_file": r.network_plan.get("reference_net_file", ""),
            "network_detail_target": r.network_plan.get("network_detail_target", ""),
            "primary_network_layer": r.network_plan.get("primary_network_layer", ""),
            "auxiliary_modal_layers": r.network_plan.get("auxiliary_modal_layers", []),
            "movement_layers": r.network_plan.get("movement_layers", []),
            "selected_highway_classes": r.network_plan.get("highway_classes", []),
            "service_passenger_policy": r.network_plan.get("service_passenger_policy", "sumo_default"),
            "reference_policy": r.network_plan.get("reference_policy", {}),
            "build": r.build_report,
            "service_passenger_permissions": r.service_permission_report,
            "gate_status": {
                "area_confirmation": "pass",
                "road_level_scope": "pass",
                "network_build": r.build_gate,
                "tls_reality_audit": "not_started",
                "connectivity": "not_started",
                "routeability_audit": "not_started",
                "netedit": "not_started",
                "sumo_gui": "not_started",
            },
            "warnings": list(r.build_report.get("warnings", [])) + list(r.service_permission_report.get("warnings", [])),
        }
        return
    r.net_file = Path(str(r.service_permission_report.get("net_file") or r.raw_net_file))


def _audit_and_join_signals(r: _Run) -> None:
    """Audit the traffic lights of the master and join each physical cluster under one controller."""
    r.filtered_osm_value = r.build_report.get("filtered_osm_file") or r.build_report.get("source_osm_file")
    r.osm_file = Path(str(r.filtered_osm_value)) if r.filtered_osm_value else None
    r.tls_report = audit_tls(
        net_file=r.net_file,
        output_dir=r.output_dir / "tls_audit",
        prefix=f"{r.prefix}_tls_audit",
        osm_file=r.osm_file,
        google_maps_temporal_scope="current",
        google_maps_target_date=None,
    )
    r.tls_aggregation_report = None
    if _should_run_tls_aggregation(r.tls_report, build_tls_aggregation_variant):
        r.tls_aggregation_report = build_tls_aggregation_variant(
            net_file=r.net_file,
            tls_audit_report=r.tls_report,
            output_dir=r.output_dir / "tls_aggregation",
            prefix=f"{r.prefix}_tls_aggregation",
            timeout_seconds=r.timeout_seconds,
        )
        r.tls_variant_value = r.tls_aggregation_report.get("tls_aggregation_variant_file", "") if r.tls_aggregation_report else ""
        if (
            r.tls_aggregation_report.get("status") == "pass"
            and r.tls_variant_value
            and _tls_aggregation_preserves_controlled_connections(r.tls_aggregation_report)
        ):
            r.candidate_tls_net_file = Path(str(r.tls_variant_value))
            if r.candidate_tls_net_file.exists():
                r.net_file = r.candidate_tls_net_file


def _cut_layers(r: _Run) -> None:
    """Cut the requested layers from the master; the passenger gates then run on the vehicle layer."""
    # The traffic-light audit and aggregation above ran once on the master; every layer is cut from its result.
    r.master_net_file = r.net_file
    r.network_layers_section: dict[str, Any] | None = None
    if r.requested_network_layers:
        r.network_layers_section = _workflow_network_layers_section(
            master_net_file=r.master_net_file,
            layers=r.requested_network_layers,
            multimodal_master=r.build_kwargs["netconvert_profile"] == "multimodal",
            multimodal_modes=list(r.network_plan.get("multimodal_modes", [])),
            output_dir=r.output_dir,
            netconvert_binary=r.netconvert_binary,
            sumo_binary=r.sumo_binary,
            timeout_seconds=r.timeout_seconds,
            osm_file=r.osm_file,
        )
        # The passenger gates below run on the vehicle layer.
        r.net_file = r.network_layers_section["gate_net_file"]


def _check_connectivity(r: _Run) -> None:
    """Measure passenger connectivity and fall back to the largest connected core when it is not strict."""
    r.raw_connectivity_report = summarize_passenger_connectivity(r.net_file)
    r.connectivity_report = r.raw_connectivity_report
    r.connectivity_quality = _connectivity_quality(r.connectivity_report)
    r.connected_core_report = None
    r.connected_core_connectivity_report = None
    if r.connectivity_quality["strict_connectivity_status"] != "pass":
        r.connected_core_report = extract_largest_passenger_component_core(
            r.net_file,
            output_dir=r.output_dir / "connected_core",
            prefix=r.prefix,
            timeout_seconds=r.timeout_seconds,
        )
        r.core_file_value = r.connected_core_report.get("connected_core_file", "") if r.connected_core_report else ""
        if r.connected_core_report.get("status") == "pass" and r.core_file_value:
            r.candidate_core_file = Path(str(r.core_file_value))
            r.connected_core_connectivity_report = summarize_passenger_connectivity(r.candidate_core_file)
            r.connected_core_quality = _connectivity_quality(r.connected_core_connectivity_report)
            if r.connected_core_quality["strict_connectivity_status"] == "pass":
                r.net_file = r.candidate_core_file
                r.connectivity_report = r.connected_core_connectivity_report
                r.connectivity_quality = dict(r.connected_core_quality)
                r.connectivity_quality["network_quality"] = "connected-core"


def _cars_alone(r: _Run) -> bool:
    """Whether the network of the run is the vehicle layer, cut from a master, and nobody asked for another layer."""
    layers = (r.network_layers_section or {}).get("network_layers") or {}
    return (r.build_kwargs["netconvert_profile"] == "multimodal" and set(layers) == {"vehicle"}
            and layers["vehicle"]["gate"] != "blocked")


def _clean_car_network(r: _Run) -> None:
    """One edge for a road and one junction for a place, when the request asks for vehicles only.

    The layer is cut from a master in which every foot crossing, cycle lane and track divides the road it meets. Without them
    the road is still in pieces of a few metres, and junctions are in parts (car_network).
    """
    r.car_network_report = None
    if not _cars_alone(r):
        return
    output = r.output_dir / "car_network" / f"{r.prefix}_car_network.net.xml"
    output.parent.mkdir(parents=True, exist_ok=True)
    r.net_before_cars = r.net_file  # its edges carry the ids of the map's ways
    r.car_network_report = one_road_for_cars(r.net_file, output, osm_file=r.osm_file, timeout_seconds=r.timeout_seconds)
    if r.car_network_report["file"]:
        r.net_file = Path(r.car_network_report["file"])


def _plan_signals_for_cars(r: _Run) -> None:
    """Plan the lights again for the vehicle layer when the request asks for vehicles only.

    The layer is cut from a master with foot and cycle paths and keeps the programs of the whole junction, so that all
    layers share one signal timeline. Nobody uses that timeline when no other layer was asked for: the stages that serve
    only what the layer does not have then hold the cars for nothing. For the same reason the lights of its crossings go
    into the light of their junction (``junction_lights``): nobody is there to cross.
    """
    r.car_signals_report = None
    if not _cars_alone(r):
        return
    output = r.output_dir / "car_signals" / f"{r.prefix}_car_signals.net.xml"
    output.parent.mkdir(parents=True, exist_ok=True)
    r.car_signals_report = replanned_network(r.net_file, output, timeout_seconds=r.timeout_seconds)
    if r.car_signals_report["file"]:
        r.net_file = Path(r.car_signals_report["file"])
    if r.car_signals_report["status"] == "blocked":
        return
    joined = one_light_per_junction(r.net_file, r.osm_file, output.with_name(f"{r.prefix}_one_light_per_junction.net.xml"))
    r.car_signals_report["one_light_per_junction"] = joined
    if joined["file"]:
        r.net_file = Path(joined["file"])


def _keep_planned_cycles(r: _Run) -> None:
    """When asked to, let the lights with one car stage of the passenger network run their planned cycle."""
    r.one_stage_lights_report = None
    if r.one_stage_lights_keep_cycle:
        # Without a usable vehicle layer the passenger network is the master, where people can walk.
        vehicle = ((r.network_layers_section or {}).get("network_layers") or {}).get("vehicle")
        r.one_stage_lights_report = keep_planned_cycles(
            r.net_file, r.output_dir / "one_stage_lights",
            network_for_cars=vehicle is not None and vehicle["gate"] != "blocked")
        r.net_file = Path(r.one_stage_lights_report["net_file"])


def _close_roads_by_time(r: _Run) -> None:
    """Write the roads that OSM closes to cars in the modelled hours into a closing file; the network keeps them."""
    r.time_bans_report = None
    if r.osm_file is not None and r.net_file.is_file():
        cleaned = (r.car_network_report or {}).get("file")
        r.time_bans_report = write_time_bans(r.osm_file, r.net_file, r.output_dir / "time_bans" / f"{r.prefix}_time_bans.add.xml",
                                             r.scenario_window, before=(r.net_before_cars, Path(r.car_network_report["old_edges_file"])) if cleaned else None)


def _time_ban_warnings(report: Mapping[str, Any] | None) -> list[str]:
    """What a user has to do about bans by time: load the closing file, or name the hours."""
    if not report:
        return []
    if report["file"]:
        return [f"OSM closes {report['closed_edge_count']} edges to cars in {report['scenario_window']}: load time_bans.file beside the network."]
    lifted = report["open_although_banned_at_other_hours"]
    if report["scenario_window"] is None and lifted["edge_count"]:
        return [f"{lifted['edge_count']} edges are closed to cars but for some hours and stay open all day, because no scenario_window was "
                "given: " + ", ".join(lifted["edges"])]
    return []


def _audit_network(r: _Run) -> None:
    """Run the topology, routeability, connection-mode, boundary and NEMA audits on the passenger network."""
    r.topology_audit_report = None
    r.topology_audit_report = audit_topology_fragmentation(
        net_file=r.net_file,
        output_dir=r.output_dir / "topology_audit",
        prefix=f"{r.prefix}_topology_audit",
        cluster_radius_m=30.0,
        min_cluster_nodes=3,
        osm_file=r.osm_file,
    )
    r.routeability_audit_report = None
    r.routeability_profile = _routeability_scale_profile(
        r.connectivity_report,
        requested_vehicle_count=None,
        requested_initial_end=None,
        requested_max_end=None,
    )
    r.routeability_audit_report = run_routeability_audit(
        net_file=r.net_file,
        output_dir=r.output_dir / "routeability_audit",
        prefix=f"{r.prefix}_routeability_audit",
        vehicle_count=r.routeability_profile["routeability_audit_vehicle_count"],
        initial_end=r.routeability_profile["routeability_audit_initial_end"],
        max_end=r.routeability_profile["routeability_audit_max_end"],
        timeout_seconds=r.timeout_seconds,
        # The question here is whether the network lets every trip through. A collision inside a junction whose
        # vehicles all finish their routes is a review item (SUMO's handling of large joined junctions, signal
        # programs without clearance), not a broken network. The two driver settings of the TUM Ingolstadt
        # model are not used: with --ignore-junction-blocker 15 this sample had one more junction collision in
        # Ingolstadt (2 against 1) and in central Dresden (1 against 0), and driving on after yellow raised the
        # junction collisions of the 1x Dresden load from 26 to 34; its signal programs have 2-3 s of all-red
        # after the yellow, the programs netconvert makes mostly have none.
        junction_collisions="review_required",
    )
    r.routeability_long_signal_cycles = _routeability_long_signal_cycles(
        r.net_file, r.routeability_audit_report, (r.network_layers_section or {}).get("master_tls_cycles") or {})
    r.connection_mode_audit_report = None
    r.connection_mode_audit_report = build_network_connection_mode_audit(
        r.net_file,
        output_dir=r.output_dir / "connection_mode_audit",
        prefix=f"{r.prefix}_connection_mode",
    )
    r.boundary_completeness_report = None
    # Every entry and exit of the request cut is loaded; the bbox decides which endpoints the cut created.
    r.boundary_completeness_report = run_boundary_completeness_audit(
        net_file=r.net_file,
        output_dir=r.output_dir / "boundary_completeness",
        prefix=f"{r.prefix}_boundary_completeness",
        boundary=r.bbox,
        timeout_seconds=r.timeout_seconds,
    )
    r.standard_nema_scan_report = None
    r.standard_nema_scan_report = build_standard_nema_phase_binding(
        r.net_file,
        output_dir=r.output_dir / "standard_nema_review",
        prefix=f"{r.prefix}_standard_nema",
        junction_id=None,
        run_runtime_checks=False,
        run_routeability=False,
    )


def _decide_gates(r: _Run) -> None:
    """Collect warnings, set every gate and decide the status of the run."""
    # This workflow never opens a window; the review page and the NetEdit review files are its hand-over.
    r.netedit_report = {
        "status": "blocked",
        "claim_status": "diagnostic-demo",
        "netedit_status": "skipped",
        "netedit_network_file": str(r.net_file),
        "warnings": ["netedit launch disabled by caller"],
    }
    r.sumo_gui_report = {
        "status": "blocked",
        "claim_status": "diagnostic-demo",
        "sumo_gui_status": "skipped",
        "sumo_gui_binary": None,
        "sumo_gui_process_id": None,
        "sumo_gui_config_file": "",
        "sumo_gui_network_file": str(r.net_file),
        "warnings": ["sumo-gui launch disabled by caller"],
    }
    r.supplied_review_decisions, r.review_decisions_source_status, r.review_decisions_source_error = (
        _load_review_decisions_file(None)
    )
    r.tls_summary = _tls_review_summary(r.tls_report, review_decisions=r.supplied_review_decisions)
    r.junction_aggregation_summary = _junction_aggregation_summary(r.topology_audit_report)
    r.warnings = []
    for r.child in (
        r.build_report,
        r.service_permission_report,
        r.tls_report,
        r.tls_aggregation_report or {},
        r.network_layers_section or {},
        r.raw_connectivity_report,
        r.connected_core_report or {},
        r.connected_core_connectivity_report or {},
        r.connectivity_report,
        r.topology_audit_report or {},
        r.routeability_audit_report or {},
        r.connection_mode_audit_report or {},
        r.boundary_completeness_report or {},
        r.standard_nema_scan_report or {},
        r.netedit_report,
        r.sumo_gui_report,
    ):
        r.warnings.extend(str(item) for item in r.child.get("warnings", []))
    car_network = r.car_network_report or {}
    if car_network.get("status") == "blocked":
        r.warnings.append("The network for cars could not be cleaned of the pieces that foot crossings and cycle paths left in it; it keeps "
                          "them. Inspect car_network.")
    elif car_network.get("steps_blocked"):
        r.warnings.append(f"The car network was cleaned without these steps, which failed or would have changed a way of the cars: "
                          f"{', '.join(car_network['steps_blocked'])}. Inspect car_network.")
    if left := (car_network.get("drivable") or {}).get("not_offered_count"):
        r.warnings.append(f"{left} ways over several roads can be driven by no car, or not without a lane change that has no room, "
                          "although every turn is there. Inspect car_network.drivable.not_offered.")
    if (r.car_signals_report or {}).get("status") == "blocked":
        r.warnings.append("netconvert could not plan the signals again for the vehicle layer; it keeps the stages that serve only "
                          "foot and cycle paths. Inspect car_signals.")
    if r.routeability_long_signal_cycles.get("vehicles_through_controllers_count"):
        r.warnings.append(
            f"{r.routeability_long_signal_cycles['vehicles_through_controllers_count']} of "
            f"{r.routeability_long_signal_cycles['vehicle_count']} unfinished routeability vehicles pass a signal "
            "program with a long cycle; inspect routeability_long_signal_cycles and master_tls_cycles."
        )
    if r.tls_summary["tls_review_complete"] == "no":
        r.warnings.append("TLS reality review still requires human Google Maps/current-or-user-targeted map inspection")
    if r.tls_aggregation_report is not None and r.tls_aggregation_report.get("tls_aggregation_status") == "variant_created_for_review":
        r.warnings.append(
            "TLS aggregation created a separate review variant; compare physical TLS clusters in Netedit and Google Maps "
            "before adopting it as the clean signal network"
        )
    if r.connectivity_quality["quality_warning"]:
        r.warnings.append(str(r.connectivity_quality["quality_warning"]))
    if r.topology_audit_report is not None and r.topology_audit_report.get("topology_fragmentation_status") == "needs_review":
        r.warnings.append("topology fragmentation audit needs human review before treating the network as clean")
    if r.junction_aggregation_summary["junction_aggregation_candidate_count"]:
        r.warnings.append(
            "junction aggregation audit identified "
            f"{r.junction_aggregation_summary['junction_aggregation_candidate_count']} possible physical-intersection "
            "aggregation candidate(s); inspect the candidate CSV and map-review links before destructive joining"
        )
    r.warnings.extend(_time_ban_warnings(r.time_bans_report))
    r.warnings = list(dict.fromkeys(r.warnings))
    r.gate_status = {
        "area_confirmation": "pass",
        "road_level_scope": "pass",
        "network_build": r.build_gate,
        "tls_reality_audit": _tls_gate_value(r.tls_report, r.tls_summary),
        "connectivity": str(r.connectivity_quality["connectivity_gate"]),
        "netedit": _gate_value(r.netedit_report),
        "sumo_gui": _gate_value(r.sumo_gui_report),
    }
    if r.tls_aggregation_report is not None:
        r.gate_status["tls_aggregation"] = "blocked" if r.tls_aggregation_report.get("status") == "pass" else _gate_value(r.tls_aggregation_report)
    if r.topology_audit_report is not None:
        r.gate_status["topology_audit"] = _gate_value(r.topology_audit_report)
    if r.routeability_audit_report is not None:
        r.gate_status["routeability_audit"] = (
            "review_required"
            if r.routeability_audit_report.get("status") == "review_required"
            else _gate_value(r.routeability_audit_report)
        )
    r.gate_status["connection_mode_audit"] = _connection_mode_gate_value(
        r.connection_mode_audit_report
    )
    r.gate_status["boundary_completeness"] = _boundary_completeness_gate_value(r.boundary_completeness_report)
    r.gate_status["standard_nema_scan"] = (
        "skipped" if r.standard_nema_scan_report is None else _gate_value(r.standard_nema_scan_report)
    )
    if r.network_layers_section is not None:
        r.gate_status["network_layers"] = r.network_layers_section["gate"]
        r.gate_status["master_tls_cycles"] = str(r.network_layers_section["master_tls_cycles"].get("gate", "blocked"))
    r.gate_status["traffic_side"] = str(r.traffic_side_report.get("gate", "review_required"))
    # A blocked topology audit means suspicious dense junction clusters were found: a review item, not a broken
    # network.
    r.topology_review_when_blocked = ("topology_audit",)
    r.structure_ok = (
        r.gate_status["network_build"] in {"pass", "review_required"}
        and r.gate_status["connectivity"] in {"pass", "partial"}
        and r.gate_status.get("topology_audit", "skipped") in {"pass", "blocked", "skipped"}
        and r.gate_status.get("routeability_audit", "skipped") in {"pass", "blocked", "review_required", "skipped"}
        and r.gate_status.get("connection_mode_audit", "skipped")
        in {"pass", "review_required", "skipped"}
        and r.gate_status.get("boundary_completeness", "skipped") in {"pass", "blocked", "review_required", "skipped"}
        and r.gate_status.get("standard_nema_scan", "skipped") in {"pass", "skipped"}
        and r.gate_status.get("network_layers", "skipped") in {"pass", "review_required", "skipped"}
        and r.gate_status.get("master_tls_cycles", "skipped") in {"pass", "review_required", "skipped"}
        and r.gate_status.get("traffic_side", "skipped") in {"pass", "review_required", "skipped"}
        and r.gate_status["netedit"] in {"pass", "blocked"}
        and r.gate_status["sumo_gui"] in {"pass", "blocked"}
    )
    r.review_required_gates = _cleanup_review_required_gates(
        r.gate_status,
        {
            "network_build": r.build_report,
            "tls_reality_audit": r.tls_summary,
            "topology_audit": r.topology_audit_report,
            "routeability_audit": r.routeability_audit_report,
            "connection_mode_audit": r.connection_mode_audit_report,
            "boundary_completeness": r.boundary_completeness_report,
            "network_layers": r.network_layers_section,
            "master_tls_cycles": (None if r.network_layers_section is None
                                  else r.network_layers_section["master_tls_cycles"]),
            "traffic_side": r.traffic_side_report,
        },
        review_when_blocked=r.topology_review_when_blocked,
    )
    if r.gate_status.get("network_layers") == "blocked":
        # A blocked layer fails the run; the layers under review keep their reasons.
        r.review_required_gates.extend({"gate": "network_layers", "layer": layer, "reason": reason}
                                     for layer, reason in r.network_layers_section["review_layers"].items())
    r.workflow_status, r.workflow_claim = _cleanup_outcome(
        r.structure_ok,
        r.gate_status["tls_reality_audit"],
        [entry["gate"] for entry in r.review_required_gates],
    )


def _assemble_report(r: _Run) -> None:
    """Write the report of the run from the stage results."""
    r.bbox_regional_map_baseline = regional_map_baseline_for_bbox(r.bbox, label="SUMO network area")
    r.tls_regional_map_baseline = dict(r.tls_summary.get("regional_map_baseline") or {})
    r.provider_counts = r.tls_regional_map_baseline.get("regional_map_provider_counts")
    r.has_tls_regional_rows = not isinstance(r.provider_counts, dict) or any(int(count) > 0 for count in r.provider_counts.values())
    r.regional_map_baseline = r.tls_regional_map_baseline if r.tls_regional_map_baseline and r.has_tls_regional_rows else r.bbox_regional_map_baseline
    r.report = {
        "status": r.workflow_status,
        "claim_status": r.workflow_claim,
        "review_required_gates": r.review_required_gates,
        "traffic_side": r.traffic_side_report,
        "area_input": r.area_input,
        "area_resolution_status": r.area_status,
        **_candidate_fields(None),
            "candidate_bbox": r.bbox,
        "user_confirmed_area": "confirmed_by_input",
        "road_level_scope_status": "confirmed",
        "network_plan_status": r.network_plan.get("network_plan_status", "confirmed"),
        "network_profile": r.network_plan.get("network_profile", ""),
        "network_detail_target": r.network_plan.get("network_detail_target", ""),
        "primary_network_layer": r.network_plan.get("primary_network_layer", ""),
        "movement_layers": r.network_plan.get("movement_layers", []),
        "selected_highway_classes": r.network_plan.get("highway_classes", []),
        "vehicle_core_highway_classes": r.network_plan.get("vehicle_core_highway_classes", r.network_plan.get("highway_classes", [])),
        "service_passenger_policy": r.network_plan.get("service_passenger_policy", "sumo_default"),
        "network_plan": r.network_plan,
        **_road_level_scope_fields(),
        "map_baseline_source": r.regional_map_baseline["regional_map_provider"],
        "regional_map_baseline": r.regional_map_baseline,
        "map_temporal_scope": "current",
        **r.tls_summary,
        "tls_physical_cluster_count": r.tls_aggregation_report.get("tls_physical_cluster_count", r.tls_summary["tls_cluster_count"])
        if r.tls_aggregation_report is not None
        else r.tls_summary["tls_cluster_count"],
        "tls_aggregation_status": "skipped"
        if r.tls_aggregation_report is None
        else r.tls_aggregation_report.get("tls_aggregation_status", r.tls_aggregation_report.get("status", "fail")),
        "tls_aggregation_variant_file": ""
        if r.tls_aggregation_report is None
        else str(r.tls_aggregation_report.get("tls_aggregation_variant_file", "")),
        "tls_aggregation_plan_file": ""
        if r.tls_aggregation_report is None
        else str(r.tls_aggregation_report.get("tls_aggregation_plan_file", "")),
        "tls_aggregation_representatives_file": ""
        if r.tls_aggregation_report is None
        else str(r.tls_aggregation_report.get("tls_aggregation_representatives_file", "")),
        "tls_aggregated_traffic_light_junction_count": ""
        if r.tls_aggregation_report is None
        else r.tls_aggregation_report.get("tls_aggregated_traffic_light_junction_count", ""),
        "tls_aggregated_tl_logic_count": ""
        if r.tls_aggregation_report is None
        else r.tls_aggregation_report.get("tls_aggregated_tl_logic_count", ""),
        "tls_aggregated_controlled_connection_count": ""
        if r.tls_aggregation_report is None
        else r.tls_aggregation_report.get("tls_aggregated_controlled_connection_count", ""),
        "tls_aggregated_tl_connection_missing_linkindex_count": ""
        if r.tls_aggregation_report is None
        else r.tls_aggregation_report.get("tls_aggregated_tl_connection_missing_linkindex_count", ""),
        "tls_controlled_connection_preservation_status": "skipped"
        if r.tls_aggregation_report is None
        else str(r.tls_aggregation_report.get("tls_controlled_connection_preservation_status", "pass")),
        "tls_controlled_connection_regression_count": 0
        if r.tls_aggregation_report is None
        else r.tls_aggregation_report.get("tls_controlled_connection_regression_count", 0),
        "connectivity_status": r.connectivity_report.get("connectivity_status", r.connectivity_report.get("status", "fail")),
        "raw_connectivity_status": r.raw_connectivity_report.get("connectivity_status", r.raw_connectivity_report.get("status", "fail")),
        "strict_connectivity_status": r.connectivity_quality["strict_connectivity_status"],
        "connectivity_main_component_ratio": r.connectivity_quality["connectivity_main_component_ratio"],
        "network_quality": r.connectivity_quality["network_quality"],
        "passenger_edge_count": r.connectivity_report.get("passenger_edge_count", 0),
        "passenger_component_count": r.connectivity_report.get("passenger_component_count", 0),
        "largest_component_edge_count": r.connectivity_report.get("largest_component_edge_count", 0),
        "raw_passenger_edge_count": r.raw_connectivity_report.get("passenger_edge_count", 0),
        "raw_passenger_component_count": r.raw_connectivity_report.get("passenger_component_count", 0),
        "raw_largest_component_edge_count": r.raw_connectivity_report.get("largest_component_edge_count", 0),
        "topology_fragmentation_status": "skipped" if r.topology_audit_report is None else r.topology_audit_report.get("topology_fragmentation_status", r.topology_audit_report.get("status", "fail")),
        "suspicious_topology_cluster_count": 0 if r.topology_audit_report is None else r.topology_audit_report.get("suspicious_cluster_count", 0),
        "max_topology_cluster_node_count": 0 if r.topology_audit_report is None else r.topology_audit_report.get("max_cluster_node_count", 0),
        "topology_audit_clusters_file": "" if r.topology_audit_report is None else str(r.topology_audit_report.get("clusters_file", "")),
        **r.junction_aggregation_summary,
        **r.routeability_profile,
        "routeability_audit_status": "skipped" if r.routeability_audit_report is None else r.routeability_audit_report.get("routeability_status", r.routeability_audit_report.get("status", "fail")),
        "routeability_audit_report_file": "" if r.routeability_audit_report is None else str(r.routeability_audit_report.get("report_file", "")),
        "connection_mode_audit_status": "skipped"
        if r.connection_mode_audit_report is None
        else str(r.connection_mode_audit_report.get("status", "fail")),
        "connection_mode_audit_pass_count": 0
        if r.connection_mode_audit_report is None
        else int(r.connection_mode_audit_report.get("pass_count", 0)),
        "connection_mode_audit_review_required_count": 0
        if r.connection_mode_audit_report is None
        else int(r.connection_mode_audit_report.get("review_required_count", 0)),
        "connection_mode_audit_report_file": ""
        if r.connection_mode_audit_report is None
        else str(r.connection_mode_audit_report.get("report_file", "")),
        "connection_mode_review_overlay_file": ""
        if r.connection_mode_audit_report is None
        else str(r.connection_mode_audit_report.get("review_overlay_file", "")),
        "connection_mode_manifest_file": ""
        if r.connection_mode_audit_report is None
        else str(r.connection_mode_audit_report.get("manifest_file", "")),
        "boundary_completeness_status": r.gate_status["boundary_completeness"],
        "boundary_completeness_reasons": []
        if r.boundary_completeness_report is None
        else list(r.boundary_completeness_report.get("reasons", [])),
        "boundary_completeness_finding_count": 0
        if r.boundary_completeness_report is None
        else int(r.boundary_completeness_report.get("finding_count", 0)),
        "boundary_completeness_vehicle_count": 0
        if r.boundary_completeness_report is None
        else int((r.boundary_completeness_report.get("load") or {}).get("vehicle_count", 0)),
        "boundary_completeness_arrived_count": 0
        if r.boundary_completeness_report is None
        else int((r.boundary_completeness_report.get("load") or {}).get("arrived_count", 0)),
        "boundary_completeness_report_file": ""
        if r.boundary_completeness_report is None
        else str(r.boundary_completeness_report.get("report_file", "")),
        "boundary_completeness_endpoints_file": ""
        if r.boundary_completeness_report is None
        else str(r.boundary_completeness_report.get("endpoints_file", "")),
        "boundary_completeness_review_overlay_file": ""
        if r.boundary_completeness_report is None
        else str(r.boundary_completeness_report.get("review_overlay_file", "")),
        "standard_nema_scan_status": "skipped"
        if r.standard_nema_scan_report is None
        else str(r.standard_nema_scan_report.get("nema_binding_status", r.standard_nema_scan_report.get("status", "fail"))),
        "standard_nema_eligible_count": 0
        if r.standard_nema_scan_report is None
        else int((r.standard_nema_scan_report.get("scan_counts") or {}).get("eligible_count", 0)),
        "standard_nema_review_required_count": 0
        if r.standard_nema_scan_report is None
        else int((r.standard_nema_scan_report.get("scan_counts") or {}).get("review_required_count", 0)),
        "standard_nema_report_file": ""
        if r.standard_nema_scan_report is None
        else str(r.standard_nema_scan_report.get("report_file", "")),
        "standard_nema_connection_mode_report_file": ""
        if r.standard_nema_scan_report is None
        else str(r.standard_nema_scan_report.get("connection_mode_report_file", "")),
        "standard_nema_review_overlay_file": ""
        if r.standard_nema_scan_report is None
        else str(r.standard_nema_scan_report.get("review_overlay_file", "")),
        "standard_nema_review_html_file": ""
        if r.standard_nema_scan_report is None
        else str(r.standard_nema_scan_report.get("review_html_file", "")),
        "netedit_network_file": r.netedit_report.get("netedit_network_file", str(r.net_file)),
        "sumo_gui_network_file": r.sumo_gui_report.get("sumo_gui_network_file", str(r.net_file)),
        "net_file": str(r.net_file),
        "raw_net_file": str(r.raw_net_file),
        "master_net_file": str(r.master_net_file),
        "network_layers": {} if r.network_layers_section is None else r.network_layers_section["network_layers"],
        "master_tls_cycles": {} if r.network_layers_section is None else r.network_layers_section["master_tls_cycles"],
        # The network the passenger gates started from, before any connected-core pruning.
        "passenger_gate_net_file": (
            "" if r.network_layers_section is None else str(r.network_layers_section["gate_net_file"])
        ),
        "connected_core_file": "" if r.connected_core_report is None else str(r.connected_core_report.get("connected_core_file", "")),
        "connected_core_discarded_components_review_file": ""
        if r.connected_core_report is None
        else str(r.connected_core_report.get("discarded_components_review_file", "")),
        "filtered_osm_file": str(r.filtered_osm_value) if r.filtered_osm_value else "",
        "build": r.build_report,
        "service_passenger_permissions": r.service_permission_report,
        "tls_audit": r.tls_report,
        "tls_aggregation": r.tls_aggregation_report or {},
        "raw_connectivity": r.raw_connectivity_report,
        "connected_core": r.connected_core_report or {},
        "connected_core_connectivity": r.connected_core_connectivity_report or {},
        "connectivity": r.connectivity_report,
        "topology_audit": r.topology_audit_report or {},
        "routeability_audit": r.routeability_audit_report or {},
        "connection_mode_audit": r.connection_mode_audit_report or {},
        "boundary_completeness": r.boundary_completeness_report or {},
        "standard_nema_scan": r.standard_nema_scan_report or {},
        "netedit": r.netedit_report,
        "sumo_gui": r.sumo_gui_report,
        "gate_status": r.gate_status,
        "warnings": r.warnings,
        "osm_preview_url": "",
        "default_routeability_layer": r.network_plan.get("default_routeability_layer", ""),
        "default_netedit_comparison_layer": r.network_plan.get("default_netedit_comparison_layer", ""),
        "comparison_scope_mode": r.network_plan.get("comparison_scope_mode", ""),
        "auxiliary_modal_layers": r.network_plan.get("auxiliary_modal_layers", []),
        "auxiliary_modal_highway_classes": r.network_plan.get("auxiliary_modal_highway_classes", {}),
        "experiment_readiness": "no",
        "small_component_count": r.connectivity_report.get("small_component_count", 0),
        "isolated_passenger_edge_count": r.connectivity_report.get("isolated_passenger_edge_count", 0),
        "raw_isolated_passenger_edge_count": r.raw_connectivity_report.get("isolated_passenger_edge_count", 0),
        "connection_mode_audit_fail_count": 0
        if r.connection_mode_audit_report is None
        else int(r.connection_mode_audit_report.get("fail_count", 0)),
        "netedit_status": r.netedit_report.get("netedit_status", "failed"),
        "sumo_gui_status": r.sumo_gui_report.get("sumo_gui_status", "failed"),
        "routeability_long_signal_cycles": r.routeability_long_signal_cycles,
        **({} if r.car_network_report is None else {"car_network": r.car_network_report}),
        **({} if r.car_signals_report is None else {"car_signals": r.car_signals_report}),
        **({} if r.one_stage_lights_report is None else {"one_stage_lights": r.one_stage_lights_report}),
        **({} if r.time_bans_report is None else {"time_bans": r.time_bans_report}),
    }


def _write_review_and_record(r: _Run) -> None:
    """Write the review page and the one-screen project record."""
    r.report["review_decisions_source_file"] = ""
    r.report["review_decisions_source_status"] = r.review_decisions_source_status
    r.report["review_decisions_source_error"] = r.review_decisions_source_error
    if r.supplied_review_decisions is not None:
        r.report["review_decisions"] = r.supplied_review_decisions
    r.workflow_review_html_report = build_workflow_review_html(
        output_dir=r.output_dir / "review",
        prefix=f"{r.prefix}_workflow_review",
        title="SUMO Network Review",
        claim_status=str(r.report["claim_status"]),
        summary=r.report,
        net_file=r.report.get("net_file"),
        raw_net_file=r.report.get("raw_net_file"),
        connected_core_file=r.report.get("connected_core_file"),
        tls_review_file=r.report.get("tls_review_file"),
        topology_audit_report=r.topology_audit_report,
        topology_audit_report_file=r.report.get("topology_audit_clusters_file"),
        routeability_audit_report=r.routeability_audit_report,
        routeability_audit_report_file=r.report.get("routeability_audit_report_file"),
        gate_status=r.gate_status,
        warnings=r.warnings,
    )
    r.netedit_review_sumocfg = r.workflow_review_html_report.get("netedit_review_sumocfg_file", "")
    r.netedit_review_selection_files = list(r.workflow_review_html_report.get("netedit_review_selection_files", []) or [])
    r.netedit_review_viewsettings_files = list(r.workflow_review_html_report.get("netedit_review_viewsettings_files", []) or [])
    r.netedit_review_launch_report = {
        "status": "blocked",
        "claim_status": "diagnostic-demo",
        "netedit_status": "skipped",
        "netedit_input_file": str(r.netedit_review_sumocfg),
        "netedit_open_mode": "sumocfg",
        "warnings": ["netedit review launch disabled by caller" if r.netedit_review_sumocfg
                     else "netedit review config was not generated"],
    }
    r.report.update(
        {
            "workflow_review_html_status": r.workflow_review_html_report.get("workflow_review_html_status", "fail"),
            "workflow_review_html_file": r.workflow_review_html_report.get("workflow_review_html_file", ""),
            "workflow_review_net_file": r.workflow_review_html_report.get("workflow_review_net_file", ""),
            "workflow_report_file": r.workflow_review_html_report.get("workflow_report_file", ""),
            "review_manifest_file": r.workflow_review_html_report.get("review_manifest_file", ""),
            "artifact_hash_gate": r.workflow_review_html_report.get("artifact_hash_gate", {}),
            "artifact_hash_gate_status": r.workflow_review_html_report.get("artifact_hash_gate_status", "fail"),
            "artifact_hashes": r.workflow_review_html_report.get("artifact_hashes", {}),
            "network_overview_png": r.workflow_review_html_report.get("network_overview_png", ""),
            "problem_overlay_png": r.workflow_review_html_report.get("problem_overlay_png", ""),
            "reference_comparison_png": r.workflow_review_html_report.get("reference_comparison_png", ""),
            "cluster_zoom_pngs": r.workflow_review_html_report.get("cluster_zoom_pngs", []),
            "netedit_review_additional_file": r.workflow_review_html_report.get("netedit_review_additional_file", ""),
            "netedit_review_sumocfg_file": r.workflow_review_html_report.get("netedit_review_sumocfg_file", ""),
            "netedit_review_command": r.workflow_review_html_report.get("netedit_review_command", ""),
            "netedit_review_selection_files": r.netedit_review_selection_files,
            "netedit_review_viewsettings_files": r.netedit_review_viewsettings_files,
            "claim_tiers": r.workflow_review_html_report.get("claim_tiers", {}),
            "review_decisions_file": r.workflow_review_html_report.get("review_decisions_file", ""),
            "review_decisions_status": r.workflow_review_html_report.get("review_decisions_status", "pending"),
            "review_overlay_location_count": r.workflow_review_html_report.get("review_overlay_location_count", 0),
            "review_overlay_category_counts": r.workflow_review_html_report.get(
                "review_overlay_category_counts", {}
            ),
            "netedit_review_launch_status": r.netedit_review_launch_report.get("netedit_status", "not_started"),
            "netedit_review_launch_process_id": r.netedit_review_launch_report.get("netedit_process_id"),
            "netedit_review_launch_file": r.netedit_review_launch_report.get("netedit_input_file", ""),
            "netedit_review_launch": r.netedit_review_launch_report,
            "human_review_required_count": r.workflow_review_html_report.get("human_review_required_count", 0),
            "workflow_review_html": r.workflow_review_html_report,
        }
    )
    # The one-screen project record: stage rows, first incomplete stage, next action and the network handoff.
    r.report.update(write_osm_workflow_record(r.report, output_dir=r.output_dir))
    r.result = r.report
    return


# The stages of the workflow in order. A stage that sets ``r.result`` ends the run.
_STAGES = (
    _plan,
    _build_master,
    _audit_and_join_signals,
    _cut_layers,
    _check_connectivity,
    _clean_car_network,
    _plan_signals_for_cars,
    _keep_planned_cycles,
    _close_roads_by_time,
    _audit_network,
    _decide_gates,
    _assemble_report,
    _write_review_and_record,
)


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
    one_stage_lights_keep_cycle: bool = False,
    scenario_window: str | None = None,
    lane_evidence_file: Path | None = None,
) -> dict[str, Any]:
    r = _Run(output_dir=output_dir, bbox=bbox, profile=profile, source_osm_path=source_osm_path,
             traffic_layers=traffic_layers, network_layers=network_layers, timeout_seconds=timeout_seconds,
             traffic_side=traffic_side, one_stage_lights_keep_cycle=one_stage_lights_keep_cycle,
             scenario_window=scenario_window, lane_evidence_file=lane_evidence_file)
    for stage in _STAGES:
        stage(r)
        if r.result is not None:
            break
    return r.result
