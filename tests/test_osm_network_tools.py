import csv
import gzip
import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core import osm_workflow
from astra_sumo.core.osm_workflow import (
    cleanup,
    network_layers_section,
    reference_sections,
    teacher_guided_section,
    teacher_replay,
    tls_section,
)
import astra_sumo.core.osm_network as osm_network_module
from astra_sumo.core.connectivity import (
    extract_largest_passenger_component_core,
    summarize_passenger_connectivity,
)
from astra_sumo.core.command_runner import CommandResult
from astra_sumo.core.osm_network import (
    build_osm_network,
    build_overpass_query,
    build_routeability_probe,
    build_tls_multisource_review,
    cluster_tls_candidates,
    filter_osm_by_highways,
    google_maps_baseline_fields,
    merge_osm_xml_payloads,
    parse_bbox,
    regional_map_fields,
    robust_download_osm,
    split_bbox,
)
from astra_sumo.core.osm_area import osm_map_url_bbox, resolve_osm_place
from astra_sumo.core.osm_workflow import run_osm_cleanup_workflow
from astra_sumo.core.osm_workflow import _road_connectivity_best_variant_file
from astra_sumo.core.osm_workflow import _road_connectivity_owner_ids
from astra_sumo.core.osm_workflow import _road_connectivity_replay_batch_report
from astra_sumo.core.osm_workflow import _road_connectivity_seed_probe_improved
from astra_sumo.core.osm_workflow import _run_road_connectivity_split_root_alias_repair
from astra_sumo.core.osm_workflow import _sumo_load_net
from astra_sumo.core.topology_audit import audit_topology_fragmentation
from astra_sumo.tools.osm_tools import resolve_highway_classes, sumo_osm_build_network

# A stage looks its dependencies up in its own module, so a test replaces a dependency in every stage that uses it.
_OSM_WORKFLOW_STAGES = (cleanup, network_layers_section, reference_sections, teacher_guided_section, teacher_replay, tls_section)


def _patch_cleanup_stages(monkeypatch, work_dir: Path, connectivity_report: dict[str, object]) -> dict[str, Mock]:
    net_file = work_dir / "network.net.xml"
    osm_file = work_dir / "source.osm.xml"
    scoped_reference_file = work_dir / "reference_scoped.net.xml"
    vehicle_layer_file = work_dir / "vehicle_layer.net.xml"
    net_file.parent.mkdir(parents=True, exist_ok=True)
    net_file.write_text("<net/>", encoding="utf-8")
    osm_file.write_text("<osm/>", encoding="utf-8")
    scoped_reference_file.write_text("<net/>", encoding="utf-8")
    vehicle_layer_file.write_text("<net/>", encoding="utf-8")

    def fake_build(**kwargs):
        return {
            "status": "pass",
            "claim_status": "diagnostic-demo",
            "bbox": kwargs["bbox"],
            "net_file": str(net_file),
            "filtered_osm_file": str(osm_file),
            "source_osm_file": str(osm_file),
            "road_classes": sorted(kwargs["allowed_highways"]),
            "warnings": [],
        }

    mocks = {
        "build_osm_network": Mock(side_effect=fake_build),
        "audit_tls": Mock(
            return_value={
                "status": "pass",
                "claim_status": "diagnostic-demo",
                "tls_candidate_count": 1,
                "tls_cluster_count": 1,
                "clusters_file": str(work_dir / "tls.csv"),
                "warnings": [],
            }
        ),
        "summarize_passenger_connectivity": Mock(return_value=connectivity_report),
        "extract_largest_passenger_component_core": Mock(
            return_value={"status": "blocked", "claim_status": "construction-invalid", "warnings": []}
        ),
        "audit_topology_fragmentation": Mock(
            return_value={
                "status": "pass",
                "claim_status": "diagnostic-demo",
                "topology_fragmentation_status": "pass",
                "suspicious_cluster_count": 0,
                "warnings": [],
            }
        ),
        "run_routeability_audit": Mock(
            return_value={
                "status": "pass",
                "claim_status": "diagnostic-demo",
                "routeability_status": "pass",
                "warnings": [],
            }
        ),
        "build_network_connection_mode_audit": Mock(
            return_value={
                "status": "pass",
                "claim_status": "diagnostic-demo",
                "connection_mode_audit_status": "pass",
                "warnings": [],
            }
        ),
        "run_boundary_completeness_audit": Mock(
            return_value={"status": "pass", "reasons": [], "finding_count": 0, "findings": [], "warnings": []}
        ),
        "build_standard_nema_phase_binding": Mock(
            return_value={
                "status": "pass",
                "claim_status": "diagnostic-demo",
                "nema_binding_status": "scan_complete",
                "scan_counts": {},
                "warnings": [],
            }
        ),
        "build_tls_aggregation_variant": Mock(
            return_value={
                "status": "blocked",
                "claim_status": "diagnostic-demo",
                "tls_aggregation_status": "skipped",
                "warnings": [],
            }
        ),
        "audit_reference_join_patterns": Mock(
            return_value={
                "status": "pass",
                "claim_status": "reference-audit",
                "reference_join_status": "pass",
                "warnings": [],
            }
        ),
        "audit_reference_hierarchy": Mock(
            return_value={
                "status": "pass",
                "claim_status": "reference-audit",
                "reference_hierarchy_status": "pass",
                "high_hierarchy_issue_count": 0,
                "warnings": [],
            }
        ),
        "audit_reference_scope": Mock(
            return_value={
                "status": "pass",
                "claim_status": "reference-audit",
                "reference_scope_status": "pass",
                "warnings": [],
            }
        ),
        "audit_road_connectivity_parity": Mock(
            return_value={
                "status": "pass",
                "claim_status": "reference-audit",
                "road_connectivity_parity_status": "pass",
                "edge_delta_count": 0,
                "connection_delta_count": 0,
                "warnings": [],
            }
        ),
        "build_reference_bbox_variant": Mock(
            return_value={
                "status": "pass",
                "claim_status": "diagnostic-demo",
                "reference_bbox_scope_status": "variant_created",
                "variant_file": str(scoped_reference_file),
                "warnings": [],
            }
        ),
        "apply_service_passenger_permissions": Mock(
            return_value={"status": "pass", "changed_lane_count": 0, "warnings": []}
        ),
        "build_workflow_review_html": Mock(
            return_value={"status": "pass", "workflow_review_html_status": "pass", "warnings": []}
        ),
        "derive_network_layer": Mock(
            return_value={
                "status": "measured", "layer": "vehicle", "net_file": str(vehicle_layer_file), "sha256": "layer",
                "derived_from_sha256": "master", "edge_count": 2, "removed_edge_count": 1,
                "identity": {"status": "measured", "checks": {"lane_ids_equal": True}},
                "manifest_file": str(work_dir / "layer-manifest.json"),
            }
        ),
        "measure_mode_components": Mock(
            return_value={
                "status": "measured", "threshold": 0.98, "gate": "pass",
                "modes": {"pedestrian": {"edge_count": 3, "largest_component_share": 1.0, "gate": "pass"}},
            }
        ),
        # The country lookup would ask Overpass; the stages under test see right-hand traffic found for the area.
        "resolve_traffic_side": Mock(return_value={
            "requested": "auto", "traffic_side": "right", "country": "DE", "source": "osm_country_boundary",
            "status": "measured", "gate": "pass"}),
    }
    for name, mock in mocks.items():
        users = [module for module in _OSM_WORKFLOW_STAGES if hasattr(module, name)]
        assert users, name
        for module in users:
            monkeypatch.setattr(module, name, mock)
    return mocks


def test_osm_cleanup_standard_profile_runs_fixed_audits_and_sets_amap_baseline(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages(
        monkeypatch,
        tmp_path,
        {
            "status": "pass",
            "claim_status": "diagnostic-demo",
            "connectivity_status": "pass",
            "passenger_edge_count": 3,
            "passenger_component_count": 1,
            "largest_component_edge_count": 3,
            "warnings": [],
        },
    )

    report = run_osm_cleanup_workflow(
        output_dir=tmp_path / "out",
        bbox="116.3018,39.9548,116.3176,39.9608",
        profile="standard",
        traffic_layers="passenger",
    )

    for name in (
        "build_osm_network",
        "audit_tls",
        "build_tls_aggregation_variant",
        "summarize_passenger_connectivity",
        "audit_topology_fragmentation",
        "run_routeability_audit",
        "build_network_connection_mode_audit",
        "run_boundary_completeness_audit",
        "build_standard_nema_phase_binding",
    ):
        assert mocks[name].called, name
    assert mocks["run_boundary_completeness_audit"].call_args.kwargs["boundary"] == "116.3018,39.9548,116.3176,39.9608"
    assert report["gate_status"]["boundary_completeness"] == "pass"
    assert not mocks["audit_reference_join_patterns"].called
    assert report["network_profile"] == "standard"
    assert report["map_baseline_source"] == "Amap/Gaode"
    assert "uri.amap.com/marker" in report["regional_map_baseline"]["regional_map_url"]


def test_osm_cleanup_reference_profile_runs_read_only_reference_audits(tmp_path: Path, monkeypatch) -> None:
    reference_net_file = tmp_path / "reference.net.xml"
    reference_net_file.write_text(
        '<net><edge id="road" type="highway.primary"><lane id="road_0" allow="passenger"/></edge></net>',
        encoding="utf-8",
    )
    mocks = _patch_cleanup_stages(
        monkeypatch,
        tmp_path,
        {
            "status": "pass",
            "claim_status": "diagnostic-demo",
            "connectivity_status": "pass",
            "passenger_edge_count": 1,
            "passenger_component_count": 1,
            "largest_component_edge_count": 1,
            "warnings": [],
        },
    )

    report = run_osm_cleanup_workflow(
        output_dir=tmp_path / "out",
        bbox="11.413800,48.755391,11.433800,48.775391",
        profile="reference_matched",
        reference_net_file=reference_net_file,
    )

    assert not mocks["build_tls_aggregation_variant"].called
    assert mocks["build_reference_bbox_variant"].called
    for name in (
        "audit_reference_join_patterns",
        "audit_reference_hierarchy",
        "audit_reference_scope",
        "audit_road_connectivity_parity",
    ):
        assert mocks[name].called, name
    assert mocks["audit_reference_join_patterns"].call_args.kwargs["structural_only"] is False
    assert report["network_profile"] == "reference_matched"


def test_cleanup_uses_permission_candidate_and_keeps_raw_build_identity(tmp_path, monkeypatch):
    mocks = _patch_cleanup_stages(monkeypatch, tmp_path, {
        "status": "pass", "connectivity_status": "pass", "passenger_edge_count": 1,
        "passenger_component_count": 1, "largest_component_edge_count": 1, "warnings": []})
    candidate = tmp_path / "permissions.net.xml"
    candidate.write_text("<net/>", encoding="utf-8")
    mocks["apply_service_passenger_permissions"].return_value = {
        "status": "pass", "changed_lane_count": 1, "net_file": str(candidate), "warnings": []}
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger")
    assert mocks["audit_tls"].call_args_list[0].kwargs["net_file"] == candidate
    assert mocks["build_tls_aggregation_variant"].call_args_list[0].kwargs["net_file"] == candidate
    assert report["raw_net_file"] == str(tmp_path / "network.net.xml")
    assert report["build"]["net_file"] == str(tmp_path / "network.net.xml")


@pytest.mark.parametrize(("traffic_layers", "profile", "modes"), [
    ("passenger", "vehicle_core", None),
    ("passenger,bicycle,pedestrian", "multimodal", ["bicycle", "pedestrian"]),
])
def test_cleanup_builds_with_the_planned_netconvert_profile(tmp_path, monkeypatch, traffic_layers, profile, modes):
    mocks = _patch_cleanup_stages(monkeypatch, tmp_path, _CONNECTED_PASSENGER_NETWORK)
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers=traffic_layers)
    build_kwargs = mocks["build_osm_network"].call_args.kwargs
    assert build_kwargs["netconvert_profile"] == report["network_plan"]["netconvert_profile"] == profile
    assert build_kwargs.get("multimodal_modes") == modes
    assert report["primary_network_layer"] == "vehicle"


def test_osm_cleanup_preserves_partial_and_severe_connectivity_classes(tmp_path: Path, monkeypatch) -> None:
    # Only the traffic-light map review is open in these fixtures, so a partial main component needs review
    # while a severely fragmented network still fails.
    cases = (
        (992, 4, "partial-main-component", "partial", "review_required", "diagnostic-demo"),
        (700, 20, "construction-invalid", "fail", "fail", "construction-invalid"),
    )
    for largest_count, component_count, expected_quality, expected_gate, expected_status, expected_claim in cases:
        work_dir = tmp_path / expected_gate
        _patch_cleanup_stages(
            monkeypatch,
            work_dir,
            {
                "status": "fail",
                "claim_status": "construction-invalid",
                "connectivity_status": "fail",
                "passenger_edge_count": 1000,
                "passenger_component_count": component_count,
                "largest_component_edge_count": largest_count,
                "small_component_count": component_count - 1,
                "isolated_passenger_edge_count": component_count - 1,
                "warnings": [f"passenger network has {component_count} disconnected components"],
            },
        )

        report = run_osm_cleanup_workflow(
            output_dir=work_dir / "out",
            bbox="13.6,50.9,13.9,51.1",
            profile="standard",
            traffic_layers="passenger",
        )

        assert report["network_quality"] == expected_quality
        assert report["gate_status"]["connectivity"] == expected_gate
        assert report["gate_status"]["tls_reality_audit"] == "review_required"
        assert (report["status"], report["claim_status"]) == (expected_status, expected_claim)


_CONNECTED_PASSENGER_NETWORK = {
    "status": "pass", "claim_status": "diagnostic-demo", "connectivity_status": "pass", "passenger_edge_count": 1,
    "passenger_component_count": 1, "largest_component_edge_count": 1, "warnings": []}
_DOWNSTREAM_GATE_STAGES = (
    "apply_service_passenger_permissions",
    "audit_tls",
    "summarize_passenger_connectivity",
    "audit_topology_fragmentation",
    "run_routeability_audit",
    "build_network_connection_mode_audit",
    "run_boundary_completeness_audit",
    "build_standard_nema_phase_binding",
)


def _patch_cleanup_stages_without_tls(monkeypatch, work_dir: Path) -> dict[str, Mock]:
    # No traffic-light candidates, so the map review is not open and only the gate under test can cap the run.
    mocks = _patch_cleanup_stages(monkeypatch, work_dir, _CONNECTED_PASSENGER_NETWORK)
    mocks["audit_tls"].return_value = {
        "status": "pass", "claim_status": "diagnostic-demo", "tls_candidate_count": 0, "tls_cluster_count": 0,
        "clusters_file": str(work_dir / "missing.csv"), "warnings": []}
    return mocks


def test_cleanup_continues_after_access_connectivity_review_and_caps_status(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    passing = run_osm_cleanup_workflow(output_dir=tmp_path / "pass", bbox="13.6,50.9,13.9,51.1",
                                       profile="standard", traffic_layers="passenger")
    assert (passing["status"], passing["review_required_gates"]) == ("pass", [])

    original_build = mocks["build_osm_network"].side_effect
    warning = "Newly allowed vehicle classes require a separate connectivity review."

    def review_build(**kwargs):
        return {
            **original_build(**kwargs),
            "status": "review_required",
            "osm_access_correction": {
                "status": "review_required",
                "connectivity_review_required": True,
                "review": [{"lane_id": "a_0", "added_vehicle_classes": ["bicycle"],
                            "reason": "newly_allowed_modes_require_connectivity_review"}],
            },
            "warnings": [warning],
        }

    mocks["build_osm_network"].side_effect = review_build
    for name in _DOWNSTREAM_GATE_STAGES:
        mocks[name].reset_mock()
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger")

    for name in _DOWNSTREAM_GATE_STAGES:
        assert mocks[name].called, name
    assert report["gate_status"]["network_build"] == "review_required"
    assert report["gate_status"]["tls_reality_audit"] == "pass"
    assert (report["status"], report["claim_status"]) == ("review_required", "diagnostic-demo")
    assert report["review_required_gates"] == [
        {"gate": "network_build", "reason": "newly_allowed_modes_require_connectivity_review"}]
    assert warning in report["warnings"]


@pytest.mark.parametrize(
    ("build_status", "with_net_file"),
    [("fail", True), ("blocked", True), ("review_required", False)],
)
def test_cleanup_still_stops_at_a_build_without_a_usable_network(
    tmp_path: Path, monkeypatch, build_status: str, with_net_file: bool
) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    original_build = mocks["build_osm_network"].side_effect

    def broken_build(**kwargs):
        built = {**original_build(**kwargs), "status": build_status}
        if not with_net_file:
            built.pop("net_file")
        return built

    mocks["build_osm_network"].side_effect = broken_build
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger")

    for name in _DOWNSTREAM_GATE_STAGES:
        assert not mocks[name].called, name
    expected_gate = "blocked" if build_status == "blocked" else "fail"
    assert report["gate_status"]["network_build"] == expected_gate
    assert report["gate_status"]["tls_reality_audit"] == "not_started"
    assert (report["status"], report["claim_status"]) == ("fail", "construction-invalid")


@pytest.mark.parametrize(
    ("stage", "stage_report", "gate", "gate_value", "reason"),
    [
        (
            "audit_topology_fragmentation",
            {"status": "blocked", "claim_status": "blocked", "topology_fragmentation_status": "needs_review",
             "suspicious_cluster_count": 2, "warnings": []},
            "topology_audit", "blocked", "suspicious_dense_junction_clusters_found",
        ),
        (
            "run_routeability_audit",
            {"status": "review_required", "claim_status": "review_required",
             "routeability_status": "unverified_endpoints", "reason": "unresolved_endpoint_mapping", "warnings": []},
            "routeability_audit", "review_required", "unresolved_endpoint_mapping",
        ),
        (
            "build_network_connection_mode_audit",
            {"status": "review_required", "claim_status": "diagnostic-demo",
             "connection_mode_audit_status": "review_required", "warnings": []},
            "connection_mode_audit", "review_required", "connection_mode_findings_need_review",
        ),
        (
            "run_boundary_completeness_audit",
            {"status": "review_required", "reasons": ["dead_end_without_turnaround"], "finding_count": 1,
             "findings": [], "warnings": []},
            "boundary_completeness", "review_required", "boundary_endpoints_need_review",
        ),
    ],
)
def test_cleanup_review_gates_cap_status_instead_of_failing(
    tmp_path: Path, monkeypatch, stage: str, stage_report: dict[str, object], gate: str, gate_value: str, reason: str
) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    mocks[stage].return_value = stage_report

    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger")

    assert report["gate_status"][gate] == gate_value
    assert report["gate_status"]["network_build"] == "pass"
    assert (report["status"], report["claim_status"]) == ("review_required", "diagnostic-demo")
    assert report["review_required_gates"] == [{"gate": gate, "reason": reason}]


def test_cleanup_fails_when_the_boundary_completeness_audit_cannot_run(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    mocks["run_boundary_completeness_audit"].return_value = {"status": "blocked", "reasons": ["network_unreadable"]}

    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger")

    assert report["gate_status"]["boundary_completeness"] == "fail"
    assert report["boundary_completeness_reasons"] == ["network_unreadable"]
    assert (report["status"], report["claim_status"]) == ("fail", "construction-invalid")


@pytest.mark.parametrize(
    ("reasons", "gate_value", "outcome", "review_gates"),
    [
        (["sumo_binaries_missing"], "blocked", ("pass", "diagnostic-demo"), []),
        (["interior_gap", "sumo_binaries_missing"], "review_required", ("review_required", "diagnostic-demo"),
         [{"gate": "boundary_completeness", "reason": "boundary_endpoints_need_review"}]),
    ],
)
def test_cleanup_without_sumo_binaries_keeps_the_boundary_load_blocked_like_routeability(
    tmp_path: Path, monkeypatch, reasons: list[str], gate_value: str, outcome: tuple[str, str], review_gates: list[dict[str, str]]
) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    mocks["run_routeability_audit"].return_value = {"status": "blocked", "claim_status": "blocked",
                                                    "routeability_status": "blocked", "warnings": []}
    mocks["run_boundary_completeness_audit"].return_value = {"status": "blocked", "reasons": reasons,
                                                             "finding_count": len(reasons) - 1, "findings": [], "warnings": []}

    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger")

    assert (report["gate_status"]["routeability_audit"], report["gate_status"]["boundary_completeness"]) == ("blocked", gate_value)
    assert (report["status"], report["claim_status"]) == outcome
    assert report["review_required_gates"] == review_gates


def test_reference_visual_detail_build_that_needs_review_is_kept(tmp_path: Path) -> None:
    visual_net = tmp_path / "visual.net.xml"
    visual_net.write_text("<net/>", encoding="utf-8")
    primary_build = {"status": "review_required", "net_file": str(tmp_path / "network.net.xml"), "warnings": []}

    def section(visual_status: str, service_status: str = "pass") -> dict[str, object]:
        return osm_workflow._workflow_reference_visual_detail_section(
            area_status="confirmed_by_input", bbox="13.6,50.9,13.9,51.1",
            build_func=lambda **kwargs: {"status": visual_status, "net_file": str(visual_net), "warnings": []},
            build_report=primary_build, cleaned_place_name="", clip_source_ways_to_bbox=False,
            historical_date=None, max_retries=0, max_tile_area_km2=1.0, netconvert_binary="netconvert",
            network_plan={"network_profile": "reference_matched"}, output_dir=tmp_path / "out",
            overpass_url="", place_report=None, prefix="visual", reference_source_way_scope=None,
            reference_visual_detail_highway_classes={"primary", "footway"},
            reference_visual_detail_modal_way_tags={}, retry_pause_seconds=0.0,
            service_permission_func=lambda net_file, **kwargs: {
                "status": service_status, "net_file": str(net_file), "warnings": []},
            service_permission_report={"status": "pass"}, should_build_reference_visual_detail=True,
            source_osm_path=None, timeout_seconds=1.0, vehicle_core_highway_classes={"primary"},
            reference_visual_detail_build_report={}, reference_visual_detail_net_file=None,
            reference_visual_detail_service_permission_report={},
        )

    built = section("review_required")
    assert built["reference_visual_detail_status"] == "built"
    assert osm_workflow._build_gate_value(built["reference_visual_detail_build_report"]) == "review_required"

    failed = section("fail")
    assert failed["status"] == "fail"
    assert failed["gate_status"]["network_build"] == "review_required"
    assert failed["gate_status"]["reference_visual_detail"] == "fail"

    service_failed = section("review_required", service_status="fail")
    assert service_failed["status"] == "fail"
    assert service_failed["gate_status"]["network_build"] == "review_required"


def test_reference_cleanup_caps_status_when_the_visual_detail_build_needs_review(tmp_path: Path, monkeypatch) -> None:
    reference_net_file = tmp_path / "reference.net.xml"
    reference_net_file.write_text(
        '<net><edge id="road" type="highway.primary"><lane id="road_0" allow="passenger"/></edge>'
        '<edge id="walk" type="highway.footway"><lane id="walk_0" allow="pedestrian"/></edge></net>',
        encoding="utf-8",
    )
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    original_build = mocks["build_osm_network"].side_effect

    def build(**kwargs):
        built = original_build(**kwargs)
        if kwargs["prefix"].endswith("_reference_visual_detail"):
            built["status"] = "review_required"
        return built

    mocks["build_osm_network"].side_effect = build
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="11.413800,48.755391,11.433800,48.775391",
                                      profile="reference_matched", reference_net_file=reference_net_file)

    assert mocks["build_osm_network"].call_count == 2
    assert report["reference_visual_detail_status"] == "built"
    assert report["gate_status"]["network_build"] == "pass"
    assert report["gate_status"]["reference_visual_detail"] == "review_required"
    assert (report["status"], report["claim_status"]) == ("review_required", "diagnostic-demo")
    assert report["review_required_gates"] == [{"gate": "reference_visual_detail", "reason": "build_review_required"}]


_VEHICLE_LAYER_GATE_STAGES = (
    "summarize_passenger_connectivity",
    "audit_topology_fragmentation",
    "run_routeability_audit",
    "build_network_connection_mode_audit",
    "run_boundary_completeness_audit",
    "build_standard_nema_phase_binding",
)


def _gate_network(mock: Mock) -> Path:
    call = mock.call_args
    return Path(call.kwargs.get("net_file") or call.args[0])


def test_vehicle_only_cleanup_uses_the_master_as_its_vehicle_layer(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger")

    master = tmp_path / "network.net.xml"
    assert not mocks["derive_network_layer"].called and not mocks["measure_mode_components"].called
    assert report["master_net_file"] == report["net_file"] == str(master)
    assert list(report["network_layers"]) == ["vehicle"]
    vehicle = report["network_layers"]["vehicle"]
    assert (vehicle["status"], vehicle["reason"], vehicle["removed_edge_count"], vehicle["gate"]) == (
        "no_effect", "layer_is_master", 0, "pass")
    assert vehicle["net_file"] == str(master.resolve()) and vehicle["sha256"] == vehicle["derived_from_sha256"]
    assert report["gate_status"]["network_layers"] == "pass"
    assert report["master_tls_cycles"]["status"] == "measured"
    assert (report["status"], report["review_required_gates"]) == ("pass", [])


def test_multimodal_cleanup_runs_tls_on_the_master_and_passenger_gates_on_the_vehicle_layer(
    tmp_path: Path, monkeypatch
) -> None:
    # One traffic-light candidate, so the aggregation runs and the map review stays open.
    mocks = _patch_cleanup_stages(monkeypatch, tmp_path, _CONNECTED_PASSENGER_NETWORK)
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger,pedestrian")

    master, vehicle_file = tmp_path / "network.net.xml", tmp_path / "vehicle_layer.net.xml"
    assert mocks["build_osm_network"].call_args.kwargs["netconvert_profile"] == "multimodal"
    derive = mocks["derive_network_layer"]
    assert derive.call_count == 1
    assert (derive.call_args.args[0], derive.call_args.args[2]) == (master, "vehicle")
    assert derive.call_args.args[1] == tmp_path / "out" / "network_layers" / "vehicle"
    assert mocks["audit_tls"].call_args.kwargs["net_file"] == master
    assert mocks["build_tls_aggregation_variant"].call_args.kwargs["net_file"] == master
    for name in _VEHICLE_LAYER_GATE_STAGES:
        assert _gate_network(mocks[name]) == vehicle_file, name
    assert mocks["measure_mode_components"].call_args.args == (master, ["pedestrian"])
    assert report["master_net_file"] == str(master) and report["net_file"] == str(vehicle_file)
    layers = report["network_layers"]
    assert sorted(layers) == ["multimodal", "vehicle"]
    assert (layers["vehicle"]["net_file"], layers["vehicle"]["derived_from_sha256"], layers["vehicle"]["gate"]) == (
        str(vehicle_file), "master", "pass")
    assert layers["vehicle"]["modes"][:2] == ["passenger", "bus"] and "delivery" not in layers["vehicle"]["modes"]
    assert (layers["multimodal"]["net_file"], layers["multimodal"]["modes"]) == (str(master.resolve()), ["pedestrian"])
    assert layers["multimodal"]["components"]["gate"] == "pass"
    assert report["gate_status"]["network_layers"] == "pass"
    assert [entry["gate"] for entry in report["review_required_gates"]] == ["tls_reality_audit"]


def test_requested_vehicle_layer_alone_skips_the_mode_component_measurement(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1", profile="standard",
                                      traffic_layers="passenger,bicycle", network_layers="vehicle")

    assert mocks["derive_network_layer"].call_count == 1
    assert not mocks["measure_mode_components"].called
    assert list(report["network_layers"]) == ["vehicle"]
    assert report["net_file"] == str(tmp_path / "vehicle_layer.net.xml")


def test_fragmented_mode_network_caps_the_cleanup_at_review(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    mocks["measure_mode_components"].return_value = {
        "status": "measured", "threshold": 0.98, "gate": "review_required", "reason": "mode_network_needs_review",
        "review_modes": ["bicycle"],
        "modes": {"bicycle": {"edge_count": 10, "largest_component_share": 0.9, "gate": "review_required",
                              "reason": "largest_component_share_below_threshold"}}}
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger,bicycle")

    assert report["network_layers"]["multimodal"]["gate"] == "review_required"
    assert report["network_layers"]["vehicle"]["gate"] == "pass"
    assert report["gate_status"]["network_layers"] == "review_required"
    assert (report["status"], report["claim_status"]) == ("review_required", "diagnostic-demo")
    assert report["review_required_gates"] == [{"gate": "network_layers", "reason": "mode_network_needs_review"}]
    assert any("bicycle network of the multimodal layer" in warning for warning in report["warnings"])


def test_blocked_vehicle_layer_fails_the_cleanup_and_keeps_gates_on_the_master(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    mocks["derive_network_layer"].return_value = {
        "status": "blocked", "reason": "layer_identity_check_failed", "net_file": "", "derived_from_sha256": "master",
        "identity": {"status": "blocked", "reason": "layer_identity_check_failed",
                     "failed_checks": ["controlled_link_timelines_equal"]}}
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger,pedestrian")

    master = tmp_path / "network.net.xml"
    for name in _VEHICLE_LAYER_GATE_STAGES:
        assert _gate_network(mocks[name]) == master, name
    vehicle = report["network_layers"]["vehicle"]
    assert (vehicle["gate"], vehicle["gate_reason"]) == ("blocked", "layer_identity_check_failed")
    assert vehicle["identity"]["failed_checks"] == ["controlled_link_timelines_equal"]
    assert report["gate_status"]["network_layers"] == "blocked"
    assert (report["status"], report["claim_status"]) == ("fail", "construction-invalid")
    assert report["passenger_gate_net_file"] == str(master)
    assert any("vehicle network layer was not written" in warning for warning in report["warnings"])


def test_written_but_blocked_vehicle_layer_keeps_the_review_reasons_of_other_layers(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    mocks["derive_network_layer"].return_value.update(
        status="blocked", reason="layer_identity_check_failed",
        identity={"status": "blocked", "reason": "layer_identity_check_failed"})
    mocks["measure_mode_components"].return_value = {
        "status": "measured", "threshold": 0.98, "gate": "review_required", "reason": "mode_network_needs_review",
        "modes": {"bicycle": {"edge_count": 10, "largest_component_share": 0.97, "gate": "review_required",
                              "reason": "largest_component_share_below_threshold"}}}
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger,bicycle")

    assert report["gate_status"]["network_layers"] == "blocked"
    assert report["status"] == "fail"
    assert report["passenger_gate_net_file"] == str(tmp_path / "network.net.xml")
    assert report["review_required_gates"] == [
        {"gate": "network_layers", "layer": "multimodal", "reason": "mode_network_needs_review"}]
    assert any("vehicle network layer was written but is not usable" in warning for warning in report["warnings"])


_LONG_CYCLE_NETWORK = """<net version="1.20">
  <edge id="a" from="1" to="2"><lane id="a_0" index="0" allow="passenger" length="10" shape="0,0 10,0"/></edge>
  <edge id="b" from="2" to="3"><lane id="b_0" index="0" allow="passenger" length="10" shape="10,0 20,0"/></edge>
  <tlLogic id="long" type="static" programID="0" offset="0">
    <phase duration="31" state="G"/><phase duration="581" state="r"/>
  </tlLogic>
  <connection from="a" to="b" fromLane="0" toLane="0" tl="long" linkIndex="0" dir="s" state="O"/>
</net>"""


def test_long_signal_cycles_cap_the_cleanup_at_review(tmp_path: Path, monkeypatch) -> None:
    _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    (tmp_path / "network.net.xml").write_text(_LONG_CYCLE_NETWORK, encoding="utf-8")
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger")

    assert report["master_tls_cycles"]["long_cycle_controllers"][0]["cycle_s"] == 612.0
    assert report["gate_status"]["master_tls_cycles"] == "review_required"
    assert (report["status"], report["claim_status"]) == ("review_required", "diagnostic-demo")
    assert report["review_required_gates"] == [{"gate": "master_tls_cycles", "reason": "long_signal_cycles"}]
    assert report["routeability_long_signal_cycles"] == {}


def test_unfinished_routeability_vehicles_name_the_long_cycles_on_their_routes(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    (tmp_path / "network.net.xml").write_text(_LONG_CYCLE_NETWORK, encoding="utf-8")
    routes = tmp_path / "audit.rou.xml"
    routes.write_text('<routes><vehicle id="0" depart="0"><route edges="a b"/></vehicle>'
                      '<vehicle id="1" depart="0"><route edges="b"/></vehicle></routes>', encoding="utf-8")
    mocks["run_routeability_audit"].return_value = {
        "status": "fail", "claim_status": "construction-invalid", "routeability_status": "incomplete",
        "route_file": str(routes), "warnings": [],
        "final_attempt": {"vehicle_routes": {"missing_vehicle_ids": ["0", "1"], "failures": []}}}
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger")

    context = report["routeability_long_signal_cycles"]
    assert (context["reason"], context["vehicle_count"], context["vehicles_through_controllers_count"]) == (
        "unfinished_routes_cross_long_signal_cycles", 2, 1)
    assert (context["controllers"], context["vehicles"]) == ({"long": 1}, [{"vehicle": "0", "controllers": ["long"]}])
    assert report["gate_status"]["routeability_audit"] == "fail" and report["status"] == "fail"
    assert any("1 of 2 unfinished routeability vehicles" in warning for warning in report["warnings"])


def test_cleanup_asks_the_routeability_sample_to_review_junction_collisions(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    collision = {"junction": "cluster_1_2", "time_s": 64.0, "collider": "25", "victim": "52",
                 "collider_movement": ["a", "b"], "victim_movement": ["c", "d"]}
    mocks["run_routeability_audit"].return_value = {
        "status": "review_required", "claim_status": "review_required", "routeability_status": "junction-collision-review",
        "junction_collisions": [collision], "junction_collision_count": 1, "warnings": []}
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger")

    assert mocks["run_routeability_audit"].call_args.kwargs["junction_collisions"] == "review_required"
    # Every vehicle finished its route, so the collisions are a review item of a sound run, not a broken build.
    assert (report["gate_status"]["routeability_audit"], report["status"]) == ("review_required", "review_required")
    assert {"gate": "routeability_audit", "reason": "routeability_review_required"} in report["review_required_gates"]
    assert report["routeability_audit"]["junction_collisions"] == [collision]


def test_vehicle_layer_with_replanned_crossings_caps_the_cleanup_at_review(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    layer = mocks["derive_network_layer"].return_value
    layer.update(reason="crossing_signal_timelines_replanned",
                 identity={"status": "measured", "review_reason": "crossing_signal_timelines_replanned",
                           "replanned_crossing_controllers": ["joined_1"]})
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger,pedestrian")

    vehicle_file = tmp_path / "vehicle_layer.net.xml"
    for name in _VEHICLE_LAYER_GATE_STAGES:
        assert _gate_network(mocks[name]) == vehicle_file, name
    vehicle = report["network_layers"]["vehicle"]
    assert (vehicle["status"], vehicle["gate"], vehicle["gate_reason"]) == (
        "measured", "review_required", "crossing_signal_timelines_replanned")
    assert report["gate_status"]["network_layers"] == "review_required"
    assert (report["status"], report["claim_status"]) == ("review_required", "diagnostic-demo")
    assert report["review_required_gates"] == [{"gate": "network_layers", "reason": "crossing_signal_timelines_replanned"}]
    assert any("crossing phases of 1 controller" in warning for warning in report["warnings"])


def test_network_layer_gate_names_the_reason_of_every_layer_under_review(tmp_path: Path, monkeypatch) -> None:
    mocks = _patch_cleanup_stages_without_tls(monkeypatch, tmp_path)
    mocks["derive_network_layer"].return_value.update(
        reason="crossing_signal_timelines_replanned",
        identity={"status": "measured", "review_reason": "crossing_signal_timelines_replanned"})
    mocks["measure_mode_components"].return_value = {
        "status": "measured", "threshold": 0.98, "gate": "review_required", "reason": "mode_network_needs_review",
        "modes": {"bicycle": {"edge_count": 10, "largest_component_share": 0.9, "gate": "review_required",
                              "reason": "largest_component_share_below_threshold"}}}
    report = run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="13.6,50.9,13.9,51.1",
                                      profile="standard", traffic_layers="passenger,bicycle")

    assert report["review_required_gates"] == [
        {"gate": "network_layers", "reason": "mode_network_needs_review,crossing_signal_timelines_replanned"}]


def test_build_overpass_query_uses_overpass_coordinate_order_and_date() -> None:
    bbox = parse_bbox("13.6000,50.9800,13.9000,51.1500")

    query = build_overpass_query(
        bbox,
        timeout=180,
        historical_date="2024-09-10T00:00:00Z",
    )

    assert '[out:xml][timeout:180][date:"2024-09-10T00:00:00Z"];' in query
    assert 'way["highway"](50.98,13.6,51.15,13.9);' in query
    assert 'relation["type"="restriction"](50.98,13.6,51.15,13.9);' in query


def test_resolve_highway_classes_supports_osmnet_inspired_presets() -> None:
    assert {"primary", "tertiary", "tertiary_link"} <= resolve_highway_classes("arterial")
    assert {"motorway", "primary", "residential", "living_street"} <= resolve_highway_classes("drive")
    assert "unclassified" in resolve_highway_classes("drive_plus_unclassified")
    assert "service" in resolve_highway_classes("full_vehicle")
    assert resolve_highway_classes("primary,residential") == {"primary", "residential"}


def test_road_connectivity_owner_ids_include_seed_geometry_mismatch_endpoints(tmp_path: Path) -> None:
    teacher_net_file = tmp_path / "teacher.net.xml"
    teacher_net_file.write_text(
        """<net>
  <edge id="road#0" from="junction_a" to="junction_b"><lane id="road#0_0" index="0"/></edge>
  <edge id="road#1" from="junction_b" to="junction_c"><lane id="road#1_0" index="0"/></edge>
</net>""",
        encoding="utf-8",
    )
    queue_report = {
        "repair_candidates": [
            {"reference_id": "queue_owner"},
        ]
    }
    seed_report = {
        "parity": {
            "common_edge_geometry_mismatches": [
                {"edge_id": "road#0"},
            ]
        }
    }

    owner_ids = _road_connectivity_owner_ids(
        queue_report,
        seed_report,
        teacher_net_file=teacher_net_file,
        max_owner_count=3,
    )

    assert owner_ids == ["queue_owner", "junction_a", "junction_b"]


def test_road_connectivity_seed_probe_improved_accepts_lower_delta_without_passing() -> None:
    before = {"status": "fail", "edge_delta_count": 4, "connection_delta_count": 5}
    after = {"status": "fail", "edge_delta_count": 2, "connection_delta_count": 1}

    assert _road_connectivity_seed_probe_improved(before, after) is True
    assert _road_connectivity_seed_probe_improved(after, before) is False
    assert _road_connectivity_seed_probe_improved(after, dict(after)) is False


def test_road_connectivity_batch_report_exposes_seed_improved_variant_without_passing(tmp_path: Path) -> None:
    report = _road_connectivity_replay_batch_report(
        [
            {
                "status": "pass",
                "sumo_load_status": "pass",
                "output_file": str(tmp_path / "improved.net.xml"),
                "road_connectivity_seed_probe_improved": True,
                "owner_road_connectivity_audit": {
                    "status": "fail",
                    "gate": {"lane_delta_count": 1},
                },
            }
        ],
        output_dir=tmp_path,
        prefix="road_connectivity",
    )

    assert report["status"] == "fail"
    assert report["output_file"] == str(tmp_path / "improved.net.xml")
    assert report["owner_road_connectivity_audit"]["status"] == "fail"


def test_road_connectivity_best_variant_uses_batch_selected_owner_output(tmp_path: Path) -> None:
    owner_net = tmp_path / "owner.net.xml"
    owner_net.write_text("<net/>", encoding="utf-8")
    report = {
        "status": "fail",
        "sumo_load_status": "fail",
        "output_file": str(owner_net),
        "owner_reports": [
            {
                "status": "pass",
                "sumo_load_status": "pass",
                "output_file": str(owner_net),
                "owner_road_connectivity_audit": {"status": "pass", "gate": {"lane_delta_count": 0}},
            },
            {
                "status": "pass",
                "sumo_load_status": "fail",
                "output_file": str(tmp_path / "failed_owner.net.xml"),
                "owner_road_connectivity_audit": {"status": "pass", "gate": {"lane_delta_count": 0}},
            },
        ],
    }

    assert _road_connectivity_best_variant_file(report) == owner_net


def test_sumo_load_net_falls_back_to_path_netconvert_for_bare_sumo_binary(
    tmp_path: Path,
    monkeypatch,
) -> None:
    net_file = tmp_path / "candidate.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    calls: list[list[str]] = []

    monkeypatch.setattr(shutil, "which", lambda name: "netconvert" if name == "netconvert" else None)

    def fake_command_runner(command, **kwargs):
        calls.append(list(command))
        if command[0] == "netconvert":
            output = Path(kwargs["cwd"]) / "sumo_load_candidate_normalized.net.xml"
            output.write_text("<net/>", encoding="utf-8")
            return CommandResult(command=command, cwd=str(kwargs["cwd"]), status="pass", returncode=0)
        return CommandResult(
            command=command,
            cwd=str(kwargs["cwd"]),
            status="pass" if "sumo_load_candidate_normalized.net.xml" in command else "fail",
            returncode=0 if "sumo_load_candidate_normalized.net.xml" in command else 3221225477,
        )

    report = _sumo_load_net(
        net_file,
        output_dir=tmp_path / "sumo_load",
        sumo_binary="sumo",
        timeout_seconds=1,
        command_runner=fake_command_runner,
    )

    assert report["status"] == "pass"
    assert report["direct_sumo_load"]["status"] == "fail"
    assert report["normalization_netconvert"]["status"] == "pass"
    assert calls[1][0] == "netconvert"


def test_run_road_connectivity_split_root_alias_repair_promotes_seed_parity(tmp_path: Path) -> None:
    teacher_net = tmp_path / "teacher.net.xml"
    candidate_net = tmp_path / "candidate.net.xml"
    teacher_net.write_text(
        """<net>
  <edge id="in" from="a" to="b"><lane id="in_0" index="0" shape="0,0 1,0"/></edge>
  <edge id="road#1" from="b" to="c"><lane id="road#1_0" index="0" shape="1,0 2,0"/></edge>
  <junction id="a" type="dead_end"/>
  <junction id="b" type="priority" incLanes="in_0" intLanes=""/>
  <junction id="c" type="dead_end" incLanes="road#1_0" intLanes=""/>
  <connection from="in" to="road#1" fromLane="0" toLane="0" dir="s"/>
</net>""",
        encoding="utf-8",
    )
    candidate_net.write_text(
        """<net>
  <edge id="in" from="a" to="b"><lane id="in_0" index="0" shape="0,0 1,0"/></edge>
  <edge id="road" from="b" to="c"><lane id="road_0" index="0" shape="1,0 2,0"/></edge>
  <junction id="a" type="dead_end"/>
  <junction id="b" type="priority" incLanes="in_0" intLanes=""/>
  <junction id="c" type="dead_end" incLanes="road_0" intLanes=""/>
  <connection from="in" to="road" fromLane="0" toLane="0" dir="s"/>
</net>""",
        encoding="utf-8",
    )
    seed_report = {
        "status": "fail",
        "edge_delta_count": 2,
        "connection_delta_count": 0,
        "parity": {
            "edge_ids": {
                "split_root_aliases": [{"root": "road", "teacher_edge_id": "road#1", "candidate_edge_id": "road"}]
            }
        },
    }

    def fake_command_runner(command, **_kwargs):
        output = Path(_kwargs["cwd"]) / "sumo_load_candidate_normalized.net.xml"
        if "--output-file" in command:
            output.write_text(candidate_net.read_text(encoding="utf-8"), encoding="utf-8")
        return CommandResult(
            command=command,
            cwd=str(_kwargs["cwd"]),
            status="pass",
            returncode=0,
            stdout="",
            stderr="",
            error="",
        )

    report = _run_road_connectivity_split_root_alias_repair(
        teacher_net_file=teacher_net,
        candidate_net_file=candidate_net,
        seed_probe_report=seed_report,
        seed_edge_ids=["in"],
        output_dir=tmp_path / "alias_repair",
        prefix="road",
        sumo_binary="sumo",
        timeout_seconds=1,
        command_runner=fake_command_runner,
    )

    assert report["status"] == "pass"
    assert report["seed_probe"]["status"] == "pass"
    assert report["seed_probe"]["edge_delta_count"] == 0
    assert Path(report["output_file"]).exists()


def test_osm_map_url_bbox_extracts_small_area_around_center() -> None:
    bbox = osm_map_url_bbox("https://www.openstreetmap.org/#map=18/48.768610/11.422681")
    parsed = parse_bbox(bbox)

    assert parsed.west < 11.422681 < parsed.east
    assert parsed.south < 48.768610 < parsed.north
    assert parsed.east - parsed.west < 0.01
    assert parsed.north - parsed.south < 0.01


def test_split_bbox_subdivides_large_bbox_without_losing_extent() -> None:
    bbox = parse_bbox("13.0,50.0,14.0,51.0")

    tiles = split_bbox(bbox, max_tile_area_km2=1000.0)

    assert len(tiles) > 1
    assert min(tile.west for tile in tiles) == bbox.west
    assert min(tile.south for tile in tiles) == bbox.south
    assert max(tile.east for tile in tiles) == bbox.east
    assert max(tile.north for tile in tiles) == bbox.north


def test_resolve_osm_place_parses_first_nominatim_candidate() -> None:
    def fake_fetch_json(*, url: str, headers: dict[str, str], timeout_seconds: float):
        assert "nominatim.openstreetmap.org/search" in url
        assert "Altstadt%2C+Dresden" in url
        assert headers["User-Agent"].startswith("ASTRA-SUMO")
        assert timeout_seconds == 30.0
        return [
            {
                "display_name": "Altstadt, Dresden, Sachsen, Deutschland",
                "osm_type": "relation",
                "osm_id": 192900,
                "lat": "51.0523842",
                "lon": "13.7381876",
                "boundingbox": ["51.0280799", "51.0766681", "13.6864402", "13.7872926"],
            }
        ]

    report = resolve_osm_place(
        "Altstadt, Dresden",
        fetch_json=fake_fetch_json,
        timeout_seconds=30.0,
    )

    assert report["status"] == "pass"
    assert report["claim_status"] == "diagnostic-demo"
    assert report["area_resolution_status"] == "candidate_found"
    assert report["candidate_display_name"] == "Altstadt, Dresden, Sachsen, Deutschland"
    assert report["candidate_osm_type"] == "relation"
    assert report["candidate_osm_id"] == "192900"
    assert report["candidate_bbox"] == "13.6864402,51.0280799,13.7872926,51.0766681"
    assert report["candidate_lat"] == "51.0523842"
    assert report["candidate_lon"] == "13.7381876"
    assert "openstreetmap.org/search" in report["osm_preview_url"]
    assert report["candidate_osm_url"] == "https://www.openstreetmap.org/relation/192900"


def test_topology_audit_flags_dense_junction_clusters_within_radius(tmp_path: Path) -> None:
    net_file = tmp_path / "fragmented.net.xml"
    net_file.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<net>
  <junction id="j1" x="0.0" y="0.0" type="traffic_light"/>
  <junction id="j2" x="12.0" y="0.0" type="priority"/>
  <junction id="j3" x="25.0" y="3.0" type="traffic_light"/>
  <junction id="j4" x="120.0" y="120.0" type="priority"/>
  <junction id=":j1_0" x="3.0" y="3.0" type="internal"/>
</net>
""",
        encoding="utf-8",
    )

    report = audit_topology_fragmentation(
        net_file=net_file,
        output_dir=tmp_path / "topology",
        prefix="demo",
        cluster_radius_m=30.0,
        min_cluster_nodes=3,
    )

    assert report["status"] == "blocked"
    assert report["claim_status"] == "blocked"
    assert report["topology_fragmentation_status"] == "needs_review"
    assert report["junction_count"] == 4
    assert report["suspicious_cluster_count"] == 1
    assert report["max_cluster_node_count"] == 3
    cluster = report["suspicious_clusters"][0]
    assert set(cluster["node_ids"]) == {"j1", "j2", "j3"}
    assert cluster["manual_correction_status"] == "needs_map_review"
    assert cluster["map_review_source"] == "Google Maps default map"
    assert cluster["google_maps_url"].startswith("https://www.google.com/maps/@")
    assert "data=!3m1!1e3" not in cluster["google_maps_url"]
    assert "data=!3m1!1e3" in cluster["optional_google_maps_satellite_url"]
    assert cluster["modal_aggregation_decision"] in {"join_core", "review_required"}
    assert cluster["modal_review_action"] in {"safe_vehicle_core_candidate", "review_vehicle_core_boundary"}
    assert "modal_decision_counts" in report
    assert "modal_review_action_counts" in report
    assert "junction_aggregation_blocked_by_modal_count" in report
    assert Path(report["clusters_file"]).is_file()
    csv_header = Path(report["clusters_file"]).read_text(encoding="utf-8").splitlines()[0]
    assert "google_maps_url" in csv_header
    assert "optional_google_maps_satellite_url" in csv_header
    assert "modal_aggregation_decision" in csv_header
    assert "modal_review_action" in csv_header


def test_topology_audit_reports_local_cluster_graph_edges(tmp_path: Path) -> None:
    net_file = tmp_path / "fragmented_with_edges.net.xml"
    net_file.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<net>
  <edge id="internal_a" from="j1" to="j2">
    <lane id="internal_a_0" index="0" speed="13.9" length="8.0" shape="0.0,0.0,0.0 8.0,0.0,0.0"/>
  </edge>
  <edge id="internal_b" from="j2" to="j3">
    <lane id="internal_b_0" index="0" speed="13.9" length="9.0" shape="8.0,0.0 16.0,1.0"/>
  </edge>
  <edge id="internal_overlap" from="j1" to="j2">
    <lane id="internal_overlap_0" index="0" speed="13.9" length="8.2" shape="0.3,0.0 8.3,0.1"/>
  </edge>
  <edge id="west_approach" from="west" to="j1">
    <lane id="west_approach_0" index="0" speed="13.9" length="80.0" shape="-80.0,0.0 0.0,0.0"/>
  </edge>
  <edge id="east_departure" from="j3" to="east">
    <lane id="east_departure_0" index="0" speed="13.9" length="80.0" shape="16.0,1.0 96.0,1.0"/>
  </edge>
  <junction id="west" x="-80.0" y="0.0" type="priority"/>
  <junction id="j1" x="0.0" y="0.0" type="traffic_light"/>
  <junction id="j2" x="8.0" y="0.0" type="traffic_light"/>
  <junction id="j3" x="16.0" y="1.0" type="priority"/>
  <junction id="east" x="96.0" y="1.0" type="priority"/>
</net>
""",
        encoding="utf-8",
    )

    report = audit_topology_fragmentation(
        net_file=net_file,
        output_dir=tmp_path / "topology_graph",
        prefix="graph",
        cluster_radius_m=25.0,
        min_cluster_nodes=3,
    )

    cluster = report["suspicious_clusters"][0]
    assert cluster["internal_edge_ids"] == ["internal_a", "internal_b", "internal_overlap"]
    assert cluster["boundary_edge_ids"] == ["east_departure", "west_approach"]
    assert set(cluster["external_junction_ids"]) == {"east", "west"}
    assert cluster["approach_count"] == 2
    assert cluster["direct_connected_node_pair_count"] == 2
    assert cluster["internal_edge_count"] == 3
    assert cluster["boundary_edge_count"] == 2
    assert cluster["traffic_light_node_count"] == 2
    assert cluster["internal_edge_overlap_pair_count"] == 1
    assert cluster["aggregation_recommendation"] == "map_review_join_candidate"
    assert cluster["aggregation_decision"] == "needs_map_review"
    assert cluster["aggregation_confidence"] == "low"
    assert cluster["reference_free_scorer"] == "topology_heuristic_v1"
    assert cluster["short_internal_edge_score"] > 0.8
    assert cluster["traffic_signal_density"] == 0.667
    assert cluster["service_or_parking_risk"] is False
    assert cluster["bridge_tunnel_layer_risk"] is False
    assert cluster["roundabout_or_slip_lane_risk"] is False
    assert "map review" in cluster["aggregation_reason"]
    assert "few_approaches_for_signalized_cluster" in cluster["risk_flags"]
    csv_header = Path(report["clusters_file"]).read_text(encoding="utf-8").splitlines()[0]
    assert "internal_edge_ids" in csv_header
    assert "aggregation_recommendation" in csv_header
    assert "aggregation_decision" in csv_header
    assert "short_internal_edge_score" in csv_header
    assert "physical_intersection_shape" in csv_header
    assert "approach_axis_angles_deg" in csv_header


def test_topology_audit_scores_small_reference_free_join_candidate(tmp_path: Path) -> None:
    net_file = tmp_path / "small_join_candidate.net.xml"
    net_file.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<net>
  <edge id="internal_a" from="j1" to="j2" name="Main Street">
    <lane id="internal_a_0" index="0" speed="13.9" length="7.0" shape="0.0,0.0 7.0,0.0"/>
  </edge>
  <edge id="internal_b" from="j2" to="j3" name="Main Street">
    <lane id="internal_b_0" index="0" speed="13.9" length="8.0" shape="7.0,0.0 15.0,1.0"/>
  </edge>
  <edge id="west_approach" from="west" to="j1" name="Main Street">
    <lane id="west_approach_0" index="0" speed="13.9" length="70.0" shape="-70.0,0.0 0.0,0.0"/>
  </edge>
  <edge id="east_departure" from="j3" to="east" name="Main Street">
    <lane id="east_departure_0" index="0" speed="13.9" length="70.0" shape="15.0,1.0 85.0,1.0"/>
  </edge>
  <edge id="north_approach" from="north" to="j2" name="North Road">
    <lane id="north_approach_0" index="0" speed="13.9" length="70.0" shape="7.0,70.0 7.0,0.0"/>
  </edge>
  <junction id="west" x="-70.0" y="0.0" type="priority"/>
  <junction id="j1" x="0.0" y="0.0" type="priority"/>
  <junction id="j2" x="7.0" y="0.0" type="priority"/>
  <junction id="j3" x="15.0" y="1.0" type="priority"/>
  <junction id="east" x="85.0" y="1.0" type="priority"/>
  <junction id="north" x="7.0" y="70.0" type="priority"/>
</net>
""",
        encoding="utf-8",
    )

    report = audit_topology_fragmentation(
        net_file=net_file,
        output_dir=tmp_path / "topology_score",
        prefix="score",
        cluster_radius_m=20.0,
        min_cluster_nodes=3,
    )

    cluster = report["suspicious_clusters"][0]
    assert cluster["aggregation_decision"] == "join"
    assert cluster["aggregation_confidence"] == "medium"
    assert cluster["physical_intersection_shape"] == "t_or_y"
    assert cluster["physical_intersection_score"] > 0.6
    assert cluster["approach_axis_count"] >= 2
    assert cluster["angle_continuity_score"] > 0.7
    assert cluster["short_internal_edge_score"] == 1.0
    assert cluster["same_road_name_score"] >= 0.6
    assert cluster["traffic_signal_density"] == 0.0
    assert cluster["service_or_parking_risk"] is False
    assert cluster["bridge_tunnel_layer_risk"] is False
    assert cluster["roundabout_or_slip_lane_risk"] is False
    assert "short internal edges" in cluster["aggregation_reason"]
    assert report["aggregation_decision_counts"] == {"join": 1}


def test_topology_audit_scores_cross_intersection_shape_from_approach_axes(tmp_path: Path) -> None:
    net_file = tmp_path / "cross_shape_candidate.net.xml"
    net_file.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<net>
  <edge id="internal_w" from="jw" to="jc" name="Main Street">
    <lane id="internal_w_0" index="0" speed="13.9" length="6.0" shape="-6.0,0.0 0.0,0.0"/>
  </edge>
  <edge id="internal_e" from="jc" to="je" name="Main Street">
    <lane id="internal_e_0" index="0" speed="13.9" length="6.0" shape="0.0,0.0 6.0,0.0"/>
  </edge>
  <edge id="west_approach" from="west" to="jw" name="Main Street">
    <lane id="west_approach_0" index="0" speed="13.9" length="70.0" shape="-76.0,0.0 -6.0,0.0"/>
  </edge>
  <edge id="east_departure" from="je" to="east" name="Main Street">
    <lane id="east_departure_0" index="0" speed="13.9" length="70.0" shape="6.0,0.0 76.0,0.0"/>
  </edge>
  <edge id="north_approach" from="north" to="jc" name="North Road">
    <lane id="north_approach_0" index="0" speed="13.9" length="70.0" shape="0.0,70.0 0.0,0.0"/>
  </edge>
  <edge id="south_departure" from="jc" to="south" name="North Road">
    <lane id="south_departure_0" index="0" speed="13.9" length="70.0" shape="0.0,0.0 0.0,-70.0"/>
  </edge>
  <junction id="west" x="-76.0" y="0.0" type="priority"/>
  <junction id="jw" x="-6.0" y="0.0" type="priority"/>
  <junction id="jc" x="0.0" y="0.0" type="priority"/>
  <junction id="je" x="6.0" y="0.0" type="priority"/>
  <junction id="east" x="76.0" y="0.0" type="priority"/>
  <junction id="north" x="0.0" y="70.0" type="priority"/>
  <junction id="south" x="0.0" y="-70.0" type="priority"/>
</net>
""",
        encoding="utf-8",
    )

    report = audit_topology_fragmentation(
        net_file=net_file,
        output_dir=tmp_path / "topology_cross_shape",
        prefix="cross_shape",
        cluster_radius_m=15.0,
        min_cluster_nodes=3,
    )

    cluster = report["suspicious_clusters"][0]
    assert cluster["physical_intersection_shape"] == "cross"
    assert cluster["physical_intersection_score"] > 0.8
    assert cluster["approach_axis_count"] == 2
    assert cluster["approach_axis_arm_counts"] == [2, 2]
    assert cluster["dominant_axis_separation_deg"] == 90.0
    assert cluster["angle_continuity_score"] == 1.0
    assert cluster["aggregation_decision"] == "join"
    assert report["physical_intersection_shape_counts"] == {"cross": 1}
    assert report["physical_intersection_candidate_count"] == 1


def test_topology_audit_does_not_auto_join_single_axis_linear_fragment(tmp_path: Path) -> None:
    net_file = tmp_path / "linear_fragment.net.xml"
    net_file.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<net>
  <edge id="internal_a" from="j1" to="j2" name="Main Street">
    <lane id="internal_a_0" index="0" speed="13.9" length="7.0" shape="0.0,0.0 7.0,0.0"/>
  </edge>
  <edge id="internal_b" from="j2" to="j3" name="Main Street">
    <lane id="internal_b_0" index="0" speed="13.9" length="8.0" shape="7.0,0.0 15.0,0.0"/>
  </edge>
  <edge id="west_approach" from="west" to="j1" name="Main Street">
    <lane id="west_approach_0" index="0" speed="13.9" length="70.0" shape="-70.0,0.0 0.0,0.0"/>
  </edge>
  <edge id="east_departure" from="j3" to="east" name="Main Street">
    <lane id="east_departure_0" index="0" speed="13.9" length="70.0" shape="15.0,0.0 85.0,0.0"/>
  </edge>
  <junction id="west" x="-70.0" y="0.0" type="priority"/>
  <junction id="j1" x="0.0" y="0.0" type="priority"/>
  <junction id="j2" x="7.0" y="0.0" type="priority"/>
  <junction id="j3" x="15.0" y="0.0" type="priority"/>
  <junction id="east" x="85.0" y="0.0" type="priority"/>
</net>
""",
        encoding="utf-8",
    )

    report = audit_topology_fragmentation(
        net_file=net_file,
        output_dir=tmp_path / "topology_linear_shape",
        prefix="linear_shape",
        cluster_radius_m=20.0,
        min_cluster_nodes=3,
    )

    cluster = report["suspicious_clusters"][0]
    assert cluster["physical_intersection_shape"] == "none"
    assert cluster["approach_axis_count"] == 1
    assert cluster["angle_continuity_score"] == 0.0
    assert cluster["aggregation_decision"] == "needs_map_review"
    assert "no stable cross/T intersection shape" in cluster["aggregation_reason"]


def test_topology_audit_passes_sparse_junctions(tmp_path: Path) -> None:
    net_file = tmp_path / "sparse.net.xml"
    net_file.write_text(
        """<net>
  <junction id="a" x="0.0" y="0.0" type="priority"/>
  <junction id="b" x="100.0" y="0.0" type="priority"/>
  <junction id="c" x="0.0" y="100.0" type="priority"/>
</net>
""",
        encoding="utf-8",
    )

    report = audit_topology_fragmentation(
        net_file=net_file,
        output_dir=tmp_path / "topology",
        cluster_radius_m=30.0,
        min_cluster_nodes=3,
    )

    assert report["status"] == "pass"
    assert report["claim_status"] == "diagnostic-demo"
    assert report["topology_fragmentation_status"] == "pass"
    assert report["suspicious_cluster_count"] == 0


def test_sumo_osm_resolve_place_tool_returns_candidate(monkeypatch) -> None:
    from astra_sumo.tools import osm_tools

    monkeypatch.setattr(
        osm_tools,
        "resolve_osm_place",
        lambda place_name, **_kwargs: {
            "status": "pass",
            "candidate_bbox": "13.6864402,51.0280799,13.7872926,51.0766681",
            "area_input": place_name,
        },
    )

    report = osm_tools.sumo_osm_resolve_place("Altstadt, Dresden")

    assert report["status"] == "pass"
    assert report["area_input"] == "Altstadt, Dresden"
    assert report["candidate_bbox"] == "13.6864402,51.0280799,13.7872926,51.0766681"


def test_merge_osm_xml_payloads_deduplicates_nodes_ways_and_relations() -> None:
    left = b"""<osm version="0.6">
  <node id="1" lat="51.0" lon="13.7"/>
  <way id="10"><nd ref="1"/><tag k="highway" v="primary"/></way>
</osm>"""
    right = b"""<osm version="0.6">
  <node id="1" lat="51.0" lon="13.7"/>
  <node id="2" lat="51.0" lon="13.8"/>
  <way id="10"><nd ref="1"/><tag k="highway" v="primary"/></way>
  <relation id="20"><member type="way" ref="10" role="from"/><tag k="type" v="restriction"/></relation>
</osm>"""

    merged = merge_osm_xml_payloads([left, right])
    root = ET.fromstring(merged)

    assert [node.attrib["id"] for node in root.findall("node")] == ["1", "2"]
    assert [way.attrib["id"] for way in root.findall("way")] == ["10"]
    assert [relation.attrib["id"] for relation in root.findall("relation")] == ["20"]


def test_robust_download_osm_retries_and_merges_tile_payloads() -> None:
    bbox = parse_bbox("13.0,50.0,14.0,51.0")
    calls = 0

    def flaky_download(query: str, *, url: str, user_agent: str, timeout_seconds: float) -> bytes:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TimeoutError("temporary overpass timeout")
        return f"""<osm version="0.6">
  <node id="{calls}" lat="51.0" lon="13.7"/>
  <way id="{calls + 100}"><nd ref="{calls}"/><tag k="highway" v="primary"/></way>
</osm>""".encode("utf-8")

    payload, report = robust_download_osm(
        bbox,
        timeout_seconds=120,
        historical_date=None,
        overpass_url="https://example.test/interpreter",
        user_agent="test-agent",
        max_tile_area_km2=1000.0,
        max_retries=2,
        retry_pause_seconds=0.0,
        download_func=flaky_download,
    )
    root = ET.fromstring(payload)

    assert report["tile_count"] > 1
    assert report["retry_count"] == 1
    assert len(root.findall("way")) == report["tile_count"]
    assert calls == report["tile_count"] + 1


def test_filter_osm_by_highways_keeps_nodes_and_restrictions_for_kept_ways(tmp_path: Path) -> None:
    source = tmp_path / "source.osm.xml.gz"
    target = tmp_path / "target.osm.xml.gz"
    payload = b"""<osm version="0.6">
  <node id="1" lat="51.0" lon="13.70"/>
  <node id="2" lat="51.0" lon="13.71"/>
  <node id="3" lat="51.0" lon="13.72"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/>
    <tag k="highway" v="primary"/>
  </way>
  <way id="11">
    <nd ref="2"/><nd ref="3"/>
    <tag k="highway" v="residential"/>
  </way>
  <relation id="20">
    <member type="way" ref="10" role="from"/>
    <tag k="type" v="restriction"/>
  </relation>
</osm>"""
    source.write_bytes(gzip.compress(payload))

    stats = filter_osm_by_highways(source, target, {"primary"})

    root = ET.fromstring(gzip.decompress(target.read_bytes()))
    assert [node.attrib["id"] for node in root.findall("node")] == ["1", "2"]
    assert [way.attrib["id"] for way in root.findall("way")] == ["10"]
    assert [relation.attrib["id"] for relation in root.findall("relation")] == ["20"]
    assert stats == {
        "kept_nodes": 2,
        "kept_ways": 1,
        "dropped_ways": 1,
        "kept_relations": 1,
    }


def test_filter_osm_by_highways_groups_interleaved_tiles_like_one_tree(tmp_path: Path) -> None:
    source = tmp_path / "merged.osm.xml"
    target = tmp_path / "filtered.osm.xml.gz"
    payload = b"""<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6" generator="tiles">
  <bounds minlat="51.0" minlon="13.0" maxlat="51.1" maxlon="13.1"/>
  <node id="1" lat="51.0" lon="13.70"><tag k="name" v="A &amp; B"/></node>
  <way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/></way>
  <relation id="20"><member type="way" ref="10" role="from"/><tag k="type" v="restriction"/></relation>
  <node id="2" lat="51.0" lon="13.71"/>
  <node id="3" lat="51.0" lon="13.72"/>
  <way id="11"><nd ref="2"/><nd ref="3"/><tag k="highway" v="primary"/></way>
  <way id="12"><nd ref="3"/><nd ref="1"/><tag k="highway" v="footway"/></way>
</osm>
"""
    source.write_bytes(payload)
    parsed = ET.fromstring(payload)
    expected = ET.Element("osm", parsed.attrib)
    expected.extend([parsed[0], *parsed.findall("node"), parsed[2], parsed[6], parsed[3]])

    stats = filter_osm_by_highways(source, target, {"primary"})

    assert gzip.decompress(target.read_bytes()) == ET.tostring(expected, encoding="utf-8", xml_declaration=True)
    assert stats == {"kept_nodes": 3, "kept_ways": 2, "dropped_ways": 1, "kept_relations": 1}


def test_filter_drops_vehicle_area_perimeters_but_keeps_linear_and_pedestrian_ways(tmp_path):
    source, target = tmp_path / "source.osm", tmp_path / "filtered.osm"
    root = ET.fromstring('<osm><node id="1" lat="0" lon="0"/><node id="2" lat="0" lon="1"/><node id="3" lat="1" lon="1"/></osm>')
    for identifier, highway, area in [("area", "service", "yes"), ("road", "service", "no"),
                                      ("square", "pedestrian", "yes")]:
        way = ET.SubElement(root, "way", id=identifier)
        for ref in ["1", "2", "3", "1"]:
            ET.SubElement(way, "nd", ref=ref)
        ET.SubElement(way, "tag", k="highway", v=highway)
        ET.SubElement(way, "tag", k="area", v=area)
    ET.ElementTree(root).write(source)
    original = source.read_bytes()
    stats = filter_osm_by_highways(source, target, {"service", "pedestrian"})
    assert {w.get("id") for w in ET.parse(target).getroot().findall("way")} == {"road", "square"}
    assert stats["dropped_vehicle_area_way_ids"] == ["area"]
    assert stats["dropped_ways"] == 1
    assert source.read_bytes() == original


def test_filter_osm_by_highways_selects_whole_ways_intersecting_bbox(tmp_path: Path) -> None:
    source = tmp_path / "source.osm.xml"
    target = tmp_path / "filtered.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lon="10.0" lat="50.0"/>
  <node id="2" lon="10.5" lat="50.5"/>
  <node id="3" lon="10.7" lat="50.7"/>
  <node id="4" lon="12.0" lat="52.0"/>
  <way id="101">
    <nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/>
    <tag k="highway" v="residential"/>
  </way>
</osm>""",
        encoding="utf-8",
    )

    stats = filter_osm_by_highways(
        source,
        target,
        {"residential"},
        bbox=parse_bbox("10.4,50.4,10.8,50.8"),
    )

    root = ET.parse(target).getroot()
    kept_node_ids = [node.attrib["id"] for node in root.findall("node")]
    kept_refs = [node.attrib["ref"] for node in root.find("way").findall("nd")]
    assert kept_node_ids == ["1", "2", "3", "4"]
    assert kept_refs == ["1", "2", "3", "4"]
    assert stats["kept_nodes"] == 4
    assert stats["kept_ways"] == 1
    assert stats["trimmed_ways"] == 0
    assert stats["dropped_nodes_outside_bbox"] == 0
    assert stats["bbox_selection_mode"] == "whole_ways_intersecting_bbox"
    assert stats["retained_nodes_outside_bbox"] == 2


def test_bbox_selection_preserves_reentry_crossings_and_restriction_nodes(tmp_path: Path) -> None:
    source, target = tmp_path / "source.osm.xml", tmp_path / "selected.osm.xml"
    root = ET.Element("osm", version="0.6")
    shapes = {
        "reentry": [(0.2, 0.2), (2, 0.5), (0.8, 0.8)],
        "through": [(-1, 0.5), (2, 0.5)],
        "corner": [(-1, 1), (1, -1)],
        "bbox_overlap_only": [(-1, 0.5), (0.5, 2)],
        "outside": [(2, 2), (3, 3)],
    }
    for identifier, points in shapes.items():
        way = ET.SubElement(root, "way", id=identifier)
        for index, (lon, lat) in enumerate(points):
            ref = f"{identifier}_{index}"
            ET.SubElement(root, "node", id=ref, lon=str(lon), lat=str(lat))
            ET.SubElement(way, "nd", ref=ref)
        ET.SubElement(way, "tag", k="highway", v="primary")
    relation = ET.SubElement(root, "relation", id="restriction")
    ET.SubElement(relation, "member", type="way", ref="reentry", role="from")
    ET.SubElement(relation, "member", type="node", ref="reentry_1", role="via")
    ET.SubElement(relation, "tag", k="type", v="restriction")
    ET.ElementTree(root).write(source, encoding="utf-8")
    original = source.read_bytes()
    stats = filter_osm_by_highways(source, target, {"primary"}, bbox=parse_bbox("0,0,1,1"))
    selected = ET.parse(target).getroot()
    assert {way.get("id") for way in selected.findall("way")} == {"reentry", "through", "corner"}
    for way in selected.findall("way"):
        assert ET.tostring(way) == ET.tostring(root.find(f"way[@id='{way.get('id')}']"))
    assert selected.find("node[@id='reentry_1']") is not None
    assert ET.tostring(selected.find("relation")) == ET.tostring(relation)
    assert stats["dropped_ways_outside_bbox"] == 2
    assert source.read_bytes() == original


def test_filter_osm_by_highways_limits_to_reference_way_scope(tmp_path: Path) -> None:
    source = tmp_path / "source.osm.xml"
    target = tmp_path / "filtered.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lon="10.0" lat="50.0"/>
  <node id="2" lon="10.1" lat="50.1"/>
  <node id="3" lon="10.2" lat="50.2"/>
  <way id="101">
    <nd ref="1"/><nd ref="2"/>
    <tag k="highway" v="primary"/>
  </way>
  <way id="202">
    <nd ref="2"/><nd ref="3"/>
    <tag k="highway" v="primary"/>
  </way>
  <relation id="30">
    <member type="way" ref="101" role="from"/>
    <member type="way" ref="202" role="to"/>
    <tag k="type" v="restriction"/>
  </relation>
</osm>""",
        encoding="utf-8",
    )

    stats = filter_osm_by_highways(
        source,
        target,
        {"primary"},
        allowed_way_ids={"101"},
    )

    root = ET.parse(target).getroot()
    assert [way.attrib["id"] for way in root.findall("way")] == ["101"]
    assert [node.attrib["id"] for node in root.findall("node")] == ["1", "2"]
    assert [relation.attrib["id"] for relation in root.findall("relation")] == ["30"]
    assert stats["kept_ways"] == 1
    assert stats["dropped_ways_outside_reference_scope"] == 1


def test_filter_osm_by_highways_forced_ways_bypass_categories_but_not_bbox(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.osm.xml"
    target = tmp_path / "filtered.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lon="10.0" lat="50.0"/>
  <node id="2" lon="10.1" lat="50.1"/>
  <node id="3" lon="10.2" lat="50.2"/>
  <node id="4" lon="10.3" lat="50.3"/>
  <node id="5" lon="12.0" lat="52.0"/>
  <node id="6" lon="12.1" lat="52.1"/>
  <way id="101">
    <nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/>
  </way>
  <way id="202">
    <nd ref="2"/><nd ref="3"/><tag k="highway" v="construction"/>
  </way>
  <way id="203">
    <nd ref="3"/><nd ref="4"/><tag k="highway" v="construction"/>
  </way>
  <way id="303">
    <nd ref="5"/><nd ref="6"/><tag k="highway" v="residential"/>
  </way>
  <way id="404">
    <nd ref="3"/><nd ref="4"/><tag k="highway" v="residential"/>
  </way>
</osm>""",
        encoding="utf-8",
    )

    stats = filter_osm_by_highways(
        source,
        target,
        {"primary", "construction"},
        bbox=parse_bbox("9.9,49.9,10.5,50.5"),
        allowed_way_ids={"101"},
        forced_way_ids={"202", "303", "404", "999"},
    )

    root = ET.parse(target).getroot()
    assert [way.attrib["id"] for way in root.findall("way")] == [
        "101",
        "202",
        "404",
    ]
    assert stats["forced_way_ids_requested"] == ["202", "303", "404", "999"]
    assert stats["forced_way_ids_kept"] == ["202", "404"]
    assert stats["forced_way_ids_missing"] == ["303", "999"]
    assert stats["forced_construction_way_ids_kept"] == ["202"]
    assert stats["dropped_ways_outside_bbox"] == 1


def test_build_osm_network_fails_closed_when_forced_way_is_missing(
    tmp_path: Path,
) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lat="51.0" lon="13.70"/>
  <node id="2" lat="51.0" lon="13.71"/>
  <node id="3" lat="53.0" lon="15.70"/>
  <node id="4" lat="53.0" lon="15.71"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/>
  </way>
  <way id="999">
    <nd ref="3"/><nd ref="4"/><tag k="highway" v="residential"/>
  </way>
</osm>""",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    report = build_osm_network(
        bbox="13.6000,50.9800,13.9000,51.1500",
        output_dir=tmp_path / "build",
        source_osm_path=source,
        allowed_highways={"primary"},
        forced_way_ids={"999"},
        clip_source_ways_to_bbox=False,
        command_runner=lambda command, **_kwargs: calls.append(command),
    )

    assert report["status"] == "fail"
    assert report["claim_status"] == "construction-invalid"
    assert report["forced_way_ids_requested"] == ["999"]
    assert report["forced_way_ids_kept"] == []
    assert report["forced_way_ids_missing"] == ["999"]
    assert report["filter_stats"]["forced_way_ids_missing"] == ["999"]
    assert "not kept inside the requested bbox" in report["error"]
    assert calls == []


def test_build_osm_network_forced_construction_uses_official_typemap_overlay(
    tmp_path: Path,
) -> None:
    typemap_dir = tmp_path / "sumo_home" / "data" / "typemap"
    typemap_dir.mkdir(parents=True)
    base_typemap = typemap_dir / "osmNetconvert.typ.xml"
    base_typemap.write_text(
        """<types>
  <type id="highway.primary" numLanes="2" speed="27.78"/>
  <type id="highway.construction" numLanes="1" speed="13.89"
        priority="4" oneway="false" discard="true"/>
</types>""",
        encoding="utf-8",
    )
    source = tmp_path / "input.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lat="51.0" lon="13.70"/>
  <node id="2" lat="51.0" lon="13.71"/>
  <node id="3" lat="51.0" lon="13.72"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/><tag k="highway" v="construction"/>
  </way>
  <way id="11">
    <nd ref="2"/><nd ref="3"/><tag k="highway" v="construction"/>
  </way>
  <way id="12">
    <nd ref="1"/><nd ref="3"/><tag k="highway" v="primary"/>
  </way>
</osm>""",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_runner(
        command: list[str],
        *,
        cwd: Path | None = None,
        timeout_seconds: float = 60.0,
    ) -> CommandResult:
        calls.append(command)
        assert cwd is not None
        output = cwd / command[command.index("--output-file") + 1]
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("<net/>", encoding="utf-8")
        return CommandResult(
            command=command,
            cwd=str(cwd),
            status="pass",
            returncode=0,
        )

    report = build_osm_network(
        bbox="13.6000,50.9800,13.9000,51.1500",
        output_dir=tmp_path / "build",
        prefix="demo",
        source_osm_path=source,
        allowed_highways={"primary", "construction"},
        allowed_way_ids={"12"},
        forced_way_ids={"10"},
        sumo_home=tmp_path / "sumo_home",
        command_runner=fake_runner,
    )

    assert report["status"] == "pass"
    assert report["forced_way_ids_requested"] == ["10"]
    assert report["forced_way_ids_kept"] == ["10"]
    assert report["forced_way_ids_missing"] == []
    assert report["forced_construction_way_ids_kept"] == ["10"]
    filtered_root = ET.fromstring(gzip.decompress(Path(report["filtered_osm_file"]).read_bytes()))
    assert [way.attrib["id"] for way in filtered_root.findall("way")] == [
        "10",
        "12",
    ]
    command = calls[0]
    type_files = command[command.index("--type-files") + 1].split(",")
    assert type_files == [
        str(base_typemap),
        "logs/demo_forced_construction.typ.xml",
    ]
    overlay_file = Path(report["forced_construction_type_overlay_file"])
    overlay_type = ET.parse(overlay_file).getroot().find("type")
    assert overlay_type is not None
    assert overlay_type.attrib == {
        "id": "highway.construction",
        "numLanes": "1",
        "speed": "13.89",
        "priority": "4",
        "oneway": "false",
        "discard": "false",
    }


def test_build_osm_network_forced_construction_rejects_unparseable_typemap(
    tmp_path: Path,
) -> None:
    typemap_dir = tmp_path / "sumo_home" / "data" / "typemap"
    typemap_dir.mkdir(parents=True)
    (typemap_dir / "osmNetconvert.typ.xml").write_text(
        "<types>",
        encoding="utf-8",
    )
    source = tmp_path / "input.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lat="51.0" lon="13.70"/>
  <node id="2" lat="51.0" lon="13.71"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/><tag k="highway" v="construction"/>
  </way>
</osm>""",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    report = build_osm_network(
        bbox="13.6000,50.9800,13.9000,51.1500",
        output_dir=tmp_path / "build",
        source_osm_path=source,
        allowed_highways={"primary"},
        forced_way_ids={"10"},
        sumo_home=tmp_path / "sumo_home",
        command_runner=lambda command, **_kwargs: calls.append(command),
    )

    assert report["status"] == "fail"
    assert report["claim_status"] == "construction-invalid"
    assert "not parseable" in report["error"]
    assert report["forced_way_ids_kept"] == ["10"]
    assert calls == []


def test_build_osm_network_from_existing_osm_runs_netconvert_and_records_artifacts(tmp_path: Path) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lat="51.0" lon="13.70"/>
  <node id="2" lat="51.0" lon="13.71"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/>
    <tag k="highway" v="primary"/>
  </way>
</osm>""",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_runner(command: list[str], *, cwd: Path | None = None, timeout_seconds: float = 60.0):
        calls.append(command)
        output = Path(command[command.index("--output-file") + 1])
        if not output.is_absolute():
            assert cwd is not None
            output = cwd / output
        assert output.parent.is_dir()
        output.write_text("<net/>", encoding="utf-8")
        return CommandResult(command=command, cwd=str(cwd), status="pass", returncode=0)

    report = build_osm_network(
        bbox="13.6000,50.9800,13.9000,51.1500",
        output_dir=tmp_path / "build",
        prefix="demo",
        source_osm_path=source,
        allowed_highways={"primary"},
        command_runner=fake_runner,
    )

    assert report["status"] == "pass"
    assert report["claim_status"] == "diagnostic-demo"
    assert Path(report["filtered_osm_file"]).is_file()
    assert Path(report["net_file"]).is_file()
    assert Path(report["command_record"]).is_file()
    assert Path(report["build_manifest_file"]).is_file()
    assert report["netconvert_output_original_names"]["requested"] is True
    assert report["netconvert_output_original_names"]["netconvert_option"] == "--output.original-names"
    manifest = json.loads(Path(report["build_manifest_file"]).read_text(encoding="utf-8"))
    assert manifest["build_scope"] == {
        "allowed_way_ids_count": None,
        "bbox": "13.6000,50.9800,13.9000,51.1500",
        "clip_source_ways_to_bbox": True,
        "bbox_selection_mode": "whole_ways_intersecting_bbox",
        "geo_boundary": None,
        "include_railway": False,
        "road_classes": ["primary"],
        "tls_join_distance_m": 35.0,
        "traffic_side": "right",
    }
    assert manifest["netconvert"]["output_original_names"]["requested"] is True
    assert manifest["netconvert"]["output_original_names"]["expected_parameter_keys"] == [
        "origId",
        "origID",
    ]
    assert manifest["sumo_road_snapshot_import_contract"] == report["sumo_road_snapshot_import_contract"]
    assert (
        manifest["sumo_road_snapshot_import_contract"]["imported_source_sha256"]
        == manifest["netconvert_input_osm_snapshot"]["sha256"]
    )
    command_log = Path(report["command_record"]).read_text(encoding="utf-8")
    assert "netconvert_output_original_names_requested=true" in command_log
    assert "netconvert_output_original_names_option=--output.original-names" in command_log
    assert calls == [
        [
            "netconvert",
            "--osm-files",
            "osm/demo_filtered.osm.xml.gz",
            "--precision",
            "6",
            "--output-file",
            "sumo/demo.net.xml",
            "--proj.utm",
            "--junctions.internal-link-detail",
            "25",
            "--no-turnarounds.except-deadend",
            "--osm.all-attributes",
            "--output.original-names",
            "--tls.join",
            "--tls.join-dist",
            "35",
            "--verbose",
        ]
    ]


def test_build_osm_network_passes_geo_boundary_to_netconvert(tmp_path: Path) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lat="51.0" lon="13.70"/>
  <node id="2" lat="51.0" lon="13.71"/>
  <way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/></way>
</osm>""",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_runner(command: list[str], *, cwd: Path, timeout_seconds: float) -> CommandResult:
        calls.append(command)
        output = cwd / command[command.index("--output-file") + 1]
        output.write_text("<net/>", encoding="utf-8")
        return CommandResult(command=command, cwd=str(cwd), status="pass", returncode=0)

    boundary = "13.69,50.99,13.72,50.99,13.72,51.01,13.69,51.01"
    report = build_osm_network(
        bbox="13.6000,50.9800,13.9000,51.1500",
        geo_boundary=boundary,
        tls_join_distance_m=75.0,
        output_dir=tmp_path / "build",
        source_osm_path=source,
        allowed_highways={"primary"},
        command_runner=fake_runner,
    )

    command = calls[0]
    assert command[command.index("--keep-edges.in-geo-boundary") + 1] == boundary
    assert command[command.index("--tls.join-dist") + 1] == "75"
    assert report["geo_boundary"] == boundary


@pytest.mark.parametrize("distribution", ["binary", "share", "package"])
def test_visual_profile_resolves_its_type_maps_without_sumo_home(tmp_path, monkeypatch, distribution):
    from astra_sumo.core import osm_network
    monkeypatch.delenv("SUMO_HOME", raising=False)
    executable = tmp_path / "install/bin/netconvert"
    executable.parent.mkdir(parents=True)
    executable.touch()
    package = tmp_path / "python/sumo/__init__.py"
    home = {"binary": executable.parent.parent, "share": executable.parent.parent / "share/sumo",
            "package": package.parent}[distribution]
    type_dir = home / "data/typemap"
    type_dir.mkdir(parents=True)
    for name in osm_network.REFERENCE_VISUAL_SUMO_TYPEMAPS:
        (type_dir / name).write_text("<types/>", encoding="utf-8")
    monkeypatch.setattr(osm_network, "find_spec", lambda _: SimpleNamespace(origin=str(package)))
    logs = tmp_path / "logs"
    logs.mkdir()
    options, warnings = osm_network._reference_visual_type_options(tmp_path, logs, "demo", netconvert_binary=str(executable))
    supplied = options[1].split(",")
    assert supplied[:-1] == [str(path.relative_to(tmp_path)).replace("\\", "/")
                            for path in (type_dir / name for name in osm_network.REFERENCE_VISUAL_SUMO_TYPEMAPS)]
    assert not warnings and "SUMO_HOME" not in osm_network.os.environ
    (type_dir / osm_network.REFERENCE_VISUAL_SUMO_TYPEMAPS[0]).unlink()
    with pytest.raises(ValueError, match="requires SUMO type maps"):
        osm_network._reference_visual_type_options(tmp_path, logs, "missing", explicit_sumo_home=home,
                                                   netconvert_binary=str(executable))


def test_build_osm_network_reference_visual_detail_profile_imports_pedestrian_tls_structure(
    tmp_path: Path, monkeypatch
) -> None:
    typemap_dir = tmp_path / "sumo_home" / "data" / "typemap"
    typemap_dir.mkdir(parents=True)
    for name in ("osmNetconvert.typ.xml", "osmNetconvertBicycle.typ.xml", "osmNetconvertPedestrians.typ.xml"):
        (typemap_dir / name).write_text("<types/>", encoding="utf-8")
    monkeypatch.setenv("SUMO_HOME", str(tmp_path / "sumo_home"))

    source = tmp_path / "input.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lat="51.0" lon="13.70"/>
  <node id="2" lat="51.0" lon="13.71"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/>
    <tag k="highway" v="primary"/>
    <tag k="sidewalk" v="both"/>
  </way>
</osm>""",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_runner(command: list[str], *, cwd: Path | None = None, timeout_seconds: float = 60.0):
        calls.append(command)
        output = Path(command[command.index("--output-file") + 1])
        if not output.is_absolute():
            assert cwd is not None
            output = cwd / output
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("<net/>", encoding="utf-8")
        return CommandResult(command=command, cwd=str(cwd), status="pass", returncode=0)

    report = build_osm_network(
        bbox="13.6000,50.9800,13.9000,51.1500",
        output_dir=tmp_path / "build",
        prefix="demo",
        source_osm_path=source,
        allowed_highways={"primary"},
        netconvert_profile="reference_visual_detail",
        command_runner=fake_runner,
    )

    command = calls[0]
    assert report["status"] == "pass"
    assert report["netconvert_profile"] == "reference_visual_detail"
    assert report["netconvert_profile_options"] == [
        "--osm.bike-access",
        "--osm.sidewalks",
        "--osm.crossings",
        "--osm.turn-lanes",
        "--sidewalks.guess.from-permissions",
        "--crossings.guess",
        "--walkingareas",
        "--tls.guess",
        "--tls.guess-signals",
        "--tls.rebuild",
        "--tls.default-type",
        "actuated",
    ]
    for option in report["netconvert_profile_options"]:
        assert option in command
    assert "--tls.guess.joining" not in command
    assert not [option for option in command if option.startswith("--no-turnarounds")]
    type_files = command[command.index("--type-files") + 1].split(",")
    assert type_files[:-1] == [
        str(typemap_dir / "osmNetconvert.typ.xml"),
        str(typemap_dir / "osmNetconvertBicycle.typ.xml"),
        str(typemap_dir / "osmNetconvertPedestrians.typ.xml"),
    ]
    service_type_file = tmp_path / "build" / type_files[-1]
    assert service_type_file.is_file()
    service_type_text = service_type_file.read_text(encoding="utf-8")
    assert 'id="highway.service"' in service_type_text
    assert 'disallow="pedestrian' in service_type_text
    manifest = json.loads(Path(report["build_manifest_file"]).read_text(encoding="utf-8"))
    expected_inputs = [{"path": str((tmp_path / "build" / value).resolve()),
                        "sha256": hashlib.sha256((tmp_path / "build" / value).read_bytes()).hexdigest()}
                       for value in type_files]
    assert report["netconvert_type_map_inputs"] == manifest["netconvert"]["type_map_inputs"] == expected_inputs


_PEDESTRIAN_LANE_OPTIONS = ["--osm.sidewalks", "--osm.crossings", "--crossings.guess", "--walkingareas"]


def _signal_reference_runner(calls: list[list[str]], plain_nodes: str | None):
    """Fake netconvert: the vehicle-road reference build writes plain nodes, every other build a net file."""
    def runner(command: list[str], *, cwd: Path, timeout_seconds: float) -> CommandResult:
        calls.append(command)
        if "--output-file" not in command:
            if plain_nodes is None:
                return CommandResult(command=command, cwd=str(cwd), status="fail", returncode=1)
            prefix = cwd / command[command.index("--plain-output-prefix") + 1]
            Path(f"{prefix}.nod.xml").write_text(plain_nodes, encoding="utf-8")
        else:
            (cwd / command[command.index("--output-file") + 1]).write_text("<net/>", encoding="utf-8")
        return CommandResult(command=command, cwd=str(cwd), status="pass", returncode=0)
    return runner


def _master_command(calls: list[list[str]]) -> list[str]:
    """The last build of the master; the junction-join run that follows it writes plain nodes only."""
    return [command for command in calls if "--output-file" in command][-1]


_SIGNAL_GROUP_OSM = """<osm version="0.6">
  <node id="1" lat="51.0" lon="13.700"/>
  <node id="2" lat="51.0" lon="13.701"><tag k="highway" v="traffic_signals"/></node>
  <node id="3" lat="51.0" lon="13.7013"><tag k="highway" v="traffic_signals"/></node>
  <node id="4" lat="51.0" lon="13.703"><tag k="highway" v="traffic_signals"/></node>
  <node id="5" lat="51.001" lon="13.703"/>
  <way id="10"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><tag k="highway" v="primary"/></way>
  <way id="20"><nd ref="4"/><nd ref="5"/><tag k="highway" v="cycleway"/></way>
</osm>"""


def test_multimodal_master_takes_its_signal_groups_from_a_vehicle_road_build(tmp_path: Path) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(_SIGNAL_GROUP_OSM, encoding="utf-8")
    calls: list[list[str]] = []
    plain_nodes = """<nodes>
    <node id="1" x="0" y="0" type="priority"/>
    <node id="2" x="70" y="0" type="traffic_light" tl="joinedS_2_3"/>
    <node id="3" x="91" y="0" type="traffic_light_right_on_red" tl="joinedS_2_3"/>
    <node id="4" x="210" y="0" type="traffic_light" tl="4"/>
</nodes>"""
    report = build_osm_network(bbox="13.6000,50.9800,13.9000,51.1500", prefix="demo", output_dir=tmp_path / "build",
                               source_osm_path=source, allowed_highways={"primary", "cycleway"},
                               netconvert_profile="multimodal", multimodal_modes=["bicycle"],
                               command_runner=_signal_reference_runner(calls, plain_nodes))

    # The clusters of netconvert's own junction join are asked for once the master stands.
    reference_command, command, geometry_command = calls
    assert geometry_command[-6:] == ["--no-internal-links", "--junctions.join", "--junctions.join-dist", "10",
                                     "--max-join-ids", "100000"]
    assert "--osm.bike-access" in geometry_command and "--node-files" not in geometry_command
    assert report["netconvert_signal_grouping"]["split_junction_joins"]["geometry_joins"]["status"] == "no_effect"
    root = tmp_path / "build"
    reference_osm = root / reference_command[reference_command.index("--osm-files") + 1]
    with gzip.open(reference_osm, "rt", encoding="utf-8") as handle:
        assert [way.get("id") for way in ET.parse(handle).getroot().iter("way")] == ["10"]
    grouping = report["netconvert_signal_grouping"]
    assert (grouping["status"], grouping["reference_highways"]) == ("measured", ["primary"])
    assert (grouping["controller_count"], grouping["joined_controller_count"], grouping["patched_node_count"]) == (2, 1, 2)
    assert "--tls.join" not in command and "--tls.join-dist" not in command
    node_file = root / command[command.index("--node-files") + 1]
    assert str(node_file.resolve()) == grouping["node_file"]
    assert [(node.get("id"), node.get("type"), node.get("tl")) for node in ET.parse(node_file).getroot()] == [
        ("2", "traffic_light", "joinedS_2_3"), ("3", "traffic_light_right_on_red", "joinedS_2_3")]
    manifest = json.loads(Path(report["build_manifest_file"]).read_text(encoding="utf-8"))
    assert manifest["netconvert"]["signal_grouping"] == grouping
    assert "signal_grouping=measured" in Path(report["command_record"]).read_text(encoding="utf-8")


_SIGNAL = {"highway": "traffic_signals"}
_MARKED_SIGNAL = {"highway": "traffic_signals", "crossing": "traffic_signals"}
# Signal nodes along one primary road; 7, 9 and 15 are junctions with a residential road through them.
_CROSSING_SIGNAL_TAGS = {
    "2": _SIGNAL, "3": _SIGNAL, "4": _SIGNAL, "5": _SIGNAL, "11": _SIGNAL, "14": _SIGNAL,
    "7": {"highway": "crossing"},
    "8": {"crossing": "traffic_signals;marked"},
    "9": _MARKED_SIGNAL,
    "10": {"highway": "traffic_signals", "traffic_signals": "pedestrian_crossing"},
    "12": _MARKED_SIGNAL,
    "13": {**_MARKED_SIGNAL, "traffic_signals:direction": "forward"},
    "15": {"crossing": "traffic_signals"},
}


def _crossing_signal_osm(path: Path) -> None:
    order = ["1", "2", "3", "7", "4", "8", "9", "5", "10", "11", "12", "13", "14", "15", "6"]
    nodes = [(node_id, 51.0, 13.700 + index * 0.0003) for index, node_id in enumerate(order)]
    sides = {node_id: (f"{node_id}01", f"{node_id}02") for node_id in ("7", "9", "15")}
    nodes += [(side, 51.0 + offset, lon) for node_id, lat, lon in list(nodes) if node_id in sides
              for side, offset in zip(sides[node_id], (0.001, -0.001))]
    text = "".join(f'<node id="{node_id}" lat="{lat}" lon="{lon:.4f}">'
                   + "".join(f'<tag k="{key}" v="{value}"/>'
                             for key, value in _CROSSING_SIGNAL_TAGS.get(node_id, {}).items())
                   + "</node>" for node_id, lat, lon in nodes)
    ways = [("10", order, "primary"), *((f"2{index}", [first, node_id, last], "residential")
                                        for index, (node_id, (first, last)) in enumerate(sides.items()))]
    text += "".join(f'<way id="{way_id}">' + "".join(f'<nd ref="{ref}"/>' for ref in refs)
                    + f'<tag k="highway" v="{highway}"/></way>' for way_id, refs, highway in ways)
    path.write_text(f'<osm version="0.6">{text}</osm>', encoding="utf-8")


def _joined_plain_nodes(controllers: dict[str, list[str]]) -> str:
    return "<nodes>" + "".join(f'<node id="{node_id}" x="0" y="0" type="traffic_light" tl="{tl}"/>'
                               for tl, members in controllers.items() for node_id in members) + "</nodes>"


def test_multimodal_signal_groups_leave_crossing_signals_out(tmp_path: Path, monkeypatch) -> None:
    # With _GROUP_CROSSING_SIGNALS off every crossing signal leaves its group (the classification under test).
    monkeypatch.setattr(osm_network_module, "_GROUP_CROSSING_SIGNALS", False)
    source = tmp_path / "input.osm.xml"
    _crossing_signal_osm(source)
    controllers = {"joinedS_2_3_7": ["2", "3", "7"], "joinedS_4_8_9": ["4", "8", "9"], "joinedS_5_10": ["5", "10"],
                   "joinedS_11_12_13": ["11", "12", "13"], "joinedS_14_15": ["14", "15"]}
    calls: list[list[str]] = []
    report = build_osm_network(bbox="13.6000,50.9800,13.9000,51.1500", prefix="demo", output_dir=tmp_path / "build",
                               source_osm_path=source, allowed_highways={"primary", "residential"},
                               netconvert_profile="multimodal", multimodal_modes=["pedestrian"],
                               command_runner=_signal_reference_runner(calls, _joined_plain_nodes(controllers)))

    grouping = report["netconvert_signal_grouping"]
    master = _master_command(calls)
    node_file = tmp_path / "build" / master[master.index("--node-files") + 1]
    # highway=crossing splits even on a junction (7); other crossing tags split only off a junction (8, 10, 12)
    # and never from a highway=traffic_signals stop line with a direction (13).
    assert [(node.get("id"), node.get("tl")) for node in ET.parse(node_file).getroot()] == [
        ("11", "joinedS_11_12_13"), ("13", "joinedS_11_12_13"), ("14", "joinedS_14_15"), ("15", "joinedS_14_15"),
        ("2", "joinedS_2_3_7"), ("3", "joinedS_2_3_7"), ("4", "joinedS_4_8_9"), ("9", "joinedS_4_8_9")]
    assert (grouping["joined_controller_count"], grouping["patched_node_count"]) == (4, 8)
    assert (grouping["crossing_signal_node_count"], grouping["split_controller_count"]) == (4, 4)
    assert grouping["split_controllers"] == [
        {"tl": "joinedS_11_12_13", "crossing_signal_nodes": ["12"], "junction_signal_nodes": ["11", "13"],
         "dissolved": False},
        {"tl": "joinedS_2_3_7", "crossing_signal_nodes": ["7"], "junction_signal_nodes": ["2", "3"], "dissolved": False},
        {"tl": "joinedS_4_8_9", "crossing_signal_nodes": ["8"], "junction_signal_nodes": ["4", "9"], "dissolved": False},
        {"tl": "joinedS_5_10", "crossing_signal_nodes": ["10"], "junction_signal_nodes": ["5"], "dissolved": True}]


def test_multimodal_master_joins_no_signal_when_every_group_dissolves(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(osm_network_module, "_GROUP_CROSSING_SIGNALS", False)
    source = tmp_path / "input.osm.xml"
    _crossing_signal_osm(source)
    calls: list[list[str]] = []
    report = build_osm_network(bbox="13.6000,50.9800,13.9000,51.1500", prefix="demo", output_dir=tmp_path / "build",
                               source_osm_path=source, allowed_highways={"primary", "residential"},
                               netconvert_profile="multimodal", multimodal_modes=["pedestrian"],
                               command_runner=_signal_reference_runner(calls, _joined_plain_nodes(
                                   {"joinedS_5_10": ["5", "10"]})))

    grouping = report["netconvert_signal_grouping"]
    assert (grouping["status"], grouping["reason"], grouping["split_controller_count"]) == (
        "no_effect", "every_joined_group_dissolved", 1)
    assert "--node-files" not in calls[-1] and "--tls.join" not in calls[-1]



def test_signal_groups_keep_their_crossings_until_the_program_is_long(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _vehicle_signal_groups

    source = tmp_path / "input.osm.xml"
    _crossing_signal_osm(source)
    controllers = {"joinedS_2_3_7": ["2", "3", "7"], "joinedS_5_10": ["5", "10"]}

    def groups(name: str, **fallbacks):
        calls: list[list[str]] = []
        report = _vehicle_signal_groups(
            filtered_osm=source, root=tmp_path, work_dir=tmp_path / name, allowed_highways={"primary", "residential"},
            tls_join_distance_m=35.0, input_options=[], include_railway=False, allowed_railways=None,
            netconvert_binary="netconvert", command_runner=_signal_reference_runner(calls, _joined_plain_nodes(controllers)),
            timeout_seconds=60.0, **fallbacks)
        rows = [] if not report.get("node_file") else [
            (node.get("id"), node.get("tl")) for node in ET.parse(report["node_file"]).getroot() if node.tag == "node"]
        return report, rows

    report, rows = groups("plain")
    # Crossing signals 7 and 10 stay in their groups.
    assert {("7", "joinedS_2_3_7"), ("10", "joinedS_5_10")} <= set(rows)
    assert report["crossing_stripped_groups"] == [] and report["dissolved_long_groups"] == []
    # A long program first takes the crossings out of the group ...
    report, rows = groups("long", long_centres=["joinedS_2_3_7"])
    assert report["crossing_stripped_groups"] == ["joinedS_2_3_7"]
    assert ("7", "joinedS_2_3_7") not in rows and ("2", "joinedS_2_3_7") in rows
    # ... and a group still long without them is dissolved.
    report, rows = groups("still_long", long_centres=["joinedS_2_3_7"], stripped_groups=["joinedS_2_3_7"])
    assert report["dissolved_long_groups"] == ["joinedS_2_3_7"]
    assert not any(tl == "joinedS_2_3_7" for _, tl in rows)

# A priority junction 1 with a stop-line signal 15 m up each arm; 15 also carries a crossing.
_STOP_LINE_ARMS = {"2": ((-200, 0), "12", (-15, 0)), "3": ((200, 0), "13", (15, 0)),
                   "4": ((0, 200), "14", (0, 15)), "5": ((0, -200), "15", (0, -15))}


def _stop_line_reference_runner(calls: list[list[str]], *, check_programs: str = "", masters: list[str] | None = None):
    """Fake netconvert: the reference build writes plain nodes, edges and signalised connections of the junction.

    The check build (plain prefix vehicle_reference_check) adds ``check_programs`` to its tll file; master builds
    write the next of ``masters`` (an empty net when none is left).
    """
    nodes = ['<node id="1" x="0" y="0" type="priority"/>']
    edges, connections = [], []
    for end, (end_xy, signal, signal_xy) in _STOP_LINE_ARMS.items():
        nodes += [f'<node id="{end}" x="{end_xy[0]}" y="{end_xy[1]}" type="dead_end"/>',
                  f'<node id="{signal}" x="{signal_xy[0]}" y="{signal_xy[1]}" type="traffic_light" tl="{signal}"/>']
        for start, stop in ((end, signal), (signal, "1"), ("1", signal), (signal, end)):
            edges.append(f'<edge id="{start}_{stop}" from="{start}" to="{stop}" numLanes="1" '
                         'disallow="tram rail_urban rail rail_electric rail_fast ship"/>')
        connections += [f'<connection from="{end}_{signal}" to="{signal}_1" fromLane="0" toLane="0" tl="{signal}" '
                        'linkIndex="0"/>',
                        f'<connection from="1_{signal}" to="{signal}_{end}" fromLane="0" toLane="0" tl="{signal}" '
                        'linkIndex="1"/>']
    plain = {"nod": f"<nodes>{''.join(nodes)}</nodes>", "edg": f"<edges>{''.join(edges)}</edges>",
             "tll": f"<tlLogics>{''.join(connections)}</tlLogics>"}
    masters = list(masters or [])

    def runner(command: list[str], *, cwd: Path, timeout_seconds: float) -> CommandResult:
        calls.append(command)
        if "--output-file" not in command:
            prefix = cwd / command[command.index("--plain-output-prefix") + 1]
            for suffix, text in plain.items():
                if suffix == "tll" and prefix.name == "vehicle_reference_check":
                    text = f"<tlLogics>{check_programs}{''.join(connections)}</tlLogics>"
                Path(f"{prefix}.{suffix}.xml").write_text(text, encoding="utf-8")
        else:
            (cwd / command[command.index("--output-file") + 1]).write_text(
                masters.pop(0) if masters else "<net/>", encoding="utf-8")
        return CommandResult(command=command, cwd=str(cwd), status="pass", returncode=0)
    return runner


def _stop_line_osm(path: Path) -> None:
    tags = {"12": _SIGNAL, "13": _SIGNAL, "14": _SIGNAL, "15": {"highway": "crossing", "crossing": "traffic_signals"}}
    text = '<node id="1" lat="51.0" lon="13.7"/>'
    for index, (end, (_, signal, _)) in enumerate(_STOP_LINE_ARMS.items()):
        text += f'<node id="{end}" lat="51.0{index}" lon="13.71"/><node id="{signal}" lat="51.0{index}5" lon="13.705">'
        text += "".join(f'<tag k="{key}" v="{value}"/>' for key, value in tags[signal].items()) + "</node>"
        text += (f'<way id="{end}0"><nd ref="1"/><nd ref="{signal}"/><nd ref="{end}"/>'
                 '<tag k="highway" v="primary"/></way>')
    path.write_text(f'<osm version="0.6">{text}</osm>', encoding="utf-8")


def _build_stop_line_junction(tmp_path: Path, calls: list[list[str]], **runner_options: Any) -> dict[str, Any]:
    source = tmp_path / "input.osm.xml"
    _stop_line_osm(source)
    return build_osm_network(bbox="13.6000,50.9800,13.9000,51.1500", prefix="demo", output_dir=tmp_path / "build",
                             source_osm_path=source, allowed_highways={"primary"},
                             netconvert_profile="multimodal", multimodal_modes=["pedestrian"],
                             command_runner=_stop_line_reference_runner(calls, **runner_options))


def _node_rows(path: Path) -> list[tuple[str | None, str | None, str | None]]:
    return [(node.get("id"), node.get("type"), node.get("tl")) for node in ET.parse(path).getroot()]


@pytest.mark.parametrize(("distance_m", "crossing_signals", "expected_centres"),
                         [(36.0, "keep", 1), (36.0, "demote", 1), (10.0, "keep", 0)])
def test_multimodal_master_signals_a_junction_from_its_stop_line_signals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, distance_m: float, crossing_signals: str, expected_centres: int
) -> None:
    from astra_sumo.core import osm_network

    monkeypatch.setattr(osm_network, "_STOP_LINE_SIGNAL_DISTANCE_M", distance_m)
    monkeypatch.setattr(osm_network, "_STOP_LINE_CROSSING_SIGNALS", crossing_signals)
    calls: list[list[str]] = []
    report = _build_stop_line_junction(tmp_path, calls)

    grouping = report["netconvert_signal_grouping"]
    centres = grouping["stop_line_centres"]
    assert (centres["centre_count"], grouping["centre_controller_count"]) == (expected_centres, expected_centres)
    if not expected_centres:
        assert (grouping["status"], grouping["reason"]) == ("no_effect", "no_joined_vehicle_signals")
        assert centres["rejected_cluster_counts"] == {"no_signalised_approach": 1}
        assert "--node-files" not in calls[-1] and len(calls) == 2
        return
    # Reference build, the check build with the node file, then the master.
    assert [Path(command[command.index("--plain-output-prefix") + 1]).name for command in calls[:2]] == [
        "vehicle_reference", "vehicle_reference_check"]
    assert "--tls.join" not in calls[1] and "--node-files" in calls[1] and len(calls) == 4
    master = _master_command(calls)
    node_file = tmp_path / "build" / master[master.index("--node-files") + 1]
    # The junction gets one controller and the three stop lines become priority nodes. The crossing signal keeps
    # its own controller or becomes a priority node as well.
    demoted = [("15", "priority", None)] if crossing_signals == "demote" else []
    assert _node_rows(node_file) == [
        ("1", "traffic_light", "SL_1"), ("12", "priority", None), ("13", "priority", None), ("14", "priority", None),
        *demoted]
    assert (grouping["status"], grouping["centre_node_count"], grouping["demoted_signal_node_count"],
            grouping["kept_crossing_signal_node_count"], grouping["demoted_crossing_signal_node_count"]) == (
        "measured", 1, 3 + len(demoted), int(crossing_signals == "keep"), len(demoted))
    assert centres["centres"] == [{"tl": "SL_1", "nodes": ["1"], "passenger_approach_count": 4,
                                   "signalised_passenger_approach_count": 4,
                                   "demoted_signal_nodes": ["12", "13", "14"], "crossing_signal_nodes": ["15"]}]
    assert centres["guard_rounds"] == [{"returncode": 0, "centre_programs": 0, "long_centres": {}}]
    # The fake master is empty, so no row took effect; nothing was rebuilt.
    assert (grouping["master_check"]["status"], grouping["master_check"]["not_applied_count"],
            grouping["master_rebuild_count"]) == ("review_required", 4 + len(demoted), 0)
    assert any("did not take effect in the master" in warning for warning in report["warnings"])


def test_stop_line_centre_with_a_long_program_is_dropped(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    long_program = ('<tlLogic id="SL_1" type="static" programID="0" offset="0">'
                    + '<phase duration="31" state="G"/><phase duration="3" state="y"/>' * 8 + "</tlLogic>")
    report = _build_stop_line_junction(tmp_path, calls, check_programs=long_program)

    grouping = report["netconvert_signal_grouping"]
    centres = grouping["stop_line_centres"]
    # 272 s is above the 90 s limit: the single-node centre is dropped and its stop lines keep their signals.
    assert centres["guard_rounds"] == [{"returncode": 0, "centre_programs": 1, "long_centres": {"SL_1": 272.0}}]
    assert (centres["centre_count"], centres["long_cycle_fallback_count"], grouping["dropped_nodes"]) == (0, 1, ["1"])
    assert (grouping["status"], grouping["reason"]) == ("no_effect", "no_joined_vehicle_signals")
    assert "--node-files" not in calls[-1]


def _series_master(down_state: str, gap_m: float = 0.2) -> str:
    """A master where crossing signal 15 sits ``gap_m`` before centre SL_1 on the lane from arm 5."""
    return (
        '<net><edge id="5_15" from="5" to="15"><lane id="5_15_0" length="100"/></edge>'
        f'<edge id="15_1" from="15" to="1"><lane id="15_1_0" length="{gap_m}"/></edge>'
        '<edge id="1_12" from="1" to="12"><lane id="1_12_0" length="15"/></edge>'
        '<tlLogic id="15" type="static" programID="0" offset="0"><phase duration="45" state="G"/>'
        '<phase duration="45" state="r"/></tlLogic>'
        '<tlLogic id="SL_1" type="static" programID="0" offset="0">'
        f'<phase duration="45" state="{down_state[0]}"/><phase duration="45" state="{down_state[1]}"/></tlLogic>'
        '<connection from="5_15" to="15_1" fromLane="0" toLane="0" tl="15" linkIndex="0"/>'
        '<connection from="15_1" to="1_12" fromLane="0" toLane="0" tl="SL_1" linkIndex="0"/></net>')


@pytest.mark.parametrize(("down_state", "trap"), [("rG", True), ("GG", False)])
def test_series_signal_traps_need_common_green_below_one_car_of_storage(
    tmp_path: Path, down_state: str, trap: bool
) -> None:
    from astra_sumo.core.osm_network import _series_signal_traps

    net = tmp_path / "master.net.xml"
    net.write_text(_series_master(down_state), encoding="utf-8")
    series = _series_signal_traps(net)

    assert (series["pair_count"], series["trap_count"]) == (1, int(trap))
    if trap:
        assert {key: series["traps"][0][key] for key in ("upstream_node", "downstream_node", "storage_m",
                                                          "common_green_s", "horizon_s")} == {
            "upstream_node": "15", "downstream_node": "1", "storage_m": 0.2, "common_green_s": 0, "horizon_s": 90}


def test_series_signal_traps_reach_as_far_as_a_block_that_holds_one_car(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _series_signal_traps

    net = tmp_path / "master.net.xml"
    # 11 m between the two stop lines hold one car: with no common green one car passes per cycle.
    net.write_text(_series_master("rG", gap_m=11.0), encoding="utf-8")
    assert (_series_signal_traps(net)["trap_count"], _series_signal_traps(net)["traps"][0]["storage_m"]) == (1, 11.0)
    # 16 m hold two cars: the pair is not looked at.
    net.write_text(_series_master("rG", gap_m=16.0), encoding="utf-8")
    assert _series_signal_traps(net)["pair_count"] == 0


def test_master_is_rebuilt_once_with_the_crossing_signal_that_blocks_a_centre_demoted(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    report = _build_stop_line_junction(tmp_path, calls, masters=[_series_master("rG")])

    grouping = report["netconvert_signal_grouping"]
    master = _master_command(calls)
    node_file = tmp_path / "build" / master[master.index("--node-files") + 1]
    # Reference, check and master, then the same three again with crossing signal 15 demoted, then the join run.
    assert len(calls) == 7 and grouping["master_rebuild_count"] == 1
    assert [row["series_trap_count"] for row in grouping["master_rounds"]] == [1, 0]
    assert _node_rows(node_file)[-1] == ("15", "priority", None)
    assert grouping["stop_line_centres"]["series_demoted_signal_node_count"] == 1


def test_signal_node_file_check_finds_rows_that_did_not_take_effect_and_crossing_changes(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _signal_node_file_master_check

    node_file = tmp_path / "groups.nod.xml"
    node_file.write_text('<nodes><node id="1" type="traffic_light" tl="SL_1"/><node id="12" type="priority"/>'
                         '<node id="13" type="priority"/><node id="14" type="traffic_light" tl="SL_14"/></nodes>',
                         encoding="utf-8")
    net = tmp_path / "master.net.xml"
    net.write_text(
        '<net><edge id=":1_c0" function="crossing" crossingEdges="a"/><edge id=":12_c0" function="crossing" '
        'crossingEdges="b"/><edge id="a" from="12" to="1"/><edge id="b" from="13" to="12"/>'
        '<edge id="c" from="9" to="14"/><tlLogic id="SL_1" type="static" programID="0" offset="0">'
        '<phase duration="42" state="Gr"/><phase duration="48" state="rG"/></tlLogic>'
        '<junction id="1" type="traffic_light" intLanes=":1_c0_0"/><junction id="12" type="priority" '
        'intLanes=":12_c0_0"/><junction id="13" type="traffic_light"/><junction id="14" type="priority"/>'
        '<connection from="a" to="x" fromLane="0" toLane="0" tl="SL_1" linkIndex="0"/>'
        '<connection from=":1_w0" to=":1_c0" fromLane="0" toLane="0" tl="SL_1" linkIndex="1"/>'
        '<connection from="b" to="a" fromLane="0" toLane="0" tl="13" linkIndex="0"/></net>', encoding="utf-8")

    check = _signal_node_file_master_check(node_file, net)

    # 13 is still a signal and 14 never got its controller; 12's crossing lost its signal, 1's gained one.
    assert (check["status"], check["node_file_row_count"], check["not_applied_count"]) == ("review_required", 4, 2)
    assert [(row["node"], row["found_type"], row["found_tls"]) for row in check["not_applied"]] == [
        ("13", "traffic_light", []), ("14", "priority", [])]
    assert (check["crossings_unsignalised_at_demoted_nodes"], check["crossings_signalised_at_centres"],
            check["signalised_crossing_count"]) == (1, 1, 1)
    assert (check["centre_cycle_max_s"], check["long_centre_cycles"], check["series_pair_count"]) == (90.0, {}, 0)


def test_signal_node_file_check_maps_joined_rows_to_their_cluster(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _signal_node_file_master_check

    node_file = tmp_path / "groups.nod.xml"
    node_file.write_text('<nodes><node id="1" type="traffic_light" tl="SL_1"/><node id="2" type="traffic_light" '
                         'tl="SL_1"/><node id="12" type="priority"/><join nodes="1 2"/></nodes>', encoding="utf-8")
    net = tmp_path / "master.net.xml"
    net.write_text(
        '<net><edge id="a" from="12" to="cluster_1_2"/><tlLogic id="cluster_1_2" type="static" programID="0" '
        'offset="0"><phase duration="136" state="G"/></tlLogic><junction id="cluster_1_2" type="traffic_light"/>'
        '<junction id="12" type="priority"/><connection from="a" to="x" fromLane="0" toLane="0" tl="cluster_1_2" '
        'linkIndex="0"/></net>', encoding="utf-8")

    check = _signal_node_file_master_check(node_file, net)

    # Both centre rows took effect in the joined junction, whose 136 s program counts as a long centre.
    assert (check["status"], check["join_count"], check["joined_row_count"], check["missing_join_count"]) == (
        "pass", 1, 2, 0)
    assert (check["long_centre_cycles"], check["long_joined_cycles"]) == ({}, {"cluster_1_2": 136.0})
    # A join of plain signals that took no centre is held to the same limit, without counting as a centre.
    node_file.write_text('<nodes><node id="12" type="priority"/><join nodes="1 2"/></nodes>', encoding="utf-8")
    plain = _signal_node_file_master_check(node_file, net)
    assert (plain["long_joined_cycles"], plain["centre_controller_count"]) == ({"cluster_1_2": 136.0}, 0)


def test_signal_node_file_check_finds_long_programs_of_joined_signal_groups(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _signal_node_file_master_check

    node_file = tmp_path / "groups.nod.xml"
    node_file.write_text('<nodes><node id="1" type="traffic_light" tl="joinedS_1_2"/><node id="2" '
                         'type="traffic_light" tl="joinedS_1_2"/></nodes>', encoding="utf-8")
    net = tmp_path / "master.net.xml"
    net.write_text(
        '<net><edge id="a" from="9" to="1"/><tlLogic id="joinedS_1_2" type="static" programID="0" offset="0">'
        '<phase duration="150" state="G"/><phase duration="146" state="r"/></tlLogic>'
        '<junction id="1" type="traffic_light"/><junction id="2" type="traffic_light"/>'
        '<connection from="a" to="x" fromLane="0" toLane="0" tl="joinedS_1_2" linkIndex="0"/></net>',
        encoding="utf-8")

    check = _signal_node_file_master_check(node_file, net)

    # The tls-join group is neither a centre nor a join, and its 296 s program is reported for dissolving.
    assert (check["long_centre_cycles"], check["long_joined_cycles"]) == ({}, {})
    assert check["long_group_cycles"] == {"joinedS_1_2": 296.0}


def test_geometry_clusters_lose_their_crossing_signals_and_split_there(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _without_crossing_signals

    osm = tmp_path / "area.osm.xml"
    # Junctions 1 and 3 on one road with a pedestrian-crossing signal 2 between them; 4 is a junction node beside 1.
    osm.write_text(
        '<osm><node id="1"/><node id="2"><tag k="highway" v="traffic_signals"/><tag k="crossing" '
        'v="traffic_signals"/></node><node id="3"/><node id="4"/><node id="5"/>'
        '<way id="10"><nd ref="1"/><nd ref="2"/><nd ref="3"/><tag k="highway" v="primary"/></way>'
        '<way id="11"><nd ref="1"/><nd ref="4"/><tag k="highway" v="residential"/></way>'
        '<way id="12"><nd ref="5"/><nd ref="6"/><tag k="highway" v="residential"/></way></osm>', encoding="utf-8")

    groups, report = _without_crossing_signals([["1", "2", "3", "4"], ["5", "6"]], osm)

    # 3 is reached from 1 only across the crossing, so it leaves the cluster; the other cluster is untouched.
    assert groups == [["1", "4"], ["5", "6"]]
    assert (report["crossing_signal_node_count"], report["clusters_with_crossing_signals"]) == (1, 1)


def test_narrow_passenger_lanes_are_widened_by_an_edge_patch(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _narrow_passenger_lanes, _write_lane_width_patch

    net = tmp_path / "master.net.xml"
    net.write_text(
        '<net><edge id=":j_0" function="internal"><lane id=":j_0_0" index="0" width="1.0"/></edge>'
        '<edge id="a" from="1" to="2"><lane id="a_0" index="0" width="1.25"/><lane id="a_1" index="1" width="3.0"/>'
        '</edge><edge id="b" from="2" to="3"><lane id="b_0" index="0" width="1.5" allow="pedestrian"/>'
        '<lane id="b_1" index="1"/></edge></net>', encoding="utf-8")

    # The internal lane, the footway and the default-width lane stay as they are.
    narrow = _narrow_passenger_lanes(net, 2.5)
    assert narrow == {"a": [(0, 1.25)]}
    patch = tmp_path / "widths.edg.xml"
    _write_lane_width_patch(patch, narrow)
    assert [(edge.get("id"), [(lane.get("index"), lane.get("width")) for lane in edge])
            for edge in ET.parse(patch).getroot()] == [("a", [("0", "2.5")])]


def _plain_graph(edges: dict[str, tuple[str, str, float]], nodes: dict[str, tuple[float, float]],
                 signals: dict[str, str]):
    """A reference road graph; ``signals`` maps an edge to the signal node whose connection leads into it."""
    from astra_sumo.core.osm_network import _PlainRoadGraph

    incoming, neighbours, pair_length = {}, {}, {}
    for edge_id, (start, end, length) in edges.items():
        incoming.setdefault(end, []).append(edge_id)
        neighbours.setdefault(start, set()).add(end)
        neighbours.setdefault(end, set()).add(start)
        for pair in ((start, end), (end, start)):
            pair_length[pair] = min(length, pair_length.get(pair, length))
    return _PlainRoadGraph(
        {node_id: (x, y, "traffic_light" if node_id in signals.values() else "priority",
                   node_id if node_id in signals.values() else None) for node_id, (x, y) in nodes.items()},
        {edge_id: (start, end, length, True) for edge_id, (start, end, length) in edges.items()},
        incoming, neighbours, pair_length, {edge_id: {node_id} for edge_id, node_id in signals.items()})


def test_stop_line_cluster_that_takes_in_a_side_junction_is_retried_in_parts(monkeypatch) -> None:
    from astra_sumo.core import osm_network
    from astra_sumo.core.osm_network import _stop_line_centres

    # The retry in parts is off by default; this is what it does when switched on.
    monkeypatch.setattr(osm_network, "_STOP_LINE_SUB_CLUSTERS", True)

    # A and B are the two carriageways of a junction, 10 m apart, with a stop-line signal 15 m up each of their
    # four arms; K is an unsignalised side junction 25 m beyond B, reached one way from B.
    nodes = {"A": (0, 0), "B": (10, 0), "K": (35, 0)}
    edges = {"ab": ("A", "B", 10.0), "ba": ("B", "A", 10.0), "bk": ("B", "K", 25.0),
             "k1": ("K", "k1x", 100.0), "k1r": ("k1x", "K", 100.0), "k2": ("k2x", "K", 100.0)}
    signals = {}
    for node, arms in (("A", ("n", "s")), ("B", ("n", "s"))):
        for arm in arms:
            stop, far = f"{node}{arm}", f"{node}{arm}x"
            nodes[stop], nodes[far] = (nodes[node][0], 15 if arm == "n" else -15), (nodes[node][0], 200)
            edges.update({f"{far}-{stop}": (far, stop, 185.0), f"{stop}-{node}": (stop, node, 15.0),
                          f"{node}-{stop}": (node, stop, 15.0), f"{stop}-{far}": (stop, far, 185.0)})
            signals[f"{stop}-{node}"] = stop
    for node_id in ("k1x", "k2x"):
        nodes[node_id] = (35, 100)
    graph = _plain_graph(edges, nodes, signals)
    found = _stop_line_centres(graph, source_nodes=set(nodes), crossing_signals=set(), grouped_signals=set(),
                               signal_distance_m=36.0, cluster_distance_m=30.0, slack=0, stub_m=30.0)

    # The 30 m cluster {A, B, K} fails on K's arms and each half alone on the other half; its part {A, B} (the
    # 20 m re-cluster, or the cluster with K peeled off) holds.
    assert found["rejected_cluster_counts"] == {"unsignalised_approach": 1}
    assert [row["nodes"] for row in found["centres"]] == [["A", "B"]]
    assert found["demoted_signal_nodes"] == ["An", "As", "Bn", "Bs"]


def test_multimodal_master_falls_back_to_netconvert_joining_when_the_reference_build_fails(tmp_path: Path) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(_SIGNAL_GROUP_OSM, encoding="utf-8")
    calls: list[list[str]] = []
    report = build_osm_network(bbox="13.6000,50.9800,13.9000,51.1500", prefix="demo", output_dir=tmp_path / "build",
                               source_osm_path=source, allowed_highways={"primary", "cycleway"},
                               netconvert_profile="multimodal", multimodal_modes=["bicycle"],
                               command_runner=_signal_reference_runner(calls, None))

    command = calls[-1]
    assert report["status"] == "pass"
    assert report["netconvert_signal_grouping"]["status"] == "blocked"
    assert report["netconvert_signal_grouping"]["reason"] == "vehicle_signal_reference_build_failed"
    assert command[command.index("--tls.join-dist") - 1:command.index("--tls.join-dist") + 2] == [
        "--tls.join", "--tls.join-dist", "35"]
    assert "--node-files" not in command
    assert any("signal reference build failed" in warning for warning in report["warnings"])


def test_multimodal_signal_grouping_without_vehicle_roads_is_no_effect(tmp_path: Path) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(_SIGNAL_GROUP_OSM, encoding="utf-8")
    calls: list[list[str]] = []
    report = build_osm_network(bbox="13.6000,50.9800,13.9000,51.1500", prefix="demo", output_dir=tmp_path / "build",
                               source_osm_path=source, allowed_highways={"cycleway"},
                               netconvert_profile="multimodal", multimodal_modes=["bicycle"],
                               command_runner=_signal_reference_runner(calls, "<nodes/>"))

    assert len(calls) == 1 and "--tls.join" not in calls[0]
    assert report["netconvert_signal_grouping"]["status"] == "no_effect"
    assert report["netconvert_signal_grouping"]["reason"] == "no_vehicle_highways"


@pytest.mark.parametrize(("modes", "expected_modes", "expected_options"), [
    (["pedestrian"], ["pedestrian"], _PEDESTRIAN_LANE_OPTIONS),
    (["bicycle"], ["bicycle"], ["--osm.bike-access"]),
    (None, ["bicycle", "pedestrian"], ["--osm.bike-access", *_PEDESTRIAN_LANE_OPTIONS]),
])
def test_multimodal_profile_adds_only_lane_options_for_the_requested_modes(
    tmp_path: Path, modes, expected_modes, expected_options
) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lat="51.0" lon="13.70"/>
  <node id="2" lat="51.0" lon="13.71"/>
  <way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/><tag k="sidewalk" v="both"/></way>
</osm>""",
        encoding="utf-8",
    )
    calls: list[list[str]] = []
    common = {"bbox": "13.6000,50.9800,13.9000,51.1500", "prefix": "demo", "source_osm_path": source,
              "allowed_highways": {"primary"}, "command_runner": _signal_reference_runner(calls, "<nodes/>")}
    build_osm_network(output_dir=tmp_path / "vehicle", **common)
    report = build_osm_network(output_dir=tmp_path / "multimodal", netconvert_profile="multimodal",
                               multimodal_modes=modes, **common)

    vehicle_command, reference_command, command = calls
    assert report["status"] == "pass"
    assert report["netconvert_profile"] == "multimodal"
    assert report["netconvert_profile_options"] == expected_options
    assert report["netconvert_multimodal_modes"] == expected_modes
    manifest = json.loads(Path(report["build_manifest_file"]).read_text(encoding="utf-8"))
    assert manifest["netconvert"]["multimodal_modes"] == expected_modes
    # Only the lane options differ from vehicle_core, and the signal groups come from the vehicle-road reference
    # build (no joined signal here, so no node file): turnarounds only at dead ends, no type maps.
    tls_join = ["--tls.join", "--tls.join-dist", "35"]
    assert [option for option in command if option not in expected_options] == [
        option for option in vehicle_command if option not in tls_join]
    assert "--plain-output-prefix" in reference_command and reference_command[-3:] == tls_join
    assert report["netconvert_signal_grouping"]["status"] == "no_effect"
    assert report["netconvert_signal_grouping"]["reason"] == "no_joined_vehicle_signals"
    assert not [option for option in report["netconvert_profile_options"]
                if option.startswith(("--tls.", "--sidewalks.guess"))]
    assert "--no-turnarounds.except-deadend" in command
    assert "--type-files" not in command
    assert "--osm.turn-lanes" not in command


@pytest.mark.parametrize(("profile", "modes", "error"), [
    ("multimodal", [], "needs bicycle, pedestrian or both"),
    ("multimodal", ["bus"], "unsupported multimodal_modes: bus"),
    ("vehicle_core", ["pedestrian"], "only used by netconvert_profile='multimodal'"),
])
def test_multimodal_modes_are_validated_before_netconvert(tmp_path: Path, profile, modes, error) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text('<osm version="0.6"/>', encoding="utf-8")
    calls: list[list[str]] = []
    report = build_osm_network(bbox="13.6000,50.9800,13.9000,51.1500", output_dir=tmp_path / "build",
                               source_osm_path=source, netconvert_profile=profile, multimodal_modes=modes,
                               command_runner=lambda command, **_kwargs: calls.append(command))
    assert report["status"] == "fail"
    assert error in report["error"]
    assert calls == []


@pytest.mark.parametrize("layout", ["data/typemap", "share/sumo/data/typemap"])
def test_visual_profile_warns_when_configured_type_maps_differ_from_binary(tmp_path, layout):
    from astra_sumo.core import osm_network
    configured = tmp_path / "configured"
    adjacent = tmp_path / "binary" / layout
    adjacent.mkdir(parents=True)
    chosen = configured / "data/typemap"
    chosen.mkdir(parents=True)
    for name in osm_network.REFERENCE_VISUAL_SUMO_TYPEMAPS:
        (chosen / name).write_text("<types/>", encoding="utf-8")
    options, warnings = osm_network._reference_visual_type_options(tmp_path, tmp_path, "different",
        explicit_sumo_home=configured, netconvert_binary=str(tmp_path / "binary/bin/netconvert"))
    assert options[0] == "--type-files" and len(warnings) == 1
    assert "differ from the selected binary" in warnings[0]


def test_build_osm_network_passes_explicit_left_hand_traffic_to_netconvert(
    tmp_path: Path,
) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lat="-33.85" lon="151.20"/>
  <node id="2" lat="-33.84" lon="151.21"/>
  <way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/></way>
</osm>""",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_runner(
        command: list[str],
        *,
        cwd: Path | None = None,
        timeout_seconds: float = 60.0,
    ) -> CommandResult:
        calls.append(command)
        assert cwd is not None
        output = cwd / command[command.index("--output-file") + 1]
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("<net/>", encoding="utf-8")
        return CommandResult(
            command=command,
            cwd=str(cwd),
            status="pass",
            returncode=0,
        )

    report = build_osm_network(
        bbox="151.19,-33.86,151.22,-33.83",
        output_dir=tmp_path / "build",
        source_osm_path=source,
        allowed_highways={"primary"},
        traffic_side="left",
        command_runner=fake_runner,
    )

    assert report["status"] == "pass"
    assert report["traffic_side"] == "left"
    assert "--lefthand" in calls[0]


def test_build_osm_network_rejects_tum_named_netconvert_profile(tmp_path: Path) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(
        """<osm version="0.6">
  <node id="1" lat="51.0" lon="13.70"/>
  <node id="2" lat="51.0" lon="13.71"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/>
    <tag k="highway" v="primary"/>
  </way>
</osm>""",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    report = build_osm_network(
        bbox="13.6000,50.9800,13.9000,51.1500",
        output_dir=tmp_path / "build",
        prefix="demo",
        source_osm_path=source,
        allowed_highways={"primary"},
        netconvert_profile="tum_like_visual_detail",
        command_runner=lambda command, **_kwargs: calls.append(command),
    )

    assert report["status"] == "fail"
    assert report["claim_status"] == "construction-invalid"
    assert report["error"] == "unsupported netconvert_profile: tum_like_visual_detail"
    assert calls == []


def test_build_osm_network_uses_robust_downloader_when_no_source_osm(tmp_path: Path) -> None:
    calls: list[str] = []

    def fake_download(query: str, *, url: str, user_agent: str, timeout_seconds: float) -> bytes:
        calls.append(query)
        node_id = len(calls)
        return f"""<osm version="0.6">
  <node id="{node_id}" lat="51.0" lon="13.70"/>
  <node id="{node_id + 100}" lat="51.0" lon="13.71"/>
  <way id="{node_id + 200}">
    <nd ref="{node_id}"/><nd ref="{node_id + 100}"/>
    <tag k="highway" v="primary"/>
  </way>
</osm>""".encode("utf-8")

    def fake_runner(command: list[str], *, cwd: Path | None = None, timeout_seconds: float = 60.0):
        output = Path(command[command.index("--output-file") + 1])
        assert cwd is not None
        (cwd / output).parent.mkdir(parents=True, exist_ok=True)
        (cwd / output).write_text("<net/>", encoding="utf-8")
        return CommandResult(command=command, cwd=str(cwd), status="pass", returncode=0)

    report = build_osm_network(
        bbox="13.0,50.0,14.0,51.0",
        output_dir=tmp_path / "build",
        prefix="robust",
        allowed_highways={"primary"},
        max_tile_area_km2=1000.0,
        command_runner=fake_runner,
        download_func=fake_download,
    )

    assert report["status"] == "pass"
    assert report["overpass"]["tile_count"] == len(calls)
    assert report["overpass"]["tile_count"] > 1
    assert Path(report["source_osm_file"]).is_file()


def test_sumo_osm_build_network_reports_invalid_bbox_as_construction_invalid(tmp_path: Path) -> None:
    report = sumo_osm_build_network(
        bbox="13.9,51.0,13.6,51.1",
        output_dir=str(tmp_path),
        source_osm_path=str(tmp_path / "missing.osm.xml"),
    )

    assert report["status"] == "fail"
    assert report["claim_status"] == "construction-invalid"
    assert "bbox west must be smaller than east" in report["error"]


def test_cluster_tls_candidates_uses_transitive_distance_components() -> None:
    rows = [
        {"tls_id": "a", "lat": "51.0000000", "lon": "13.7000000", "incoming_road_names": "Main"},
        {"tls_id": "b", "lat": "51.0001000", "lon": "13.7000000", "incoming_road_names": "Main"},
        {"tls_id": "c", "lat": "51.0002000", "lon": "13.7000000", "incoming_road_names": "Main"},
        {"tls_id": "d", "lat": "51.0100000", "lon": "13.7100000", "incoming_road_names": "Far"},
    ]

    clusters = cluster_tls_candidates(rows, radius_m=15.0)

    assert sorted(cluster["tls_ids"] for cluster in clusters) == ["a;b;c", "d"]


def test_google_maps_baseline_fields_record_temporal_scope() -> None:
    current = google_maps_baseline_fields("current", None)
    historical = google_maps_baseline_fields("historical", "2020-05")
    unspecified = google_maps_baseline_fields("unspecified", None)

    assert current["google_maps_baseline_source"] == "Google Maps"
    assert current["google_maps_temporal_scope"] == "current"
    assert current["google_maps_requires_time_confirmation"] == "no"
    assert historical["google_maps_temporal_scope"] == "historical"
    assert historical["google_maps_target_date"] == "2020-05"
    assert historical["google_maps_requires_time_confirmation"] == "no"
    assert unspecified["google_maps_requires_time_confirmation"] == "yes"


def test_regional_map_fields_use_amap_for_mainland_china_coordinate() -> None:
    fields = regional_map_fields(39.959984, 116.315469, label="BIT Zhongguancun TLS")

    assert fields["regional_map_provider"] == "Amap/Gaode"
    assert fields["regional_map_coordinate_system"] == "GCJ-02"
    assert "uri.amap.com/marker" in fields["regional_map_url"]
    assert "BIT+Zhongguancun+TLS" in fields["regional_map_url"]
    assert "WGS84" in fields["regional_map_note"]


def test_build_tls_multisource_review_uses_amap_for_mainland_china_rows() -> None:
    rows = build_tls_multisource_review(
        [
            {
                "tls_id": "BIT-TLS-1",
                "lat": "39.9599840",
                "lon": "116.3154690",
                "connection_count": 8,
                "nearest_osm_signal_id": "",
                "nearest_osm_signal_distance_m": "",
                "has_osm_signal_within_35m": "no",
                "incoming_road_names": "Zhongguancun South Street",
                "outgoing_road_names": "Campus Road",
            }
        ]
    )

    assert rows[0]["regional_map_provider"] == "Amap/Gaode"
    assert rows[0]["regional_map_audit_status"] == "needs_amap_review"
    assert "uri.amap.com/marker" in rows[0]["regional_map_url"]
    assert rows[0]["google_maps_url"].startswith("https://www.google.com/maps/search/")


def test_build_tls_multisource_review_keeps_human_review_boundary() -> None:
    rows = build_tls_multisource_review(
        [
            {
                "tls_id": "J1",
                "lat": "51.0505920",
                "lon": "13.7339600",
                "connection_count": 12,
                "nearest_osm_signal_id": "osm-100",
                "nearest_osm_signal_distance_m": "8.5",
                "has_osm_signal_within_35m": "yes",
                "incoming_road_names": "Main Street",
                "outgoing_road_names": "Bridge Street",
                "google_maps_url": "https://www.google.com/maps/search/?api=1&query=51.050592,13.733960",
            },
            {
                "tls_id": "J2",
                "lat": "51.0600000",
                "lon": "13.7400000",
                "connection_count": 4,
                "nearest_osm_signal_id": "",
                "nearest_osm_signal_distance_m": "",
                "has_osm_signal_within_35m": "no",
                "incoming_road_names": "Side Road",
                "outgoing_road_names": "",
                "google_maps_url": "https://www.google.com/maps/search/?api=1&query=51.060000,13.740000",
            },
        ],
        official_inventory={"J1": {"status": "confirmed", "source_id": "agency-42", "note": "official inventory row"}},
        signal_plans={"J1": {"status": "available", "source_id": "plan-7", "note": "timing plan exists"}},
        field_evidence={"J1": {"status": "photo_confirmed", "source_id": "photo-3", "note": "field photo manifest"}},
    )

    confirmed = rows[0]
    assert confirmed["tls_id"] == "J1"
    assert confirmed["official_inventory_status"] == "confirmed"
    assert confirmed["official_inventory_id"] == "agency-42"
    assert confirmed["signal_plan_status"] == "available"
    assert confirmed["field_evidence_status"] == "photo_confirmed"
    assert confirmed["mapillary_url"].startswith("https://www.mapillary.com/app/")
    assert confirmed["kartaview_url"].startswith("https://kartaview.org/map/@51.050592,13.733960")
    assert confirmed["evidence_level"] == "authoritative"
    assert confirmed["review_status"] == "needs_manual_review"
    assert confirmed["claim_status"] == "diagnostic-demo"

    guessed = rows[1]
    assert guessed["tls_id"] == "J2"
    assert guessed["evidence_level"] == "sumo-guess-only"
    assert guessed["review_status"] == "needs_manual_review"
    assert guessed["claim_status"] == "diagnostic-demo"


def test_net_xy_to_latlon_falls_back_when_sumolib_reports_missing_pyproj() -> None:
    from astra_sumo.core.osm_network import _net_xy_to_latlon

    class FakeNet:
        _location = {"projParameter": "+proj=utm +zone=33 +ellps=WGS84 +datum=WGS84 +units=m +no_defs"}

        def convertXY2LonLat(self, _x: float, _y: float) -> tuple[float, float]:
            raise RuntimeError("Network does not provide geo-projection or pyproj not installed.")

        def getLocationOffset(self) -> tuple[float, float]:
            return (0.0, 0.0)

    lat, lon = _net_xy_to_latlon(FakeNet(), 391000.0, 5655000.0)

    assert 50.0 < lat < 52.0
    assert 12.0 < lon < 15.0


def test_cluster_tls_candidates_carries_google_maps_temporal_baseline() -> None:
    rows = [
        {"tls_id": "a", "lat": "51.0000000", "lon": "13.7000000", "incoming_road_names": "Main"},
        {"tls_id": "b", "lat": "51.0001000", "lon": "13.7000000", "incoming_road_names": "Main"},
    ]

    clusters = cluster_tls_candidates(
        rows,
        radius_m=15.0,
        google_maps_temporal_scope="historical",
        google_maps_target_date="2020-05",
    )

    assert clusters[0]["google_maps_baseline_source"] == "Google Maps"
    assert clusters[0]["google_maps_temporal_scope"] == "historical"
    assert clusters[0]["google_maps_target_date"] == "2020-05"
    assert clusters[0]["google_maps_requires_time_confirmation"] == "no"


def test_build_routeability_probe_uses_user_supplied_road_queries(tmp_path: Path) -> None:
    net_file = tmp_path / "network.net.xml"
    net_file.write_text(
        """<net>
  <edge id="pre" from="n0" to="n1">
    <lane id="pre_0" allow="passenger" speed="13.9" length="10.0"/>
    <param key="name" value="Approach Road"/>
  </edge>
  <edge id="main" from="n1" to="n2">
    <lane id="main_0" allow="passenger" speed="13.9" length="10.0"/>
    <param key="name" value="Main Road"/>
  </edge>
  <edge id="post" from="n2" to="n3">
    <lane id="post_0" allow="passenger" speed="13.9" length="10.0"/>
    <param key="name" value="Exit Road"/>
  </edge>
  <connection from="pre" to="main"/>
  <connection from="main" to="post"/>
</net>""",
        encoding="utf-8",
    )

    report = build_routeability_probe(
        net_file=net_file,
        output_dir=tmp_path / "probe",
        prefix="demo_probe",
        key_edge_queries=[{"label": "main_road", "role": "arterial", "search_terms": ["Main Road"]}],
    )

    route_root = ET.parse(report["route_file"]).getroot()
    cfg_root = ET.parse(report["sumocfg_file"]).getroot()
    key_rows = Path(report["key_edges_file"]).read_text(encoding="utf-8")

    assert report["status"] == "pass"
    assert route_root.find("route").attrib["edges"] == "pre main post"
    assert cfg_root.find("input/net-file").attrib["value"] == "../network.net.xml"
    assert "main_road,arterial,n1,n2,main" in key_rows


def test_all_permissions_agree_for_route_generation_and_passenger_components(tmp_path: Path) -> None:
    net_file = tmp_path / "permissions.net.xml"
    net_file.write_text('''<net>
      <edge id="pre" from="n0" to="n1"><lane id="pre_0" allow="all"/></edge>
      <edge id="main" from="n1" to="n2" name="Main Road"><lane id="main_0" allow="all"/></edge>
      <edge id="post" from="n2" to="n3"><lane id="post_0" allow="all"/></edge>
      <edge id="closed" from="x" to="y"><lane id="closed_0" disallow="all"/></edge>
      <connection from="pre" to="main"/><connection from="main" to="post"/>
    </net>''', encoding="utf-8")
    report = build_routeability_probe(net_file=net_file, output_dir=tmp_path / "probe",
        key_edge_queries=[{"label": "main", "role": "arterial", "search_terms": ["Main Road"]}])
    assert report["status"] == "pass"
    assert ET.parse(report["route_file"]).find("route").get("edges") == "pre main post"
    connectivity = summarize_passenger_connectivity(net_file=net_file)
    assert connectivity["passenger_edge_count"] == 3
    assert connectivity["passenger_component_count"] == 1


def test_summarize_passenger_connectivity_passes_single_component(tmp_path: Path) -> None:
    net_file = tmp_path / "connected.net.xml"
    net_file.write_text(
        """<net>
  <edge id="a" from="n0" to="n1">
    <lane id="a_0" allow="passenger" speed="13.9" length="10.0"/>
  </edge>
  <edge id="b" from="n1" to="n2">
    <lane id="b_0" allow="passenger" speed="13.9" length="10.0"/>
  </edge>
  <connection from="a" to="b"/>
</net>""",
        encoding="utf-8",
    )

    report = summarize_passenger_connectivity(net_file)

    assert report["status"] == "pass"
    assert report["claim_status"] == "diagnostic-demo"
    assert report["connectivity_status"] == "pass"
    assert report["passenger_edge_count"] == 2
    assert report["passenger_component_count"] == 1
    assert report["largest_component_edge_count"] == 2
    assert report["small_component_count"] == 0
    assert report["isolated_passenger_edge_count"] == 0


def test_summarize_passenger_connectivity_fails_disconnected_components(tmp_path: Path) -> None:
    net_file = tmp_path / "disconnected.net.xml"
    net_file.write_text(
        """<net>
  <edge id="a" from="n0" to="n1">
    <lane id="a_0" allow="passenger" speed="13.9" length="10.0"/>
  </edge>
  <edge id="b" from="n2" to="n3">
    <lane id="b_0" allow="passenger" speed="13.9" length="10.0"/>
  </edge>
</net>""",
        encoding="utf-8",
    )

    report = summarize_passenger_connectivity(net_file)

    assert report["status"] == "fail"
    assert report["claim_status"] == "construction-invalid"
    assert report["connectivity_status"] == "fail"
    assert report["passenger_edge_count"] == 2
    assert report["passenger_component_count"] == 2
    assert report["largest_component_edge_count"] == 1
    assert report["small_component_count"] == 2
    assert report["isolated_passenger_edge_count"] == 2
    assert "passenger network has 2 disconnected components" in report["warnings"]


def test_dead_lane_repairs_restore_a_lane_the_signalised_node_lost_from_the_vehicle_reference(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _dead_lane_repairs, _write_turn_patch

    # Approach "in": bike lane 0 and car lanes 1-3. The master connects lanes 1, 2 straight and only lane 3 left;
    # the vehicle reference (car lanes 0-2) sends lanes 1 and 2 left, so master lane 2 gets "left" lane 0 back.
    net = tmp_path / "master.net.xml"
    net.write_text("""<net>
  <edge id="in" from="a" to="c"><lane id="in_0" index="0" allow="bicycle" length="50"/>
    <lane id="in_1" index="1" allow="passenger" length="50"/><lane id="in_2" index="2" allow="passenger" length="50"/>
    <lane id="in_3" index="3" allow="passenger" length="50"/></edge>
  <edge id="ahead" from="c" to="b"><lane id="ahead_0" index="0" allow="bicycle" length="50"/>
    <lane id="ahead_1" index="1" allow="passenger" length="50"/></edge>
  <edge id="left" from="c" to="d"><lane id="left_0" index="0" allow="passenger" length="50"/>
    <lane id="left_1" index="1" allow="passenger" length="50"/></edge>
  <edge id="other" from="e" to="x"><lane id="other_0" index="0" allow="passenger" length="50"/>
    <lane id="other_1" index="1" allow="passenger" length="50"/></edge>
  <connection from="in" to="ahead" fromLane="0" toLane="0"/>
  <connection from="in" to="ahead" fromLane="1" toLane="1"/>
  <connection from="in" to="left" fromLane="3" toLane="0"/>
  <connection from="other" to="left" fromLane="0" toLane="0"/>
</net>""", encoding="utf-8")
    node_file = tmp_path / "groups.nod.xml"
    node_file.write_text('<nodes><node id="c" type="traffic_light" tl="SL_c"/><node id="x" type="priority"/></nodes>',
                         encoding="utf-8")
    (tmp_path / "vehicle_reference.edg.xml").write_text(
        '<edges><edge id="in" numLanes="3"/><edge id="ahead" numLanes="1"/><edge id="left" numLanes="2"/>'
        '<edge id="other" numLanes="2"/></edges>', encoding="utf-8")
    (tmp_path / "vehicle_reference.con.xml").write_text(
        '<connections><connection from="in" to="ahead" fromLane="0" toLane="0"/>'
        '<connection from="in" to="left" fromLane="1" toLane="0"/><connection from="in" to="left" fromLane="2" toLane="1"/>'
        '<connection from="other" to="left" fromLane="1" toLane="1"/></connections>', encoding="utf-8")

    found = _dead_lane_repairs(net, node_file)

    # "other" also has a dead lane, but its junction is not one the node file signalised.
    assert (found["status"], found["edge_count"], found["dead_lane_count"]) == ("measured", 1, 1)
    assert found["edges"] == [{"edge": "in", "junction": "c", "dead_lanes": [2], "targets": ["left"]}]
    assert found["connections"] == {"in": [(0, "ahead", 0), (1, "ahead", 1), (2, "left", 0), (3, "left", 1)]}

    patch = tmp_path / "turns.con.xml"
    _write_turn_patch(patch, {"cluster_c": [{"restriction": "9", "from": "in", "to": "ahead"},
                                            {"restriction": "9", "from": "elsewhere", "to": "left"}]}, found["connections"])
    text = patch.read_text(encoding="utf-8")
    # An edge with stated connections leaves a banned turn out; other edges keep their delete row.
    # The banned turn is left out of the stated rows; no row deletes anything (a delete does not hold at a join).
    assert 'from="in" to="ahead"' not in text and "<delete" not in text
    assert '<connection from="in" to="left" fromLane="2" toLane="0"' in text

    # A different vehicle lane count than the reference: the edge is left alone and reported.
    (tmp_path / "vehicle_reference.edg.xml").write_text(
        '<edges><edge id="in" numLanes="2"/><edge id="ahead" numLanes="1"/><edge id="left" numLanes="2"/></edges>',
        encoding="utf-8")
    skipped = _dead_lane_repairs(net, node_file)
    assert skipped["status"] == "no_effect" and skipped["connections"] == {}
    assert skipped["unmatched_edges"][0]["reason"] == "vehicle_lane_count_differs_from_reference"


def test_finish_master_on_plain_compiles_with_absolute_paths_and_replaces_the_master(tmp_path: Path, monkeypatch) -> None:
    from astra_sumo.core.osm_network import _finish_master_on_plain

    monkeypatch.chdir(tmp_path)
    logs = Path("build/logs")
    logs.mkdir(parents=True)
    net = Path("build/master.net.xml")
    net.write_text("<net import='1'/>", encoding="utf-8")
    for suffix, text in ((".nod.xml", "<nodes/>"), (".edg.xml", "<edges/>"), (".tll.xml", "<tlLogics/>"),
                         (".con.xml", "\n".join(('<connections>',
                                                 '    <connection from="in" to="out" fromLane="0" toLane="0"/>',
                                                 '    <connection from="in" to="ahead" fromLane="0" toLane="0"/>',
                                                 '</connections>', "")))):
        (logs / f"demo_plain{suffix}").write_text(text, encoding="utf-8")
    widths = logs / "widths.edg.xml"
    widths.write_text("<edges/>", encoding="utf-8")
    commands = []

    def netconvert(command, *, cwd, timeout_seconds):
        commands.append((command, cwd))
        Path(command[command.index("--output-file") + 1]).write_text("<net compiled='1'/>", encoding="utf-8")
        return {"returncode": 0}

    report = _finish_master_on_plain(
        net_file=net, plain_prefix=logs / "demo_plain", edited_connections=logs / "demo_finished.con.xml",
        staged_net=logs / "demo_finished.net.xml", turns=[("in", "out")], netconvert_binary="netconvert",
        options=["--walkingareas"], edge_patches=[widths], cwd=tmp_path / "build", command_runner=netconvert)

    command, cwd = commands[0]
    # The build runs netconvert in its own folder, so every path is absolute; the signal programs are not loaded.
    paths = [command[command.index(option) + 1] for option in ("--node-files", "--connection-files", "--output-file")]
    assert all(Path(path).is_absolute() for path in paths) and cwd == tmp_path / "build"
    assert command[command.index("--edge-files") + 1].split(",")[1] == str(widths.resolve()) and "--tllogic-files" not in command
    assert (report["status"], report["removed_row_count"]) == ("pass", 1)
    assert 'to="out"' not in (logs / "demo_finished.con.xml").read_text(encoding="utf-8")
    assert net.read_text(encoding="utf-8") == "<net compiled='1'/>" and not (logs / "demo_finished.net.xml").exists()
    # A compile that fails leaves the import master where it was.
    net.write_text("<net import='2'/>", encoding="utf-8")
    failed = _finish_master_on_plain(
        net_file=net, plain_prefix=logs / "demo_plain", edited_connections=logs / "again.con.xml",
        staged_net=logs / "again.net.xml", turns=[], netconvert_binary="netconvert", options=[],
        command_runner=lambda command, **_: {"returncode": 1, "stderr": "Error: No nodes loaded."})
    assert (failed["status"], failed["reason"]) == ("blocked", "netconvert_did_not_write_the_net")
    assert net.read_text(encoding="utf-8") == "<net import='2'/>"


def _settle_two_joins(tmp_path: Path, monkeypatch, *, changes_after_finish: list, with_finish: bool = True):
    """Settle a master whose first join round finds A+B (opens one forbidden turn) and C+D (loses a mandatory turn)."""
    from astra_sumo.core import osm_network, split_junctions

    net_file = tmp_path / "master.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    node_file = tmp_path / "groups.nod.xml"
    node_file.write_text("<nodes/>", encoding="utf-8")
    turn_patch = tmp_path / "turns.con.xml"
    osm_network._write_turn_patch(turn_patch, {})
    opened = {"id": "7", "restriction": "no_left_turn", "status": "newly_allowed", "group": ["A", "B"],
              "links": [["in", "out"]]}
    lost = {"id": "8", "restriction": "only_straight_on", "status": "mandatory_turn_lost", "group": ["C", "D"], "links": []}
    finished: list[list[tuple[str, str]]] = []
    monkeypatch.setattr(osm_network, "_JOIN_ROUNDS", 1)
    monkeypatch.setattr(osm_network, "_signal_node_file_master_check", lambda *_: {
        "status": "pass", "not_applied_count": 0, "series_traps": [], "long_centre_cycles": {}, "long_joined_cycles": {}})
    monkeypatch.setattr(osm_network, "_narrow_passenger_lanes", lambda *_: {})
    monkeypatch.setattr(osm_network, "_dead_lane_repairs", lambda *_: {"status": "no_effect", "connections": {}})
    monkeypatch.setattr(split_junctions, "read_net", lambda *_: split_junctions.NetView())
    monkeypatch.setattr(split_junctions, "osm_turn_restrictions", lambda *_: [])
    monkeypatch.setattr(split_junctions, "split_junction_groups", lambda *_, **__: {
        "edge_m": 1.0, "controller_edge_m": 7.5, "span_m": 30.0, "linker_edge_count": 2,
        "controller_linker_edge_count": 0, "skipped": [], "groups": [{"nodes": ["A", "B"]}, {"nodes": ["C", "D"]}]})
    # Before the master is finished the check sees both changes; afterwards what the test names.
    monkeypatch.setattr(split_junctions, "restriction_changes",
                        lambda *_: changes_after_finish if finished else [opened, lost])
    joins_seen, builds = [], []

    def regroup(**fallbacks):
        joins_seen.append([list(nodes) for nodes in fallbacks["joins"]])
        return {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64}

    def rebuild():
        builds.append(turn_patch.read_text(encoding="utf-8"))
        return {"status": "pass"}

    def finish(turns):
        finished.append(turns)
        return {"status": "pass"}

    grouping, result = osm_network._settle_master_signals(
        {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64}, {"status": "pass"},
        net_file=net_file, osm_file=tmp_path / "area.osm.xml", regroup=regroup, rebuild=rebuild,
        lane_width_patch=tmp_path / "widths.edg.xml", turn_patch=turn_patch, finish=finish if with_finish else None)
    return grouping, result, joins_seen, builds, finished


def test_settle_master_signals_keeps_a_join_and_leaves_its_forbidden_turn_to_the_finish(tmp_path: Path, monkeypatch) -> None:
    grouping, result, joins_seen, builds, finished = _settle_two_joins(tmp_path, monkeypatch, changes_after_finish=[])

    joining = grouping["split_junction_joins"]
    assert result["status"] == "pass"
    # The first rebuild joins both groups; the second drops C+D. No rebuild deletes a turn: the finish gets it.
    assert joins_seen == [[["A", "B"], ["C", "D"]], [["A", "B"]]]
    assert all("<delete" not in text for text in builds) and finished == [[("in", "out")]]
    assert (joining["join_count"], joining["dropped_joins"], joining["deleted_turn_count"]) == (1, ["cluster_C_D"], 1)
    assert joining["deleted_turns"] == {"cluster_A_B": [{"restriction": "7", "from": "in", "to": "out"}]}
    assert joining["restriction_change_count"] == 2
    assert grouping["plain_finish"]["remaining_restriction_change_count"] == 0
    assert grouping["master_check"]["checked_net"] == "plain_compile"


def test_settle_master_signals_reports_a_restriction_the_finished_master_still_breaks(tmp_path: Path, monkeypatch) -> None:
    left = {"id": "7", "restriction": "no_left_turn", "status": "newly_allowed", "group": ["A", "B"], "links": [["in", "out"]]}
    grouping, result, _, _, _ = _settle_two_joins(tmp_path, monkeypatch, changes_after_finish=[left])

    assert result["status"] == "pass"
    assert grouping["plain_finish"]["remaining_restriction_change_count"] == 1
    assert grouping["plain_finish"]["remaining_restriction_changes"][0]["id"] == "7"


def test_settle_master_signals_drops_a_join_that_changes_a_restriction_when_nothing_finishes_the_master(
    tmp_path: Path, monkeypatch,
) -> None:
    grouping, _, joins_seen, _, finished = _settle_two_joins(tmp_path, monkeypatch, changes_after_finish=[], with_finish=False)

    joining = grouping["split_junction_joins"]
    assert joins_seen == [[["A", "B"], ["C", "D"]], []] and finished == []
    assert (joining["join_count"], joining["dropped_joins"], joining["deleted_turn_count"]) == (
        0, ["cluster_A_B", "cluster_C_D"], 0)
    assert grouping["plain_finish"] == {"status": "not_applicable"}


def test_settle_master_signals_fails_the_build_when_the_finish_cannot_take_the_forbidden_turn_out(
    tmp_path: Path, monkeypatch,
) -> None:
    from astra_sumo.core import osm_network

    original = osm_network._settle_master_signals

    def failing_finish(signal_grouping, result, **options):
        options["finish"] = lambda turns: {"status": "blocked", "reason": "netconvert_did_not_write_the_net", "returncode": 1}
        return original(signal_grouping, result, **options)

    monkeypatch.setattr(osm_network, "_settle_master_signals", failing_finish)
    grouping, result, _, _, _ = _settle_two_joins(tmp_path, monkeypatch, changes_after_finish=[])

    # The import master still lets cars take the forbidden turn, so it does not pass as the result.
    assert (result["status"], grouping["plain_finish"]["status"]) == ("fail", "blocked")


def test_settle_master_signals_drops_a_join_with_more_links_than_sumo_loads(tmp_path: Path, monkeypatch) -> None:
    from astra_sumo.core import osm_network, split_junctions

    net_file = tmp_path / "master.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    node_file = tmp_path / "groups.nod.xml"
    node_file.write_text("<nodes/>", encoding="utf-8")
    monkeypatch.setattr(osm_network, "_signal_node_file_master_check", lambda *_: {
        "status": "pass", "not_applied_count": 0, "series_traps": [], "long_centre_cycles": {}, "long_joined_cycles": {}})
    # The joined junctions as the rebuilt master has them: A+B with 257 links, C+D with 256.
    monkeypatch.setattr(split_junctions, "read_net", lambda *_: split_junctions.NetView(
        link_counts={"cluster_A_B": split_junctions.JUNCTION_LINK_LIMIT + 1, "cluster_C_D": split_junctions.JUNCTION_LINK_LIMIT}))
    monkeypatch.setattr(split_junctions, "osm_turn_restrictions", lambda *_: [])
    monkeypatch.setattr(split_junctions, "restriction_changes", lambda *_: [])
    monkeypatch.setattr(split_junctions, "split_junction_groups", lambda *_, **__: {
        "edge_m": 1.0, "controller_edge_m": 7.5, "span_m": 30.0, "linker_edge_count": 2,
        "controller_linker_edge_count": 0, "skipped": [], "groups": [{"nodes": ["A", "B"]}, {"nodes": ["C", "D"]}]})
    joins_seen: list[list[list[str]]] = []

    def regroup(**fallbacks: Any) -> dict[str, Any]:
        joins_seen.append([list(nodes) for nodes in fallbacks["joins"]])
        return {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64}

    grouping, result = osm_network._settle_master_signals(
        {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64}, {"status": "pass"},
        net_file=net_file, osm_file=tmp_path / "area.osm.xml", regroup=regroup, rebuild=lambda: {"status": "pass"})

    joining = grouping["split_junction_joins"]
    assert (result["status"], joins_seen) == ("pass", [[["A", "B"], ["C", "D"]], [["C", "D"]]])
    assert (joining["join_count"], joining["dropped_joins"], joining["oversized_joins"]) == (
        1, ["cluster_A_B"], {"cluster_A_B": split_junctions.JUNCTION_LINK_LIMIT + 1})


def test_settle_master_signals_joins_the_split_part_of_a_dropped_geometry_cluster(tmp_path: Path, monkeypatch) -> None:
    from astra_sumo.core import osm_network, split_junctions

    net_file = tmp_path / "master.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    node_file = tmp_path / "groups.nod.xml"
    node_file.write_text("<nodes/>", encoding="utf-8")
    monkeypatch.setattr(osm_network, "_signal_node_file_master_check", lambda *_: {
        "status": "pass", "not_applied_count": 0, "series_traps": [], "long_centre_cycles": {}, "long_joined_cycles": {}})
    # The cluster A+B+C makes a junction SUMO does not load; A+B alone is a split junction.
    monkeypatch.setattr(split_junctions, "read_net", lambda *_: split_junctions.NetView(
        link_counts={"cluster_A_B_C": split_junctions.JUNCTION_LINK_LIMIT + 1}))
    monkeypatch.setattr(split_junctions, "osm_turn_restrictions", lambda *_: [])
    monkeypatch.setattr(split_junctions, "restriction_changes", lambda *_: [])
    searches: list[tuple[list[list[str]], set[str]]] = []

    def groups(view: object, **options: Any) -> dict[str, Any]:
        searches.append(([list(nodes) for nodes in options["geometry_groups"]], set(options["excluded"])))
        found = [["A", "B", "C"]] if len(searches) == 1 else [["A", "B", "C"], ["A", "B"]]
        return {"edge_m": 1.0, "controller_edge_m": 7.5, "span_m": 30.0, "linker_edge_count": 1,
                "controller_linker_edge_count": 0, "skipped": [], "groups": [{"nodes": nodes} for nodes in found]}

    monkeypatch.setattr(split_junctions, "split_junction_groups", groups)
    joins_seen: list[list[list[str]]] = []

    def regroup(**fallbacks: Any) -> dict[str, Any]:
        joins_seen.append([list(nodes) for nodes in fallbacks["joins"]])
        return {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64}

    grouping, result = osm_network._settle_master_signals(
        {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64}, {"status": "pass"},
        net_file=net_file, osm_file=tmp_path / "area.osm.xml", regroup=regroup, rebuild=lambda: {"status": "pass"},
        geometry_groups=lambda: {"status": "measured", "distance_m": 10.0, "group_count": 1, "groups": [["A", "B", "C"]]})

    joining = grouping["split_junction_joins"]
    # The second search gets no geometry cluster and no excluded node; the dropped cluster does not come back.
    assert searches == [([["A", "B", "C"]], set()), ([], set())]
    assert (result["status"], joins_seen) == ("pass", [[["A", "B", "C"]], [], [["A", "B"]]])
    assert (joining["join_count"], joining["dropped_joins"], [row["new_join_count"] for row in joining["rounds"]]) == (
        1, ["cluster_A_B_C"], [1, 1])


def test_settle_master_signals_hands_the_geometry_join_groups_to_the_join_round(tmp_path: Path, monkeypatch) -> None:
    from astra_sumo.core import osm_network, split_junctions

    net_file = tmp_path / "master.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    node_file = tmp_path / "groups.nod.xml"
    node_file.write_text("<nodes/>", encoding="utf-8")
    seen: list[list[list[str]]] = []
    monkeypatch.setattr(osm_network, "_signal_node_file_master_check", lambda *_: {
        "status": "pass", "not_applied_count": 0, "series_traps": [], "long_centre_cycles": {}, "long_joined_cycles": {}})
    monkeypatch.setattr(split_junctions, "read_net", lambda *_: split_junctions.NetView())

    def groups(view: object, **options: Any) -> dict[str, Any]:
        seen.append(options["geometry_groups"])
        return {"edge_m": 1.0, "controller_edge_m": 7.5, "span_m": 30.0, "linker_edge_count": 0,
                "controller_linker_edge_count": 0, "geometry_group_count": 1, "geometry_groups_not_in_net": 0,
                "skipped": [], "groups": []}

    monkeypatch.setattr(split_junctions, "split_junction_groups", groups)
    grouping, result = osm_network._settle_master_signals(
        {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64}, {"status": "pass"},
        net_file=net_file, osm_file=tmp_path / "area.osm.xml", regroup=lambda **_: pytest.fail("nothing to regroup"),
        rebuild=lambda: pytest.fail("nothing to rebuild"),
        geometry_groups=lambda: {"status": "measured", "distance_m": 10.0, "group_count": 1, "groups": [["A", "B"]]})

    joining = grouping["split_junction_joins"]
    assert (result["status"], seen) == ("pass", [[["A", "B"]]])
    # The report keeps how the groups were found, not the groups: the node file names every join that was made.
    assert joining["geometry_joins"] == {"status": "measured", "distance_m": 10.0, "group_count": 1}
    assert (joining["geometry_group_count"], joining["status"]) == (1, "no_effect")


@pytest.mark.parametrize(("plain_nodes", "expected"), [
    ('<nodes><node id="1"/><node id="cluster_2_3"/><node id="cluster_6_5_4"/></nodes>', ("measured", [["2", "3"], ["4", "5", "6"]])),
    ('<nodes><node id="1"/></nodes>', ("no_effect", [])),
    (None, ("blocked", [])),
])
def test_geometry_join_groups_come_from_a_junction_join_run_of_the_same_input(
    tmp_path: Path, plain_nodes: str | None, expected: tuple[str, list[list[str]]],
) -> None:
    from astra_sumo.core.osm_network import _geometry_join_groups

    calls: list[list[str]] = []
    found = _geometry_join_groups(
        filtered_osm=tmp_path / "osm" / "area.osm.xml.gz", root=tmp_path, work_dir=tmp_path / "logs" / "groups",
        distance_m=10.0, input_options=["--proj.utm", "--osm.sidewalks"], netconvert_binary="netconvert",
        command_runner=_signal_reference_runner(calls, plain_nodes), timeout_seconds=60.0)

    assert (found["status"], found["groups"]) == expected
    assert calls == [["netconvert", "--osm-files", "osm/area.osm.xml.gz", "--plain-output-prefix",
                      "logs/groups/geometry_joins", "--proj.utm", "--osm.sidewalks", "--no-internal-links",
                      "--junctions.join", "--junctions.join-dist", "10", "--max-join-ids", "100000"]]
    if expected[0] == "blocked":
        assert found["reason"] == "geometry_join_build_failed"


def test_geometry_join_groups_add_the_access_pairs_of_the_unjoined_master(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _geometry_join_groups

    master = tmp_path / "logs" / "demo_plain"
    master.parent.mkdir(parents=True)
    arms = "".join(f'<node id="{node}{arm}" x="{50 + index}" y="50"/>' for index, (node, arm) in enumerate(
        (node, arm) for node in "RS" for arm in "12"))
    Path(f"{master}.nod.xml").write_text(f'<nodes><node id="R" x="0" y="0"/><node id="S" x="6" y="0"/>{arms}</nodes>',
                                         encoding="utf-8")
    Path(f"{master}.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{node}{arm}" from="{node}" to="{node}{arm}" type="highway.{road}"/>'
        for node, road in (("R", "residential"), ("S", "service")) for arm in "12")
        + '<edge id="rs" from="R" to="S" type="highway.service"/></edges>', encoding="utf-8")
    common = {"filtered_osm": tmp_path / "osm" / "area.osm.xml.gz", "root": tmp_path, "work_dir": tmp_path / "logs" / "groups",
              "distance_m": 10.0, "input_options": [], "netconvert_binary": "netconvert", "timeout_seconds": 60.0,
              "command_runner": _signal_reference_runner([], '<nodes><node id="cluster_2_3"/></nodes>')}

    found = _geometry_join_groups(master_plain_prefix=master, access_distance_m=10.0, **common)
    assert (found["groups"], found["group_count"], found["access_pairs"]["pair_count"]) == ([["2", "3"], ["R", "S"]], 1, 1)
    assert "access_pairs" not in _geometry_join_groups(master_plain_prefix=master, access_distance_m=None, **common)
    missing = _geometry_join_groups(master_plain_prefix=tmp_path / "logs" / "none", access_distance_m=10.0, **common)
    assert (missing["groups"], missing["access_pairs"]) == (
        [["2", "3"]], {"status": "blocked", "reason": "master_plain_files_unreadable"})


def test_settle_master_signals_drops_a_join_whose_controller_stays_in_a_series_trap(tmp_path: Path, monkeypatch) -> None:
    from astra_sumo.core import osm_network, split_junctions

    net_file = tmp_path / "master.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    node_file = tmp_path / "groups.nod.xml"
    node_file.write_text("<nodes/>", encoding="utf-8")
    turn_patch = tmp_path / "turns.con.xml"
    osm_network._write_turn_patch(turn_patch, {})
    trap = {"upstream_node": "cluster_A_B", "downstream_node": "9", "upstream_lane": "in_0", "downstream_lane": "mid_0",
            "upstream_tl": "cluster_A_B", "downstream_tl": "joinedS_9_10"}
    joined = []
    # The master with A+B and C+D joined shows the controller of A+B in a trap; later masters show none.
    monkeypatch.setattr(osm_network, "_signal_node_file_master_check", lambda *_: {
        "status": "pass", "not_applied_count": 0, "series_traps": [trap] if joined and len(joined[-1]) == 2 else [],
        "long_centre_cycles": {}, "long_joined_cycles": {}})
    monkeypatch.setattr(osm_network, "_narrow_passenger_lanes", lambda *_: {})
    monkeypatch.setattr(osm_network, "_dead_lane_repairs", lambda *_: {"status": "no_effect", "connections": {}})
    monkeypatch.setattr(split_junctions, "read_net", lambda *_: split_junctions.NetView())
    monkeypatch.setattr(split_junctions, "osm_turn_restrictions", lambda *_: [])
    monkeypatch.setattr(split_junctions, "restriction_changes", lambda *_: [])
    monkeypatch.setattr(osm_network, "_JOIN_ROUNDS", 1)
    monkeypatch.setattr(split_junctions, "split_junction_groups", lambda *_, **__: {
        "edge_m": 1.0, "controller_edge_m": 7.5, "span_m": 30.0, "linker_edge_count": 2,
        "controller_linker_edge_count": 0, "skipped": [], "groups": [{"nodes": ["A", "B"]}, {"nodes": ["C", "D"]}]})
    regroups = []

    def regroup(**fallbacks):
        regroups.append(([list(nodes) for nodes in fallbacks["joins"]], len(fallbacks["series_traps"])))
        # No node of the trap can be demoted while the join stands.
        stuck = ["cluster_A_B", "joinedS_9_10"] if fallbacks["series_traps"] else []
        return {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64,
                "stop_line_centres": {"unresolved_series_trap_controllers": stuck}}

    def rebuild():
        joined.append(regroups[-1][0])
        return {"status": "pass"}

    grouping, _ = osm_network._settle_master_signals(
        {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64}, {"status": "pass"},
        net_file=net_file, osm_file=tmp_path / "area.osm.xml", regroup=regroup, rebuild=rebuild,
        lane_width_patch=tmp_path / "widths.edg.xml", turn_patch=turn_patch)

    joining = grouping["split_junction_joins"]
    # Both joins, then the trap with both joins, then C+D alone without the trap of the join that went.
    assert regroups == [([["A", "B"], ["C", "D"]], 0), ([["A", "B"], ["C", "D"]], 1), ([["C", "D"]], 0)]
    assert joined == [[["A", "B"], ["C", "D"]], [["C", "D"]]]
    assert (joining["join_count"], joining["dropped_joins"], joining["series_trap_joins"]) == (
        1, ["cluster_A_B"], ["cluster_A_B"])


def test_extract_largest_passenger_component_core_writes_keep_and_discard_records(tmp_path: Path) -> None:
    net_file = tmp_path / "raw.net.xml"
    net_file.write_text(
        """<net>
  <edge id="a" from="n0" to="n1">
    <lane id="a_0" allow="passenger" speed="13.9" length="10.0"/>
  </edge>
  <edge id="b" from="n1" to="n2">
    <lane id="b_0" allow="passenger" speed="13.9" length="10.0"/>
  </edge>
  <edge id="c" from="n3" to="n4">
    <lane id="c_0" allow="passenger" speed="13.9" length="10.0"/>
  </edge>
  <connection from="a" to="b"/>
</net>""",
        encoding="utf-8",
    )

    calls = []

    def fake_command_runner(command, **kwargs):
        calls.append((command, kwargs))
        output_file = Path(kwargs["cwd"]) / command[command.index("--output-file") + 1]
        output_file.write_text("<net/>", encoding="utf-8")
        return {"status": "pass", "returncode": 0, "stdout": "Success.", "stderr": "", "error": ""}

    report = extract_largest_passenger_component_core(
        net_file,
        output_dir=tmp_path / "core",
        prefix="demo",
        command_runner=fake_command_runner,
    )

    keep_edges = Path(report["keep_edges_file"]).read_text(encoding="utf-8").splitlines()
    discard_rows = list(csv.DictReader(Path(report["discarded_components_file"]).open(encoding="utf-8")))
    review_payload = json.loads(Path(report["discarded_components_review_file"]).read_text(encoding="utf-8"))

    assert report["status"] == "pass"
    assert report["network_quality"] == "connected-core"
    assert report["raw_passenger_component_count"] == 2
    assert report["core_passenger_edge_count"] == 2
    assert report["discarded_passenger_edge_count"] == 1
    assert keep_edges == ["a", "b"]
    assert discard_rows == [
        {
            "component_rank": "2",
            "component_size": "1",
            "edge_id": "c",
            "discard_reason": "outside_largest_passenger_component",
        }
    ]
    assert review_payload["status"] == "pending_review"
    assert review_payload["component_count"] == 1
    assert review_payload["records"][0]["location_id"] == "disconnected_component_002"
    assert review_payload["records"][0]["decision"] == "pending"
    command = calls[0][0]
    assert command[:2] == ["netconvert", "--sumo-net-file"]
    assert "--keep-edges.input-file" in command
    assert "--keep-edges.postload" in command


def test_extract_largest_passenger_component_core_uses_cwd_relative_paths(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    net_file = Path("raw.net.xml")
    net_file.write_text(
        """<net>
  <edge id="a" from="n0" to="n1"><lane id="a_0" allow="passenger" speed="13.9" length="10.0"/></edge>
  <edge id="b" from="n1" to="n2"><lane id="b_0" allow="passenger" speed="13.9" length="10.0"/></edge>
  <edge id="c" from="n3" to="n4"><lane id="c_0" allow="passenger" speed="13.9" length="10.0"/></edge>
  <connection from="a" to="b"/>
</net>""",
        encoding="utf-8",
    )

    def fake_command_runner(command, **kwargs):
        cwd = Path(kwargs["cwd"])
        keep_path = cwd / command[command.index("--keep-edges.input-file") + 1]
        output_path = cwd / command[command.index("--output-file") + 1]
        assert keep_path.exists()
        output_path.write_text("<net/>", encoding="utf-8")
        return {"status": "pass", "returncode": 0, "stdout": "Success.", "stderr": "", "error": ""}

    report = extract_largest_passenger_component_core(
        net_file,
        output_dir=Path("core"),
        prefix="demo",
        command_runner=fake_command_runner,
    )

    assert report["status"] == "pass"
    assert Path(report["connected_core_file"]).exists()


def test_extract_largest_passenger_component_core_falls_back_without_postload(
    tmp_path: Path,
) -> None:
    net_file = tmp_path / "raw.net.xml"
    net_file.write_text(
        """<net>
  <edge id="a" from="n0" to="n1"><lane id="a_0" allow="passenger" speed="13.9" length="10.0"/></edge>
  <edge id="b" from="n1" to="n2"><lane id="b_0" allow="passenger" speed="13.9" length="10.0"/></edge>
  <edge id="c" from="n3" to="n4"><lane id="c_0" allow="passenger" speed="13.9" length="10.0"/></edge>
  <connection from="a" to="b"/>
</net>""",
        encoding="utf-8",
    )

    calls = []
    timeouts = []

    def fake_command_runner(command, **kwargs):
        calls.append(command)
        timeouts.append(kwargs["timeout_seconds"])
        if "--keep-edges.postload" not in command:
            output_file = Path(kwargs["cwd"]) / command[command.index("--output-file") + 1]
            output_file.write_text("<net/>", encoding="utf-8")
            return {"status": "pass", "returncode": 0, "stdout": "Success.", "stderr": "", "error": ""}
        return {"status": "fail", "returncode": 1, "stdout": "", "stderr": "PositionVector", "error": ""}

    report = extract_largest_passenger_component_core(
        net_file,
        output_dir=tmp_path / "core",
        prefix="fallback",
        timeout_seconds=600.0,
        command_runner=fake_command_runner,
    )

    assert report["status"] == "pass"
    assert report["fallback_used"] is True
    assert len(report["command_attempts"]) == 2
    assert "--keep-edges.postload" in calls[0]
    assert "--keep-edges.postload" not in calls[1]
    # The postload attempt is bounded; the rebuild that replaces it keeps the caller's timeout.
    assert timeouts == [60.0, 600.0]


def test_launch_netedit_reports_unavailable_when_binary_missing(tmp_path: Path) -> None:
    from astra_sumo.core.netedit import launch_netedit

    net_file = tmp_path / "network.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")

    report = launch_netedit(
        net_file,
        which_func=lambda _name: None,
    )

    assert report["status"] == "blocked"
    assert report["claim_status"] == "diagnostic-demo"
    assert report["netedit_status"] == "unavailable"
    assert report["netedit_network_file"] == str(net_file)
    assert "netedit binary not found" in report["warnings"]


def test_launch_netedit_starts_non_blocking_process(tmp_path: Path) -> None:
    from astra_sumo.core.netedit import launch_netedit

    class FakeProcess:
        pid = 12345

    calls: list[list[str]] = []

    def fake_popen(command, **kwargs):
        calls.append(command)
        assert kwargs["stdin"] is not None
        assert kwargs["stdout"] is not None
        assert kwargs["stderr"] is not None
        return FakeProcess()

    net_file = tmp_path / "network.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")

    report = launch_netedit(
        net_file,
        which_func=lambda _name: "C:/SUMO/bin/netedit.exe",
        popen_func=fake_popen,
    )

    assert report["status"] == "pass"
    assert report["claim_status"] == "diagnostic-demo"
    assert report["netedit_status"] == "opened"
    assert report["netedit_binary"] == "C:/SUMO/bin/netedit.exe"
    assert report["netedit_process_id"] == 12345
    assert calls == [["C:/SUMO/bin/netedit.exe", "--sumo-net-file", str(net_file)]]


def test_launch_netedit_opens_sumo_config_with_additional_files(tmp_path: Path) -> None:
    from astra_sumo.core.netedit import launch_netedit

    class FakeProcess:
        pid = 23456

    calls: list[list[str]] = []

    def fake_popen(command, **_kwargs):
        calls.append(command)
        return FakeProcess()

    sumocfg_file = tmp_path / "review.sumocfg"
    sumocfg_file.write_text("<configuration/>", encoding="utf-8")

    report = launch_netedit(
        sumocfg_file,
        which_func=lambda _name: "C:/SUMO/bin/netedit.exe",
        popen_func=fake_popen,
    )

    assert report["netedit_status"] == "opened"
    assert report["netedit_open_mode"] == "sumocfg"
    assert report["netedit_input_file"] == str(sumocfg_file)
    assert calls == [["C:/SUMO/bin/netedit.exe", "--sumocfg-file", str(sumocfg_file)]]


def test_launch_netedit_accepts_review_selection_view_and_window_options(tmp_path: Path) -> None:
    from astra_sumo.core.netedit import launch_netedit

    class FakeProcess:
        pid = 34567

    calls: list[list[str]] = []

    def fake_popen(command, **_kwargs):
        calls.append(command)
        return FakeProcess()

    sumocfg_file = tmp_path / "review.sumocfg"
    selection_file = tmp_path / "target.selection.txt"
    view_file = tmp_path / "target.view.xml"
    for path in (sumocfg_file, selection_file, view_file):
        path.write_text("<xml/>", encoding="utf-8")

    report = launch_netedit(
        sumocfg_file,
        gui_settings_file=view_file,
        selection_file=selection_file,
        window_size="1000,900",
        window_pos="1020,0",
        which_func=lambda _name: "C:/SUMO/bin/netedit.exe",
        popen_func=fake_popen,
    )

    assert report["netedit_status"] == "opened"
    assert report["netedit_gui_settings_file"] == str(view_file)
    assert report["netedit_selection_file"] == str(selection_file)
    assert report["netedit_window_size"] == "1000,900"
    assert report["netedit_window_pos"] == "1020,0"
    assert calls == [
        [
            "C:/SUMO/bin/netedit.exe",
            "--sumocfg-file",
            str(sumocfg_file),
            "-g",
            str(view_file),
            "--selection-file",
            str(selection_file),
            "--window-size",
            "1000,900",
            "--window-pos",
            "1020,0",
        ]
    ]


def test_launch_sumo_gui_writes_minimal_config_and_starts_non_blocking_process(tmp_path: Path) -> None:
    from astra_sumo.core.sumo_gui import launch_sumo_gui

    class FakeProcess:
        pid = 24680

    calls: list[list[str]] = []

    def fake_popen(command, **kwargs):
        calls.append(command)
        assert kwargs["stdin"] is not None
        assert kwargs["stdout"] is not None
        assert kwargs["stderr"] is not None
        return FakeProcess()

    net_file = tmp_path / "network.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")

    report = launch_sumo_gui(
        net_file,
        output_dir=tmp_path / "gui",
        prefix="demo",
        which_func=lambda _name: "C:/SUMO/bin/sumo-gui.exe",
        popen_func=fake_popen,
    )

    cfg_file = Path(report["sumo_gui_config_file"])
    cfg_root = ET.parse(cfg_file).getroot()

    assert report["status"] == "pass"
    assert report["claim_status"] == "diagnostic-demo"
    assert report["sumo_gui_status"] == "opened"
    assert report["sumo_gui_binary"] == "C:/SUMO/bin/sumo-gui.exe"
    assert report["sumo_gui_process_id"] == 24680
    assert report["sumo_gui_network_file"] == str(net_file)
    assert cfg_root.find("input/net-file").attrib["value"] == str(net_file)
    assert cfg_root.find("time/end").attrib["value"] == "1"
    assert calls == [["C:/SUMO/bin/sumo-gui.exe", "-c", str(cfg_file)]]


def _sumolib_tls_rows(net_file: Path) -> dict[str, tuple]:
    """Position, links and road names of each TLS candidate as derived from sumolib's whole network model."""
    import sumolib.net
    from astra_sumo.core.osm_network import _net_xy_to_latlon

    net = sumolib.net.readNet(str(net_file), withPrograms=True)
    names: dict[str, str] = {}
    current = None
    for event, element in ET.iterparse(net_file, events=("start", "end")):
        if event == "start" and element.tag == "edge":
            current = element.get("id")
            if element.get("name"):
                names[current] = element.get("name")
        elif event == "end" and element.tag == "param" and current and element.get("key") in {"name", "origId"}:
            names.setdefault(current, element.get("value", ""))
        elif event == "end" and element.tag == "edge":
            current = None
    rows = {}
    for tls in net.getTrafficLights():
        links = tls.getConnections()
        try:
            node = net.getNode(tls.getID())
            lat, lon = _net_xy_to_latlon(net, node.getCoord()[0], node.getCoord()[1])
        except KeyError:
            points = [point for incoming, outgoing, _ in links for lane in (incoming, outgoing)
                      for point in (lane.getShape()[0], lane.getShape()[-1])]
            lat, lon = _net_xy_to_latlon(net, sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
        incoming = sorted({lane.getEdge().getID() for lane, _, _ in links})
        outgoing = sorted({lane.getEdge().getID() for _, lane, _ in links})
        rows[tls.getID()] = (f"{lat:.7f}", f"{lon:.7f}", len(links), "; ".join(incoming), "; ".join(outgoing),
                             "; ".join(sorted({names[edge] for edge in incoming if names.get(edge)})))
    return rows


def test_streamed_tls_candidates_match_the_sumolib_network_model(signal_network: Path) -> None:
    import sumolib.net
    from astra_sumo.core.osm_network import _streamed_tls_network, extract_tls_candidates

    net = sumolib.net.readNet(str(signal_network), withPrograms=True)
    view, _names = _streamed_tls_network(signal_network)
    assert list(view.controllers) == [tls.getID() for tls in net.getTrafficLights()]
    for tls in net.getTrafficLights():
        assert view.controllers[tls.getID()] == [
            (incoming.getEdge().getID(), incoming.getIndex(), outgoing.getEdge().getID(), outgoing.getIndex())
            for incoming, outgoing, _ in tls.getConnections()
        ]
    assert view.coordinates == {node.getID(): node.getCoord()[:2] for node in net.getNodes() if node.getCoord()}

    rows = extract_tls_candidates(net_file=signal_network)
    expected = _sumolib_tls_rows(signal_network)
    # The joined controller has no junction of its own id and is placed at the centre of its lanes.
    assert "joinedS_B_C" in expected and "D" in expected
    assert {
        row["tls_id"]: (row["lat"], row["lon"], row["connection_count"], row["incoming_edge_ids"],
                        row["outgoing_edge_ids"], row["incoming_road_names"])
        for row in rows
    } == expected


def test_tls_candidates_reject_a_connection_to_an_unknown_lane_as_sumolib_does(signal_network: Path, tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import extract_tls_candidates

    broken = tmp_path / "broken.net.xml"
    text = signal_network.read_text(encoding="utf-8")
    broken.write_text(text.replace('<connection from="AB" to="BC" fromLane="1" toLane="1"',
                                   '<connection from="AB" to="BC" fromLane="7" toLane="1"', 1), encoding="utf-8")
    assert broken.read_text(encoding="utf-8") != text
    with pytest.raises(IndexError):
        extract_tls_candidates(net_file=broken)


def test_tls_candidates_reject_a_network_sumolib_cannot_load(signal_network: Path, tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import extract_tls_candidates

    broken = tmp_path / "no_speed.net.xml"
    text = signal_network.read_text(encoding="utf-8")
    broken.write_text(text.replace('<lane id="AB_0" index="0" allow="pedestrian" speed="13.89"',
                                   '<lane id="AB_0" index="0" allow="pedestrian"', 1), encoding="utf-8")
    assert broken.read_text(encoding="utf-8") != text
    with pytest.raises(KeyError, match="speed"):
        extract_tls_candidates(net_file=broken)


def test_origin_name_summary_streams_the_final_network(signal_network: Path, tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _origin_name_output_summary

    summary = _origin_name_output_summary(signal_network)
    assert summary["road_edge_count"] == 14
    assert summary["road_edge_with_observed_orig_id_count"] == 2
    assert summary["observed_orig_id_parameter_count"] == 2
    assert summary["observed_orig_id_token_count"] == 3
    assert (summary["status"], summary["reason"]) == ("review_required", "partial_observed_orig_id_coverage")

    truncated = tmp_path / "truncated.net.xml"
    truncated.write_bytes(signal_network.read_bytes()[:-200])
    broken = _origin_name_output_summary(truncated)
    assert (broken["status"], broken["reason"], broken["road_edge_count"]) == ("blocked", "sumo_net_not_parseable:ParseError", 0)


def test_left_hand_join_rows_carry_their_projected_centre(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _raw_join_positions, _write_signal_node_file

    osm = tmp_path / "area.osm.xml"
    osm.write_text('<osm><node id="1" lat="53.3500" lon="-6.2700"/><node id="2" lat="53.3500" lon="-6.2698"/>'
                   '<node id="3" lat="53.36" lon="-6.26"/></osm>', encoding="utf-8")
    plain = tmp_path / "reference.nod.xml"
    plain.write_text('<nodes><location netOffset="0,0" projParameter="+proj=utm +zone=29 +ellps=WGS84 +datum=WGS84 '
                     '+units=m +no_defs"/></nodes>', encoding="utf-8")
    positions = _raw_join_positions([["2", "1"], ["3", "9"]], osm, plain)
    # Only the join whose nodes are all in the OSM gets a position, the mean of its members in UTM 29.
    assert list(positions) == [("1", "2")]
    x, y = positions[("1", "2")]
    assert 681000 < x < 683000 and 5913000 < y < 5916000
    node_file = tmp_path / "groups.nod.xml"
    _write_signal_node_file(node_file, [("1", "traffic_light", "joinedS_1_2")], [["1", "2"], ["3", "9"]], positions)
    joins = [element.attrib for element in ET.parse(node_file).getroot() if element.tag == "join"]
    assert joins[0]["nodes"] == "1 2" and float(joins[0]["x"]) == round(x, 3) and "x" not in joins[1]


def test_crashed_netconvert_runs_are_repeated_and_recorded() -> None:
    from astra_sumo.core.osm_network import _retrying_crashed_commands

    answers = iter([{"status": "fail", "returncode": 3221225477}, {"status": "pass", "returncode": 0}])
    record: list[dict[str, object]] = []
    run = _retrying_crashed_commands(lambda command, **kwargs: next(answers), record)
    assert run(["netconvert", "--osm-files", "a.osm"], cwd=".")["returncode"] == 0
    assert record == [{"command": ["netconvert", "--osm-files", "a.osm"], "returncode": 3221225477, "retry": 1}]
    # An ordinary failure is not repeated, and a crash is repeated at most twice.
    calls: list[int] = []
    failing = _retrying_crashed_commands(lambda command, **kwargs: calls.append(1) or {"returncode": 1}, [])
    assert failing(["netconvert"])["returncode"] == 1 and len(calls) == 1
    crashing = _retrying_crashed_commands(lambda command, **kwargs: calls.append(1) or {"returncode": -1073741819}, [])
    assert crashing(["netconvert"])["returncode"] == -1073741819 and len(calls) == 4
    signalled: list[dict[str, object]] = []
    segfault = _retrying_crashed_commands(lambda command, **kwargs: {"returncode": -11}, signalled)
    assert segfault(["netconvert"])["returncode"] == -11 and [row["retry"] for row in signalled] == [1, 2]
