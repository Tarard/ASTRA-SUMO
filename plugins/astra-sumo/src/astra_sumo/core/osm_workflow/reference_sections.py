"""The reference-network stages of the OSM cleanup workflow: matching, comparison, scope pruning, visual detail and the matched gate."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping

from ..tls.tls_gap_mapping import (
    audit_tls_gap_variant_semantics,
    build_tls_gap_destination_mapping,
    build_tls_gap_repair_variant,
    build_tls_repair_decision_report,
)

from .helpers import (
    _build_gate_value,
    _candidate_fields,
    _filter_teacher_guided_queue_to_mismatch_fields,
    _gate_value,
    _int_field,
    _low_vehicle_control_candidate_limits,
    _reference_join_audit_can_seed_teacher_guided_queue,
    _same_path_value,
    _supports_keyword,
    _teacher_guided_direct_replay_needed,
    _teacher_guided_equivalent_approach_edge_map,
)

from .stages import (
    _corridor_geometry_simplification_promotion_decision,
    _movement_rebuild_reference_delta_promotion_decision,
    _reference_delta_promotion_decision,
    _reference_hierarchy_type_repair_promotion_decision,
    _reference_visual_source_osm_path,
    _restore_followup_internal_regressions,
    _road_connectivity_best_variant_file,
    _run_road_connectivity_replay_sequence,
    _run_teacher_guided_queue_replay,
    _scope_pruning_promotion_decision,
    _sumo_load_net,
    _teacher_guided_best_variant_file,
    _teacher_guided_queue_has_replay_candidates,
    _teacher_guided_seed_candidate,
    _tls_semantic_delta_score,
)
from .teacher_replay import run_scoped_teacher_tls_cell_batch
from ._shared import _WORKFLOW_UNSET


def _workflow_reference_matched_section(
    *,
    command_runner: Callable[..., Any],
    net_file: Any,
    netconvert_binary: str,
    network_plan: Any,
    output_dir: Path,
    post_teacher_tls_low_vehicle_control_candidates: list[dict[str, Any]],
    prefix: str,
    reference_join_aggregation_func: Callable[..., dict[str, Any]],
    reference_join_audit_func: Callable[..., dict[str, Any]],
    reference_join_audit_structural_only: bool,
    reference_net_file: Path | None,
    reference_visual_detail_net_file: Path | None,
    reference_visual_detail_raw_reference_delta_report: dict[str, Any] | None,
    reference_visual_detail_tls_aggregation_reference_delta_report: dict[str, Any] | None,
    reference_visual_detail_tls_connection_repair_reference_delta_report: dict[str, Any] | None,
    reference_visual_detail_tls_low_vehicle_control_reference_delta_report: dict[str, Any] | None,
    reference_visual_detail_tls_signal_grouping_reference_delta_report: dict[str, Any] | None,
    road_connection_topology_replay_func: Callable[..., dict[str, Any]],
    road_connectivity_probe_edge_ids: list[str] | None,
    road_connectivity_replay_func: Callable[..., dict[str, Any]],
    road_connectivity_replay_max_owners: int | None,
    road_connectivity_seed_probe_func: Callable[..., dict[str, Any]],
    run_reference_join_aggregation_after_build: bool,
    run_reference_join_audit_after_build: bool,
    run_teacher_guided_repair_after_build: bool,
    run_tls_aggregation_after_build: bool,
    sumo_binary: str,
    teacher_guided_direct_replay_func: Callable[..., dict[str, Any]],
    teacher_guided_plain_export_func: Callable[..., dict[str, Any]],
    teacher_guided_probe_matrix_func: Callable[..., dict[str, Any]],
    teacher_guided_probe_matrix_junction_ids: list[str] | None,
    teacher_guided_repair_max_ready_candidates: int | None,
    teacher_guided_repair_queue_func: Callable[..., dict[str, Any]],
    teacher_guided_repair_run_func: Callable[..., dict[str, Any]],
    timeout_seconds: float,
    tls_connection_repair_func: Callable[..., dict[str, Any]],
    tls_low_vehicle_control_func: Callable[..., dict[str, Any]],
    tls_non_controller_junction_demotion_func: Callable[..., dict[str, Any]],
    tls_signal_grouping_func: Callable[..., dict[str, Any]],
    topology_audit_report: Any,
    topology_cluster_radius_m: float,
    topology_min_cluster_nodes: int,
    post_teacher_tls_connection_repair_movement_rebuild_best_variant_file: Path | None,
    post_teacher_tls_connection_repair_movement_rebuild_queue_report: dict[str, Any] | None,
    post_teacher_tls_connection_repair_movement_rebuild_run_report: dict[str, Any] | None,
    post_teacher_tls_connection_repair_reference_delta_report: dict[str, Any] | None,
    post_teacher_tls_connection_repair_reference_promotion_report: dict[str, Any],
    post_teacher_tls_connection_repair_report: dict[str, Any] | None,
    post_teacher_tls_connection_repair_sumo_load_report: dict[str, Any] | None,
    post_teacher_tls_low_vehicle_control_reference_delta_report: dict[str, Any] | None,
    post_teacher_tls_low_vehicle_control_reference_promotion_report: dict[str, Any],
    post_teacher_tls_non_controller_junction_demotion_reference_delta_report: dict[str, Any] | None,
    post_teacher_tls_non_controller_junction_demotion_reference_promotion_report: dict[str, Any],
    post_teacher_tls_non_controller_junction_demotion_report: dict[str, Any] | None,
    post_teacher_tls_non_controller_junction_demotion_sumo_load_report: dict[str, Any] | None,
    post_teacher_tls_signal_grouping_reference_delta_report: dict[str, Any] | None,
    post_teacher_tls_signal_grouping_reference_promotion_report: dict[str, Any],
    post_teacher_tls_signal_grouping_report: dict[str, Any] | None,
    post_teacher_tls_signal_grouping_sumo_load_report: dict[str, Any] | None,
    reference_join_aggregation_report: dict[str, Any] | None,
    reference_join_audit_candidate_net_file: Path | None,
    reference_join_audit_report: dict[str, Any] | None,
    reference_join_post_teacher_audit_report: dict[str, Any] | None,
    reference_visual_detail_comparison_net_file: Path | None,
    road_connection_topology_replay_report: dict[str, Any] | None,
    road_connectivity_replay_report: dict[str, Any] | None,
    road_connectivity_seed_probe_report: dict[str, Any] | None,
    road_connectivity_split_root_alias_repair_report: dict[str, Any] | None,
    teacher_guided_direct_replay_reference_delta_report: dict[str, Any] | None,
    teacher_guided_direct_replay_reference_promotion_report: dict[str, Any],
    teacher_guided_direct_replay_report: dict[str, Any] | None,
    teacher_guided_plain_export_report: dict[str, Any] | None,
    teacher_guided_repair_best_variant_file: Path | None,
    teacher_guided_repair_queue_report: dict[str, Any] | None,
    teacher_guided_repair_reference_promotion_report: dict[str, Any],
    teacher_guided_repair_requires_reference_promotion: Any,
    teacher_guided_repair_run_report: dict[str, Any] | None,
    teacher_guided_scoped_tls_cell_batch_report: dict[str, Any] | None,
    teacher_guided_seed_report: dict[str, Any] | None,
    tls_gap_destination_mapping_report: dict[str, Any] | None,
    tls_repair_variant_reference_audit_report: dict[str, Any] | None,
    tls_repair_variant_report: dict[str, Any] | None,
    tls_repair_variant_semantic_report: dict[str, Any] | None,
    tls_repair_variant_sumo_load_report: dict[str, Any] | None,
) -> dict[str, Any]:
    direct_variant_file = _WORKFLOW_UNSET
    post_teacher_tls_connection_repair_movement_rebuild_plain_export_report = _WORKFLOW_UNSET
    post_teacher_tls_low_vehicle_control_report = _WORKFLOW_UNSET
    post_teacher_tls_low_vehicle_control_sumo_load_report = _WORKFLOW_UNSET
    reference_join_audit_candidate_layer = _WORKFLOW_UNSET
    reference_visual_detail_comparison_selection_reason = _WORKFLOW_UNSET
    teacher_guided_direct_replay_best_variant_file = _WORKFLOW_UNSET
    teacher_guided_probe_matrix_report = _WORKFLOW_UNSET
    teacher_guided_repair_best_expanded_scope_net_file = _WORKFLOW_UNSET
    teacher_guided_repair_seed_source = _WORKFLOW_UNSET
    tls_repair_decision_report = _WORKFLOW_UNSET
    candidate = _WORKFLOW_UNSET
    candidate_joined_net_file = _WORKFLOW_UNSET
    candidate_teacher_guided_best_variant_file = _WORKFLOW_UNSET
    connection_repair_baseline_report = _WORKFLOW_UNSET
    connection_repair_missing_counts = _WORKFLOW_UNSET
    connection_repair_output_dir = _WORKFLOW_UNSET
    connection_repair_source_net_file = _WORKFLOW_UNSET
    connection_repair_variant_file = _WORKFLOW_UNSET
    connection_repair_variant_value = _WORKFLOW_UNSET
    direct_index = _WORKFLOW_UNSET
    direct_replay_candidates = _WORKFLOW_UNSET
    direct_replay_source_net_file = _WORKFLOW_UNSET
    direct_variant_value = _WORKFLOW_UNSET
    expanded_scope_file = _WORKFLOW_UNSET
    expanded_scope_value = _WORKFLOW_UNSET
    extra_traffic_light_junctions = _WORKFLOW_UNSET
    followup_best_variant_file = _WORKFLOW_UNSET
    followup_delta_report = _WORKFLOW_UNSET
    followup_demotion_file = _WORKFLOW_UNSET
    followup_demotion_report = _WORKFLOW_UNSET
    followup_demotion_value = _WORKFLOW_UNSET
    followup_edge_map = _WORKFLOW_UNSET
    followup_promotion_report = _WORKFLOW_UNSET
    followup_queue_report = _WORKFLOW_UNSET
    followup_run_report = _WORKFLOW_UNSET
    followup_sumo_load_report = _WORKFLOW_UNSET
    internal_regression_restore_report = _WORKFLOW_UNSET
    join_output_status = _WORKFLOW_UNSET
    joined_value = _WORKFLOW_UNSET
    low_vehicle_candidate_record = _WORKFLOW_UNSET
    low_vehicle_delta_report = _WORKFLOW_UNSET
    low_vehicle_label = _WORKFLOW_UNSET
    low_vehicle_limit = _WORKFLOW_UNSET
    low_vehicle_output_dir = _WORKFLOW_UNSET
    low_vehicle_promotion_report = _WORKFLOW_UNSET
    low_vehicle_report = _WORKFLOW_UNSET
    low_vehicle_score = _WORKFLOW_UNSET
    low_vehicle_sumo_load_report = _WORKFLOW_UNSET
    low_vehicle_variant_file = _WORKFLOW_UNSET
    low_vehicle_variant_value = _WORKFLOW_UNSET
    missing_controlled_connections = _WORKFLOW_UNSET
    missing_shared_groups = _WORKFLOW_UNSET
    missing_sparse_tllogics = _WORKFLOW_UNSET
    non_controller_base_edge_map = _WORKFLOW_UNSET
    non_controller_demotion_baseline_report = _WORKFLOW_UNSET
    non_controller_demotion_extra_counts = _WORKFLOW_UNSET
    non_controller_demotion_output_dir = _WORKFLOW_UNSET
    non_controller_demotion_source_net_file = _WORKFLOW_UNSET
    non_controller_demotion_variant_file = _WORKFLOW_UNSET
    non_controller_demotion_variant_value = _WORKFLOW_UNSET
    preservation_status = _WORKFLOW_UNSET
    probe_matrix_junction_ids = _WORKFLOW_UNSET
    queue_file_value = _WORKFLOW_UNSET
    raw_tllogic_value = _WORKFLOW_UNSET
    raw_type_value = _WORKFLOW_UNSET
    reference_join_audit_is_structural_only = _WORKFLOW_UNSET
    repair_variant_file = _WORKFLOW_UNSET
    repair_variant_value = _WORKFLOW_UNSET
    restore_promotion_report = _WORKFLOW_UNSET
    restored_delta_report = _WORKFLOW_UNSET
    restored_followup_file = _WORKFLOW_UNSET
    restored_sumo_load_report = _WORKFLOW_UNSET
    road_connection_topology_variant_file = _WORKFLOW_UNSET
    road_connectivity_seed_edge_ids = _WORKFLOW_UNSET
    road_connectivity_split_alias_variant_file = _WORKFLOW_UNSET
    selected_low_vehicle_candidate = _WORKFLOW_UNSET
    shared_candidate_value = _WORKFLOW_UNSET
    shared_controller_candidate_net_file = _WORKFLOW_UNSET
    signal_grouping_baseline_report = _WORKFLOW_UNSET
    signal_grouping_missing_counts = _WORKFLOW_UNSET
    signal_grouping_output_dir = _WORKFLOW_UNSET
    signal_grouping_source_net_file = _WORKFLOW_UNSET
    signal_grouping_variant_file = _WORKFLOW_UNSET
    signal_grouping_variant_value = _WORKFLOW_UNSET
    teacher_guided_queue_needed = _WORKFLOW_UNSET
    teacher_guided_replay_source_net_file = _WORKFLOW_UNSET
    teacher_guided_scoped_tls_batch_pass_candidate_ids = _WORKFLOW_UNSET
    teacher_guided_seed_structural_only = _WORKFLOW_UNSET
    trial_queue_report = _WORKFLOW_UNSET
    if (
        str(network_plan.get("network_profile", "")) == "reference_matched"
        and reference_net_file is not None
        and run_reference_join_audit_after_build
    ):
        reference_join_audit_candidate_net_file = reference_visual_detail_comparison_net_file or reference_visual_detail_net_file or net_file
        reference_join_audit_candidate_layer = (
            "reference_visual_detail" if reference_visual_detail_comparison_net_file is not None or reference_visual_detail_net_file is not None else "vehicle_core"
        )
        road_connectivity_seed_edge_ids = [
            str(edge_id).strip()
            for edge_id in (road_connectivity_probe_edge_ids or [])
            if str(edge_id).strip()
        ]
        if road_connectivity_seed_edge_ids:
            road_connectivity_seed_probe_report = road_connectivity_seed_probe_func(
                teacher_net_file=reference_net_file,
                candidate_net_file=reference_join_audit_candidate_net_file,
                seed_edge_ids=road_connectivity_seed_edge_ids,
                output_dir=output_dir / "road_connectivity_seed_probe",
                prefix=f"{prefix}_road_connectivity_seed_probe",
            )
        reference_join_audit_report = reference_join_audit_func(
            reference_net_file=reference_net_file,
            candidate_net_file=reference_join_audit_candidate_net_file,
            output_dir=output_dir / "reference_join_audit",
            prefix=f"{prefix}_reference_join_audit",
            candidate_cluster_radius_m=topology_cluster_radius_m,
            candidate_min_cluster_nodes=topology_min_cluster_nodes,
            structural_only=reference_join_audit_structural_only,
        )
        if (
            reference_join_audit_report.get("status") in {"pass", "blocked"}
            and reference_join_audit_candidate_net_file.exists()
            and reference_join_audit_report.get("tls_controller_alignment")
        ):
            tls_gap_destination_mapping_report = build_tls_gap_destination_mapping(
                reference_net_file=reference_net_file,
                candidate_net_file=reference_join_audit_candidate_net_file,
                alignment_report=reference_join_audit_report,
                output_dir=output_dir / "tls_gap_destination_mapping",
                prefix=f"{prefix}_tls_gap_destination_mapping",
            )
            tls_repair_variant_report = build_tls_gap_repair_variant(
                mapping_report=tls_gap_destination_mapping_report,
                candidate_net_file=reference_join_audit_candidate_net_file,
                output_dir=output_dir / "tls_gap_repair_variant",
                prefix=f"{prefix}_tls_gap_repair",
                netconvert_binary=netconvert_binary,
                timeout_seconds=timeout_seconds,
                command_runner=command_runner,
            )
            repair_variant_value = tls_repair_variant_report.get("variant_file", "")
            repair_variant_file = Path(str(repair_variant_value)) if repair_variant_value else None
            if repair_variant_file is not None and repair_variant_file.exists():
                tls_repair_variant_semantic_report = audit_tls_gap_variant_semantics(
                    mapping_report=tls_gap_destination_mapping_report,
                    variant_report=tls_repair_variant_report,
                    candidate_net_file=reference_join_audit_candidate_net_file,
                    variant_net_file=repair_variant_file,
                    output_dir=output_dir / "tls_gap_repair_variant",
                    prefix=f"{prefix}_tls_gap_variant_semantic_parity",
                )
                tls_repair_variant_sumo_load_report = _sumo_load_net(
                    repair_variant_file,
                    output_dir=output_dir / "tls_gap_repair_variant",
                    sumo_binary=sumo_binary,
                    timeout_seconds=timeout_seconds,
                    command_runner=command_runner,
                )
                if tls_repair_variant_sumo_load_report.get("status") == "pass":
                    tls_repair_variant_reference_audit_report = reference_join_audit_func(
                        reference_net_file=reference_net_file,
                        candidate_net_file=repair_variant_file,
                        output_dir=output_dir / "tls_gap_repair_variant_reference_audit",
                        prefix=f"{prefix}_tls_gap_repair_variant_reference_audit",
                        candidate_cluster_radius_m=topology_cluster_radius_m,
                        candidate_min_cluster_nodes=topology_min_cluster_nodes,
                        structural_only=True,
                    )
            tls_repair_decision_report = build_tls_repair_decision_report(
                mapping_report=tls_gap_destination_mapping_report,
                variant_report=tls_repair_variant_report,
                sumo_load_report=tls_repair_variant_sumo_load_report,
                semantic_report=tls_repair_variant_reference_audit_report,
                tls_variant_semantic_report=tls_repair_variant_semantic_report,
                output_dir=output_dir / "tls_gap_destination_mapping",
                prefix=f"{prefix}_tls_repair_decision",
            )
        reference_join_audit_is_structural_only = reference_join_audit_report.get("audit_mode") == "structural_only"
        if run_reference_join_aggregation_after_build and not reference_join_audit_is_structural_only:
            reference_join_aggregation_report = reference_join_aggregation_func(
                net_file=reference_join_audit_candidate_net_file,
                output_dir=output_dir / "reference_join_aggregation",
                prefix=f"{prefix}_reference_join_aggregation",
                topology_audit_report=topology_audit_report,
                reference_join_audit_report=reference_join_audit_report,
                join_dist_m=topology_cluster_radius_m,
                timeout_seconds=timeout_seconds,
            )
            joined_value = reference_join_aggregation_report.get("junction_aggregation_variant_file", "")
            preservation_status = str(
                reference_join_aggregation_report.get("junction_aggregation_preservation_status", "pass")
            )
            join_output_status = str(
                reference_join_aggregation_report.get("junction_aggregation_join_output_audit_status", "pass")
            )
            if (
                reference_join_aggregation_report.get("status") == "pass"
                and joined_value
                and preservation_status == "pass"
                and join_output_status == "pass"
            ):
                candidate_joined_net_file = Path(str(joined_value))
                if candidate_joined_net_file.exists():
                    reference_visual_detail_comparison_net_file = candidate_joined_net_file
        (
            teacher_guided_seed_report,
            teacher_guided_seed_structural_only,
            teacher_guided_repair_requires_reference_promotion,
            teacher_guided_repair_seed_source,
        ) = _teacher_guided_seed_candidate(
            reference_join_audit_report,
            primary_structural_only=reference_join_audit_is_structural_only,
            fallback_reports=[
                (
                    "reference_visual_detail_tls_connection_repair_reference_delta",
                    reference_visual_detail_tls_connection_repair_reference_delta_report,
                ),
                (
                    "reference_visual_detail_tls_low_vehicle_control_reference_delta",
                    reference_visual_detail_tls_low_vehicle_control_reference_delta_report,
                ),
                (
                    "reference_visual_detail_tls_signal_grouping_reference_delta",
                    reference_visual_detail_tls_signal_grouping_reference_delta_report,
                ),
                (
                    "reference_visual_detail_tls_aggregation_reference_delta",
                    reference_visual_detail_tls_aggregation_reference_delta_report,
                ),
                ("reference_visual_detail_raw_reference_delta", reference_visual_detail_raw_reference_delta_report),
            ],
        )
        teacher_guided_queue_needed = (
            run_teacher_guided_repair_after_build
            or road_connectivity_replay_max_owners is None
            or road_connectivity_replay_max_owners > 0
            or bool(road_connectivity_seed_edge_ids)
            or bool(teacher_guided_probe_matrix_junction_ids)
        )
        if teacher_guided_queue_needed and _reference_join_audit_can_seed_teacher_guided_queue(
            teacher_guided_seed_report,
            structural_only=teacher_guided_seed_structural_only,
        ):
            teacher_guided_repair_queue_report = teacher_guided_repair_queue_func(
                teacher_net_file=reference_net_file,
                candidate_net_file=reference_visual_detail_comparison_net_file or reference_join_audit_candidate_net_file,
                reference_join_audit_report=dict(teacher_guided_seed_report),
                output_dir=output_dir / "teacher_guided_repair_queue",
                prefix=f"{prefix}_teacher_guided_repair",
                max_ready_candidates=teacher_guided_repair_max_ready_candidates,
            )
            teacher_guided_repair_queue_report = _filter_teacher_guided_queue_to_mismatch_fields(
                teacher_guided_repair_queue_report,
                teacher_guided_seed_report,
                {"movement_signature_counts", "internal_function_counts"},
                output_dir=output_dir / "teacher_guided_repair_queue",
                prefix=f"{prefix}_teacher_guided_repair_movement_mismatches",
            )
            shared_controller_candidate_net_file: Path | None = None
            if reference_join_aggregation_report is not None:
                shared_candidate_value = str(
                    reference_join_aggregation_report.get("junction_aggregation_variant_file", "")
                ).strip()
                if shared_candidate_value and Path(shared_candidate_value).exists():
                    shared_controller_candidate_net_file = Path(shared_candidate_value)
            teacher_guided_scoped_tls_cell_batch_report = run_scoped_teacher_tls_cell_batch(
                queue_report=teacher_guided_repair_queue_report,
                source_net_file=reference_visual_detail_comparison_net_file
                or reference_join_audit_candidate_net_file,
                output_dir=output_dir / "teacher_guided_scoped_tls_cell_batch",
                prefix=f"{prefix}_teacher_guided",
                netconvert_binary=netconvert_binary,
                sumo_binary=sumo_binary,
                timeout_seconds=timeout_seconds,
                command_runner=command_runner,
                shared_controller_source_net_file=shared_controller_candidate_net_file,
            )
            teacher_guided_scoped_tls_batch_pass_candidate_ids = {
                str(item.get("candidate_tl_id", "")).strip()
                for item in teacher_guided_scoped_tls_cell_batch_report.get("cell_reports", []) or []
                if isinstance(item, Mapping) and item.get("status") == "pass" and str(item.get("candidate_tl_id", "")).strip()
            }
            (
                road_connectivity_replay_report,
                road_connectivity_seed_probe_report,
                road_connectivity_split_root_alias_repair_report,
                road_connection_topology_replay_report,
            ) = _run_road_connectivity_replay_sequence(
                teacher_net_file=reference_net_file,
                candidate_net_file=reference_visual_detail_comparison_net_file or reference_join_audit_candidate_net_file,
                queue_report=teacher_guided_repair_queue_report,
                seed_probe_report=road_connectivity_seed_probe_report,
                seed_edge_ids=road_connectivity_seed_edge_ids,
                output_dir=output_dir,
                prefix=prefix,
                max_owner_count=road_connectivity_replay_max_owners,
                sumo_binary=sumo_binary,
                timeout_seconds=timeout_seconds,
                command_runner=command_runner,
                road_connectivity_replay_func=road_connectivity_replay_func,
                road_connectivity_seed_probe_func=road_connectivity_seed_probe_func,
                road_connection_topology_replay_func=road_connection_topology_replay_func,
            )
            if run_teacher_guided_repair_after_build and _teacher_guided_queue_has_replay_candidates(
                teacher_guided_repair_queue_report
            ):
                road_connectivity_split_alias_variant_file = (
                    Path(str(road_connectivity_split_root_alias_repair_report["output_file"]))
                    if road_connectivity_split_root_alias_repair_report is not None
                    and road_connectivity_split_root_alias_repair_report.get("status") == "pass"
                    and road_connectivity_split_root_alias_repair_report.get("output_file")
                    else None
                )
                road_connection_topology_variant_file = (
                    Path(str(road_connection_topology_replay_report["output_file"]))
                    if road_connection_topology_replay_report is not None
                    and road_connection_topology_replay_report.get("status") == "pass"
                    and road_connection_topology_replay_report.get("output_file")
                    else None
                )
                teacher_guided_replay_source_net_file = (
                    road_connection_topology_variant_file
                    or road_connectivity_split_alias_variant_file
                    or _road_connectivity_best_variant_file(road_connectivity_replay_report)
                    or reference_visual_detail_comparison_net_file
                    or reference_join_audit_candidate_net_file
                )
                teacher_guided_plain_export_report = teacher_guided_plain_export_func(
                    net_file=teacher_guided_replay_source_net_file,
                    output_dir=output_dir / "teacher_guided_repair_plain",
                    prefix=f"{prefix}_teacher_guided_repair",
                    netconvert_binary=netconvert_binary,
                    timeout_seconds=timeout_seconds,
                )
                if teacher_guided_plain_export_report.get("status") == "pass":
                    raw_type_value = str(teacher_guided_plain_export_report.get("raw_type_file", ""))
                    raw_tllogic_value = str(teacher_guided_plain_export_report.get("raw_tllogic_file", ""))
                    queue_file_value = str(teacher_guided_repair_queue_report.get("queue_file", ""))
                    teacher_guided_repair_run_report = teacher_guided_repair_run_func(
                        queue_report=teacher_guided_repair_queue_report,
                        raw_node_file=Path(str(teacher_guided_plain_export_report["raw_node_file"])),
                        raw_edge_file=Path(str(teacher_guided_plain_export_report["raw_edge_file"])),
                        raw_connection_file=Path(str(teacher_guided_plain_export_report["raw_connection_file"])),
                        raw_type_file=Path(raw_type_value) if raw_type_value else None,
                        raw_tllogic_file=Path(raw_tllogic_value) if raw_tllogic_value else None,
                        output_dir=output_dir / "teacher_guided_repair_execution",
                        prefix=f"{prefix}_teacher_guided_repair",
                        queue_base_dir=Path(queue_file_value).resolve().parent if queue_file_value else None,
                        replay_target_internal_subgraph=True,
                        max_ready_candidates=teacher_guided_repair_max_ready_candidates,
                        netconvert_binary=netconvert_binary,
                        sumo_binary=sumo_binary,
                        timeout_seconds=timeout_seconds,
                        sequential_accept_passed_variants=True,
                        plain_exporter=teacher_guided_plain_export_func,
                    )
                    probe_matrix_junction_ids = [
                        str(junction_id).strip()
                        for junction_id in (teacher_guided_probe_matrix_junction_ids or [])
                        if str(junction_id).strip()
                    ]
                    if probe_matrix_junction_ids:
                        teacher_guided_probe_matrix_report = teacher_guided_probe_matrix_func(
                            queue_report=teacher_guided_repair_queue_report,
                            target_junction_ids=probe_matrix_junction_ids,
                            raw_node_file=Path(str(teacher_guided_plain_export_report["raw_node_file"])),
                            raw_edge_file=Path(str(teacher_guided_plain_export_report["raw_edge_file"])),
                            raw_connection_file=Path(str(teacher_guided_plain_export_report["raw_connection_file"])),
                            raw_type_file=Path(raw_type_value) if raw_type_value else None,
                            raw_tllogic_file=Path(raw_tllogic_value) if raw_tllogic_value else None,
                            output_dir=output_dir / "teacher_guided_probe_matrix",
                            prefix=f"{prefix}_teacher_guided_probe_matrix",
                            queue_base_dir=Path(queue_file_value).resolve().parent if queue_file_value else None,
                            replay_target_internal_subgraph=True,
                            netconvert_binary=netconvert_binary,
                            sumo_binary=sumo_binary,
                            timeout_seconds=timeout_seconds,
                            command_runner=command_runner,
                            sequential_accept_passed_variants=True,
                        )
                    candidate_teacher_guided_best_variant_file = _teacher_guided_best_variant_file(
                        teacher_guided_repair_run_report
                    )
                    expanded_scope_value = str(teacher_guided_repair_run_report.get("best_expanded_scope_net_file", ""))
                    if expanded_scope_value:
                        expanded_scope_file = Path(expanded_scope_value)
                        if expanded_scope_file.exists():
                            teacher_guided_repair_best_expanded_scope_net_file = expanded_scope_file
                    if candidate_teacher_guided_best_variant_file is not None:
                        reference_join_post_teacher_audit_report = reference_join_audit_func(
                            reference_net_file=reference_net_file,
                            candidate_net_file=candidate_teacher_guided_best_variant_file,
                            output_dir=output_dir / "post_teacher_reference_join_audit",
                            prefix=f"{prefix}_post_teacher_reference_join_audit",
                            candidate_cluster_radius_m=topology_cluster_radius_m,
                            candidate_min_cluster_nodes=topology_min_cluster_nodes,
                            structural_only=teacher_guided_seed_structural_only,
                        )
                        if teacher_guided_repair_requires_reference_promotion:
                            teacher_guided_repair_reference_promotion_report = _reference_delta_promotion_decision(
                                candidate_delta_report=reference_join_post_teacher_audit_report,
                                baseline_delta_report=teacher_guided_seed_report,
                                reason="structural_teacher_guided_promoted_by_reference_delta",
                            )
                        else:
                            teacher_guided_repair_reference_promotion_report = {
                                "status": "pass",
                                "reason": "full_reference_join_teacher_guided_promoted_by_parity",
                            }
                        if teacher_guided_repair_reference_promotion_report.get("status") == "pass":
                            teacher_guided_repair_best_variant_file = candidate_teacher_guided_best_variant_file
                            reference_visual_detail_comparison_net_file = teacher_guided_repair_best_variant_file
                        if (
                            teacher_guided_repair_reference_promotion_report.get("status") == "pass"
                            and run_tls_aggregation_after_build
                        ):
                            selected_low_vehicle_candidate: tuple[
                                int,
                                dict[str, Any],
                                dict[str, Any],
                                dict[str, Any],
                                dict[str, Any],
                                Path,
                            ] | None = None
                            for low_vehicle_limit in _low_vehicle_control_candidate_limits(
                                reference_join_post_teacher_audit_report
                            ):
                                low_vehicle_label = str(low_vehicle_limit["label"])
                                low_vehicle_output_dir = (
                                    output_dir / f"post_teacher_tls_low_vehicle_control_{low_vehicle_label}"
                                )
                                low_vehicle_report = tls_low_vehicle_control_func(
                                    source_net_file=teacher_guided_repair_best_variant_file,
                                    tls_control_review_queue=reference_join_post_teacher_audit_report.get(
                                        "tls_control_review_queue", []
                                    ),
                                    output_dir=low_vehicle_output_dir,
                                    prefix=f"{prefix}_post_teacher_tls_low_vehicle_control_{low_vehicle_label}",
                                    max_removed_controlled_connections=low_vehicle_limit[
                                        "max_removed_controlled_connections"
                                    ],
                                    max_selected_tllogic_count=low_vehicle_limit["max_selected_tllogic_count"],
                                )
                                low_vehicle_candidate_record = {
                                    "candidate_label": low_vehicle_label,
                                    "status": low_vehicle_report.get("status", "fail"),
                                    "max_removed_controlled_connections": low_vehicle_limit[
                                        "max_removed_controlled_connections"
                                    ],
                                    "max_selected_tllogic_count": low_vehicle_limit["max_selected_tllogic_count"],
                                    "selected_tllogic_count": low_vehicle_report.get(
                                        "tls_low_vehicle_control_selected_tllogic_count", 0
                                    ),
                                    "removed_connection_count": low_vehicle_report.get(
                                        "tls_low_vehicle_control_removed_connection_count", 0
                                    ),
                                }
                                low_vehicle_variant_value = low_vehicle_report.get(
                                    "tls_low_vehicle_control_variant_file", ""
                                )
                                low_vehicle_variant_file = (
                                    Path(str(low_vehicle_variant_value)) if low_vehicle_variant_value else None
                                )
                                if low_vehicle_variant_file is not None and low_vehicle_variant_file.exists():
                                    low_vehicle_sumo_load_report = _sumo_load_net(
                                        low_vehicle_variant_file,
                                        output_dir=low_vehicle_output_dir,
                                        sumo_binary=sumo_binary,
                                        timeout_seconds=timeout_seconds,
                                        command_runner=command_runner,
                                    )
                                    low_vehicle_candidate_record["sumo_load_status"] = (
                                        low_vehicle_sumo_load_report.get("status", "fail")
                                    )
                                    if low_vehicle_sumo_load_report.get("status") == "pass":
                                        low_vehicle_delta_report = reference_join_audit_func(
                                            reference_net_file=reference_net_file,
                                            candidate_net_file=low_vehicle_variant_file,
                                            output_dir=output_dir
                                            / f"post_teacher_tls_low_vehicle_control_reference_delta_{low_vehicle_label}",
                                            prefix=(
                                                f"{prefix}_post_teacher_tls_low_vehicle_control_reference_delta_"
                                                f"{low_vehicle_label}"
                                            ),
                                            candidate_cluster_radius_m=topology_cluster_radius_m,
                                            candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                            structural_only=True,
                                        )
                                        low_vehicle_promotion_report = _reference_delta_promotion_decision(
                                            candidate_delta_report=low_vehicle_delta_report,
                                            baseline_delta_report=reference_join_post_teacher_audit_report,
                                            reason="post_teacher_tls_low_vehicle_promoted_by_reference_delta",
                                        )
                                        low_vehicle_score = _tls_semantic_delta_score(low_vehicle_delta_report)
                                        low_vehicle_candidate_record.update(
                                            {
                                                "reference_tls_semantic_delta_score": low_vehicle_score,
                                                "reference_delta_file": low_vehicle_delta_report.get(
                                                    "summary_file", ""
                                                ),
                                                "reference_promotion_status": low_vehicle_promotion_report.get(
                                                    "status", ""
                                                ),
                                            }
                                        )
                                        if low_vehicle_promotion_report.get("status") == "pass" and (
                                            selected_low_vehicle_candidate is None
                                            or low_vehicle_score < selected_low_vehicle_candidate[0]
                                        ):
                                            selected_low_vehicle_candidate = (
                                                low_vehicle_score,
                                                low_vehicle_report,
                                                low_vehicle_sumo_load_report,
                                                low_vehicle_delta_report,
                                                low_vehicle_promotion_report,
                                                low_vehicle_variant_file,
                                            )
                                    else:
                                        low_vehicle_candidate_record["reference_promotion_status"] = "blocked"
                                post_teacher_tls_low_vehicle_control_candidates.append(low_vehicle_candidate_record)
                            if selected_low_vehicle_candidate is not None:
                                (
                                    _low_vehicle_score,
                                    post_teacher_tls_low_vehicle_control_report,
                                    post_teacher_tls_low_vehicle_control_sumo_load_report,
                                    post_teacher_tls_low_vehicle_control_reference_delta_report,
                                    post_teacher_tls_low_vehicle_control_reference_promotion_report,
                                    low_vehicle_variant_file,
                                ) = selected_low_vehicle_candidate
                                reference_visual_detail_comparison_net_file = low_vehicle_variant_file
                                reference_visual_detail_comparison_selection_reason = str(
                                    post_teacher_tls_low_vehicle_control_reference_promotion_report.get("reason", "")
                                )
                            signal_grouping_baseline_report = (
                                post_teacher_tls_low_vehicle_control_reference_delta_report
                                or reference_join_post_teacher_audit_report
                            )
                            signal_grouping_source_net_file = (
                                reference_visual_detail_comparison_net_file or teacher_guided_repair_best_variant_file
                            )
                            signal_grouping_missing_counts = signal_grouping_baseline_report.get(
                                "network_structural_missing_counts", {}
                            )
                            if not isinstance(signal_grouping_missing_counts, Mapping):
                                signal_grouping_missing_counts = {}
                            missing_shared_groups = int(
                                signal_grouping_missing_counts.get("tls_shared_linkindex_group_count", 0) or 0
                            )
                            if missing_shared_groups > 0 and signal_grouping_source_net_file is not None:
                                signal_grouping_output_dir = output_dir / "post_teacher_tls_signal_grouping"
                                post_teacher_tls_signal_grouping_report = tls_signal_grouping_func(
                                    source_net_file=signal_grouping_source_net_file,
                                    output_dir=signal_grouping_output_dir,
                                    prefix=f"{prefix}_post_teacher_tls_signal_grouping",
                                    max_shared_linkindex_groups=missing_shared_groups,
                                )
                                signal_grouping_variant_value = post_teacher_tls_signal_grouping_report.get(
                                    "tls_signal_grouping_variant_file", ""
                                )
                                signal_grouping_variant_file = (
                                    Path(str(signal_grouping_variant_value)) if signal_grouping_variant_value else None
                                )
                                if signal_grouping_variant_file is not None and signal_grouping_variant_file.exists():
                                    post_teacher_tls_signal_grouping_sumo_load_report = _sumo_load_net(
                                        signal_grouping_variant_file,
                                        output_dir=signal_grouping_output_dir,
                                        sumo_binary=sumo_binary,
                                        timeout_seconds=timeout_seconds,
                                        command_runner=command_runner,
                                    )
                                    if post_teacher_tls_signal_grouping_sumo_load_report.get("status") == "pass":
                                        post_teacher_tls_signal_grouping_reference_delta_report = reference_join_audit_func(
                                            reference_net_file=reference_net_file,
                                            candidate_net_file=signal_grouping_variant_file,
                                            output_dir=output_dir
                                            / "post_teacher_tls_signal_grouping_reference_delta",
                                            prefix=f"{prefix}_post_teacher_tls_signal_grouping_reference_delta",
                                            candidate_cluster_radius_m=topology_cluster_radius_m,
                                            candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                            structural_only=True,
                                        )
                                        post_teacher_tls_signal_grouping_reference_promotion_report = (
                                            _reference_delta_promotion_decision(
                                                candidate_delta_report=post_teacher_tls_signal_grouping_reference_delta_report,
                                                baseline_delta_report=signal_grouping_baseline_report,
                                                reason="post_teacher_tls_signal_grouping_promoted_by_reference_delta",
                                            )
                                        )
                                        if (
                                            post_teacher_tls_signal_grouping_reference_promotion_report.get("status")
                                            == "pass"
                                        ):
                                            reference_visual_detail_comparison_net_file = signal_grouping_variant_file
                                            reference_visual_detail_comparison_selection_reason = str(
                                                post_teacher_tls_signal_grouping_reference_promotion_report.get(
                                                    "reason", ""
                                                )
                                            )
                                    else:
                                        post_teacher_tls_signal_grouping_reference_promotion_report = {
                                            "status": "blocked",
                                            "reason": "sumo_load_not_pass",
                                        }
                            connection_repair_baseline_report = (
                                post_teacher_tls_signal_grouping_reference_delta_report
                                or post_teacher_tls_low_vehicle_control_reference_delta_report
                                or reference_join_post_teacher_audit_report
                            )
                            connection_repair_source_net_file = (
                                reference_visual_detail_comparison_net_file or teacher_guided_repair_best_variant_file
                            )
                            connection_repair_missing_counts = connection_repair_baseline_report.get(
                                "network_structural_missing_counts", {}
                            )
                            if not isinstance(connection_repair_missing_counts, Mapping):
                                connection_repair_missing_counts = {}
                            missing_controlled_connections = int(
                                connection_repair_missing_counts.get("tls_controlled_connection_count", 0) or 0
                            )
                            missing_sparse_tllogics = int(
                                connection_repair_missing_counts.get("tls_sparse_linkindex_tl_logic_count", 0) or 0
                            )
                            if (
                                reference_net_file is not None
                                and connection_repair_source_net_file is not None
                                and (missing_controlled_connections > 0 or missing_sparse_tllogics > 0)
                            ):
                                connection_repair_output_dir = output_dir / "post_teacher_tls_connection_repair"
                                post_teacher_tls_connection_repair_report = tls_connection_repair_func(
                                    source_net_file=reference_net_file,
                                    candidate_net_file=connection_repair_source_net_file,
                                    output_dir=connection_repair_output_dir,
                                    prefix=f"{prefix}_post_teacher_tls_connection_repair",
                                    copy_unmapped_tls=True,
                                    require_target_link_index_capacity=False,
                                )
                                connection_repair_variant_value = post_teacher_tls_connection_repair_report.get(
                                    "variant_file", ""
                                )
                                connection_repair_variant_file = (
                                    Path(str(connection_repair_variant_value))
                                    if connection_repair_variant_value
                                    else None
                                )
                                if (
                                    connection_repair_variant_file is not None
                                    and connection_repair_variant_file.exists()
                                ):
                                    post_teacher_tls_connection_repair_sumo_load_report = _sumo_load_net(
                                        connection_repair_variant_file,
                                        output_dir=connection_repair_output_dir,
                                        sumo_binary=sumo_binary,
                                        timeout_seconds=timeout_seconds,
                                        command_runner=command_runner,
                                    )
                                    if post_teacher_tls_connection_repair_sumo_load_report.get("status") == "pass":
                                        post_teacher_tls_connection_repair_reference_delta_report = (
                                            reference_join_audit_func(
                                                reference_net_file=reference_net_file,
                                                candidate_net_file=connection_repair_variant_file,
                                                output_dir=output_dir
                                                / "post_teacher_tls_connection_repair_reference_delta",
                                                prefix=f"{prefix}_post_teacher_tls_connection_repair_reference_delta",
                                                candidate_cluster_radius_m=topology_cluster_radius_m,
                                                candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                                structural_only=True,
                                            )
                                        )
                                        post_teacher_tls_connection_repair_reference_promotion_report = (
                                            _reference_delta_promotion_decision(
                                                candidate_delta_report=post_teacher_tls_connection_repair_reference_delta_report,
                                                baseline_delta_report=connection_repair_baseline_report,
                                                reason="post_teacher_tls_connection_repair_promoted_by_reference_delta",
                                            )
                                        )
                                        if (
                                            _int_field(
                                                post_teacher_tls_connection_repair_reference_delta_report,
                                                "junction_pattern_mismatch_count",
                                            )
                                            > 0
                                        ):
                                            post_teacher_tls_connection_repair_movement_rebuild_queue_report = (
                                                teacher_guided_repair_queue_func(
                                                    teacher_net_file=reference_net_file,
                                                    candidate_net_file=connection_repair_variant_file,
                                                    reference_join_audit_report=(
                                                        post_teacher_tls_connection_repair_reference_delta_report
                                                    ),
                                                    output_dir=output_dir
                                                    / "post_teacher_tls_connection_repair_movement_rebuild_queue",
                                                    prefix=(
                                                        f"{prefix}_post_teacher_tls_connection_repair_"
                                                        "movement_rebuild"
                                                    ),
                                                    max_ready_candidates=teacher_guided_repair_max_ready_candidates,
                                                )
                                            )
                                        if (
                                            post_teacher_tls_connection_repair_reference_promotion_report.get("status")
                                            == "pass"
                                        ):
                                            reference_visual_detail_comparison_net_file = connection_repair_variant_file
                                            reference_visual_detail_comparison_selection_reason = str(
                                                post_teacher_tls_connection_repair_reference_promotion_report.get(
                                                    "reason", ""
                                                )
                                            )
                                        if (
                                            post_teacher_tls_connection_repair_movement_rebuild_run_report is None
                                            and _teacher_guided_queue_has_replay_candidates(
                                                post_teacher_tls_connection_repair_movement_rebuild_queue_report
                                            )
                                        ):
                                            (
                                                post_teacher_tls_connection_repair_movement_rebuild_plain_export_report,
                                                post_teacher_tls_connection_repair_movement_rebuild_run_report,
                                                post_teacher_tls_connection_repair_movement_rebuild_best_variant_file,
                                            ) = _run_teacher_guided_queue_replay(
                                                queue_report=post_teacher_tls_connection_repair_movement_rebuild_queue_report,
                                                source_net_file=connection_repair_variant_file,
                                                plain_output_dir=output_dir
                                                / "post_teacher_tls_connection_repair_movement_rebuild_plain",
                                                run_output_dir=output_dir
                                                / "post_teacher_tls_connection_repair_movement_rebuild_execution",
                                                prefix=(
                                                    f"{prefix}_post_teacher_tls_connection_repair_"
                                                    "movement_rebuild"
                                                ),
                                                netconvert_binary=netconvert_binary,
                                                sumo_binary=sumo_binary,
                                                timeout_seconds=timeout_seconds,
                                                max_ready_candidates=teacher_guided_repair_max_ready_candidates,
                                                plain_export_func=teacher_guided_plain_export_func,
                                                repair_run_func=teacher_guided_repair_run_func,
                                            )
                                        if (
                                            post_teacher_tls_connection_repair_movement_rebuild_best_variant_file
                                            is not None
                                        ):
                                            reference_visual_detail_comparison_net_file = (
                                                post_teacher_tls_connection_repair_movement_rebuild_best_variant_file
                                            )
                                            reference_visual_detail_comparison_selection_reason = (
                                                "post_teacher_tls_connection_repair_movement_rebuild_promoted"
                                            )
                                            reference_join_post_teacher_audit_report = reference_join_audit_func(
                                                reference_net_file=reference_net_file,
                                                candidate_net_file=post_teacher_tls_connection_repair_movement_rebuild_best_variant_file,
                                                output_dir=output_dir
                                                / "post_teacher_tls_connection_repair_movement_rebuild_reference_delta",
                                                prefix=(
                                                    f"{prefix}_post_teacher_tls_connection_repair_"
                                                    "movement_rebuild_reference_delta"
                                                ),
                                                candidate_cluster_radius_m=topology_cluster_radius_m,
                                                candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                                structural_only=True,
                                                equivalent_approach_edge_map=_teacher_guided_equivalent_approach_edge_map(
                                                    post_teacher_tls_connection_repair_movement_rebuild_run_report
                                                ),
                                            )
                                    else:
                                        post_teacher_tls_connection_repair_reference_promotion_report = {
                                            "status": "blocked",
                                            "reason": "sumo_load_not_pass",
                                        }
                            non_controller_demotion_baseline_report = reference_join_post_teacher_audit_report
                            non_controller_demotion_source_net_file = (
                                reference_visual_detail_comparison_net_file or teacher_guided_repair_best_variant_file
                            )
                            non_controller_demotion_extra_counts = (
                                non_controller_demotion_baseline_report.get("network_structural_extra_counts", {})
                                if non_controller_demotion_baseline_report is not None
                                else {}
                            )
                            if not isinstance(non_controller_demotion_extra_counts, Mapping):
                                non_controller_demotion_extra_counts = {}
                            extra_traffic_light_junctions = int(
                                non_controller_demotion_extra_counts.get("traffic_light_junction_count", 0) or 0
                            )
                            if (
                                reference_net_file is not None
                                and non_controller_demotion_baseline_report is not None
                                and non_controller_demotion_source_net_file is not None
                                and extra_traffic_light_junctions > 0
                            ):
                                non_controller_demotion_output_dir = (
                                    output_dir / "post_teacher_tls_non_controller_junction_demotion"
                                )
                                post_teacher_tls_non_controller_junction_demotion_report = (
                                    tls_non_controller_junction_demotion_func(
                                        source_net_file=non_controller_demotion_source_net_file,
                                        output_dir=non_controller_demotion_output_dir,
                                        prefix=f"{prefix}_post_teacher_tls_non_controller_junction_demotion",
                                    )
                                )
                                non_controller_demotion_variant_value = (
                                    post_teacher_tls_non_controller_junction_demotion_report.get(
                                        "tls_non_controller_junction_demotion_variant_file", ""
                                    )
                                )
                                non_controller_demotion_variant_file = (
                                    Path(str(non_controller_demotion_variant_value))
                                    if non_controller_demotion_variant_value
                                    else None
                                )
                                if (
                                    non_controller_demotion_variant_file is not None
                                    and non_controller_demotion_variant_file.exists()
                                ):
                                    post_teacher_tls_non_controller_junction_demotion_sumo_load_report = _sumo_load_net(
                                        non_controller_demotion_variant_file,
                                        output_dir=non_controller_demotion_output_dir,
                                        sumo_binary=sumo_binary,
                                        timeout_seconds=timeout_seconds,
                                        command_runner=command_runner,
                                    )
                                    if (
                                        post_teacher_tls_non_controller_junction_demotion_sumo_load_report.get(
                                            "status"
                                        )
                                        == "pass"
                                    ):
                                        non_controller_base_edge_map = _teacher_guided_equivalent_approach_edge_map(
                                            post_teacher_tls_connection_repair_movement_rebuild_run_report
                                            or teacher_guided_repair_run_report
                                        )
                                        post_teacher_tls_non_controller_junction_demotion_reference_delta_report = (
                                            reference_join_audit_func(
                                                reference_net_file=reference_net_file,
                                                candidate_net_file=non_controller_demotion_variant_file,
                                                output_dir=output_dir
                                                / "post_teacher_tls_non_controller_junction_demotion_reference_delta",
                                                prefix=(
                                                    f"{prefix}_post_teacher_tls_non_controller_junction_demotion_"
                                                    "reference_delta"
                                                ),
                                                candidate_cluster_radius_m=topology_cluster_radius_m,
                                                candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                                structural_only=True,
                                                equivalent_approach_edge_map=non_controller_base_edge_map,
                                            )
                                        )
                                        post_teacher_tls_non_controller_junction_demotion_reference_promotion_report = (
                                            _reference_delta_promotion_decision(
                                                candidate_delta_report=(
                                                    post_teacher_tls_non_controller_junction_demotion_reference_delta_report
                                                ),
                                                baseline_delta_report=non_controller_demotion_baseline_report,
                                                reason=(
                                                    "post_teacher_tls_non_controller_junction_demotion_"
                                                    "promoted_by_reference_delta"
                                                ),
                                            )
                                        )
                                        if (
                                            post_teacher_tls_non_controller_junction_demotion_reference_promotion_report.get(
                                                "status"
                                            )
                                            == "pass"
                                        ):
                                            reference_visual_detail_comparison_net_file = (
                                                non_controller_demotion_variant_file
                                            )
                                            reference_visual_detail_comparison_selection_reason = str(
                                                post_teacher_tls_non_controller_junction_demotion_reference_promotion_report.get(
                                                    "reason", ""
                                                )
                                            )
                                            reference_join_post_teacher_audit_report = (
                                                post_teacher_tls_non_controller_junction_demotion_reference_delta_report
                                            )
                                            if (
                                                _int_field(
                                                    post_teacher_tls_non_controller_junction_demotion_reference_delta_report,
                                                    "junction_pattern_mismatch_count",
                                                )
                                                > 0
                                            ):
                                                followup_queue_report = teacher_guided_repair_queue_func(
                                                    teacher_net_file=reference_net_file,
                                                    candidate_net_file=non_controller_demotion_variant_file,
                                                    reference_join_audit_report=(
                                                        post_teacher_tls_non_controller_junction_demotion_reference_delta_report
                                                    ),
                                                    output_dir=output_dir
                                                    / "post_teacher_tls_non_controller_junction_demotion_movement_rebuild_queue",
                                                    prefix=(
                                                        f"{prefix}_post_teacher_tls_non_controller_junction_demotion_"
                                                        "movement_rebuild"
                                                    ),
                                                    max_ready_candidates=teacher_guided_repair_max_ready_candidates,
                                                )
                                                (
                                                    _followup_plain_export_report,
                                                    followup_run_report,
                                                    followup_best_variant_file,
                                                ) = _run_teacher_guided_queue_replay(
                                                    queue_report=followup_queue_report,
                                                    source_net_file=non_controller_demotion_variant_file,
                                                    plain_output_dir=output_dir
                                                    / "post_teacher_tls_non_controller_junction_demotion_movement_rebuild_plain",
                                                    run_output_dir=output_dir
                                                    / "post_teacher_tls_non_controller_junction_demotion_movement_rebuild_execution",
                                                    prefix=(
                                                        f"{prefix}_post_teacher_tls_non_controller_junction_demotion_"
                                                        "movement_rebuild"
                                                    ),
                                                    netconvert_binary=netconvert_binary,
                                                    sumo_binary=sumo_binary,
                                                    timeout_seconds=timeout_seconds,
                                                    max_ready_candidates=teacher_guided_repair_max_ready_candidates,
                                                    plain_export_func=teacher_guided_plain_export_func,
                                                    repair_run_func=teacher_guided_repair_run_func,
                                                )
                                                if followup_best_variant_file is not None:
                                                    followup_demotion_report = tls_non_controller_junction_demotion_func(
                                                        source_net_file=followup_best_variant_file,
                                                        output_dir=output_dir
                                                        / "post_teacher_tls_non_controller_junction_demotion_movement_rebuild_demote",
                                                        prefix=(
                                                            f"{prefix}_post_teacher_tls_non_controller_junction_demotion_"
                                                            "movement_rebuild_demote"
                                                        ),
                                                    )
                                                    followup_demotion_value = followup_demotion_report.get(
                                                        "tls_non_controller_junction_demotion_variant_file", ""
                                                    )
                                                    followup_demotion_file = (
                                                        Path(str(followup_demotion_value))
                                                        if followup_demotion_value
                                                        else None
                                                    )
                                                    if (
                                                        followup_demotion_file is not None
                                                        and followup_demotion_file.exists()
                                                    ):
                                                        followup_sumo_load_report = _sumo_load_net(
                                                            followup_demotion_file,
                                                            output_dir=output_dir
                                                            / "post_teacher_tls_non_controller_junction_demotion_movement_rebuild_demote_sumo_load",
                                                            sumo_binary=sumo_binary,
                                                            timeout_seconds=timeout_seconds,
                                                            command_runner=command_runner,
                                                        )
                                                        if followup_sumo_load_report.get("status") == "pass":
                                                            followup_edge_map = {
                                                                **non_controller_base_edge_map,
                                                                **_teacher_guided_equivalent_approach_edge_map(
                                                                    followup_run_report
                                                                ),
                                                            }
                                                            followup_delta_report = reference_join_audit_func(
                                                                reference_net_file=reference_net_file,
                                                                candidate_net_file=followup_demotion_file,
                                                                output_dir=output_dir
                                                                / "post_teacher_tls_non_controller_junction_demotion_movement_rebuild_reference_delta",
                                                                prefix=(
                                                                    f"{prefix}_post_teacher_tls_non_controller_"
                                                                    "junction_demotion_movement_rebuild_reference_delta"
                                                                ),
                                                                candidate_cluster_radius_m=topology_cluster_radius_m,
                                                                candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                                                structural_only=True,
                                                                equivalent_approach_edge_map=followup_edge_map,
                                                            )
                                                            internal_regression_restore_report = (
                                                                _restore_followup_internal_regressions(
                                                                    baseline_delta_report=(
                                                                        post_teacher_tls_non_controller_junction_demotion_reference_delta_report
                                                                    ),
                                                                    followup_delta_report=followup_delta_report,
                                                                    baseline_net_file=non_controller_demotion_variant_file,
                                                                    followup_net_file=followup_demotion_file,
                                                                    output_dir=output_dir
                                                                    / "post_teacher_tls_non_controller_junction_demotion_movement_rebuild_internal_regression_restore",
                                                                    prefix=(
                                                                        f"{prefix}_post_teacher_tls_non_controller_"
                                                                        "junction_demotion_movement_rebuild"
                                                                    ),
                                                                )
                                                            )
                                                            if internal_regression_restore_report.get("status") == "pass":
                                                                restored_followup_file = Path(
                                                                    str(
                                                                        internal_regression_restore_report.get(
                                                                            "restored_net_file", ""
                                                                        )
                                                                    )
                                                                )
                                                                restored_sumo_load_report = _sumo_load_net(
                                                                    restored_followup_file,
                                                                    output_dir=output_dir
                                                                    / "post_teacher_tls_non_controller_junction_demotion_movement_rebuild_internal_regression_restore_sumo_load",
                                                                    sumo_binary=sumo_binary,
                                                                    timeout_seconds=timeout_seconds,
                                                                    command_runner=command_runner,
                                                                )
                                                                if restored_sumo_load_report.get("status") == "pass":
                                                                    restored_delta_report = reference_join_audit_func(
                                                                        reference_net_file=reference_net_file,
                                                                        candidate_net_file=restored_followup_file,
                                                                        output_dir=output_dir
                                                                        / "post_teacher_tls_non_controller_junction_demotion_movement_rebuild_internal_regression_restore_reference_delta",
                                                                        prefix=(
                                                                            f"{prefix}_post_teacher_tls_non_controller_"
                                                                            "junction_demotion_movement_rebuild_internal_regression_restore_reference_delta"
                                                                        ),
                                                                        candidate_cluster_radius_m=topology_cluster_radius_m,
                                                                        candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                                                        structural_only=True,
                                                                        equivalent_approach_edge_map=followup_edge_map,
                                                                    )
                                                                    restore_promotion_report = _movement_rebuild_reference_delta_promotion_decision(
                                                                        candidate_delta_report=restored_delta_report,
                                                                        baseline_delta_report=followup_delta_report,
                                                                        reason=(
                                                                            "post_teacher_tls_non_controller_junction_demotion_"
                                                                            "movement_rebuild_internal_regressions_restored"
                                                                        ),
                                                                    )
                                                                    if restore_promotion_report.get("status") == "pass":
                                                                        followup_demotion_report = {
                                                                            **followup_demotion_report,
                                                                            "tls_non_controller_junction_demotion_variant_file": str(
                                                                                restored_followup_file
                                                                            ),
                                                                            "internal_regression_restore": (
                                                                                internal_regression_restore_report
                                                                            ),
                                                                            "internal_regression_restore_sumo_load": (
                                                                                restored_sumo_load_report
                                                                            ),
                                                                            "internal_regression_restore_reference_delta": (
                                                                                restored_delta_report
                                                                            ),
                                                                            "internal_regression_restore_promotion": (
                                                                                restore_promotion_report
                                                                            ),
                                                                        }
                                                                        followup_demotion_file = restored_followup_file
                                                                        followup_sumo_load_report = restored_sumo_load_report
                                                                        followup_delta_report = restored_delta_report
                                                            followup_promotion_report = _movement_rebuild_reference_delta_promotion_decision(
                                                                candidate_delta_report=followup_delta_report,
                                                                baseline_delta_report=(
                                                                    post_teacher_tls_non_controller_junction_demotion_reference_delta_report
                                                                ),
                                                                reason=(
                                                                    "post_teacher_tls_non_controller_junction_demotion_"
                                                                    "movement_rebuild_promoted_by_reference_delta"
                                                                ),
                                                            )
                                                            if followup_promotion_report.get("status") == "pass":
                                                                post_teacher_tls_non_controller_junction_demotion_report = (
                                                                    followup_demotion_report
                                                                )
                                                                post_teacher_tls_non_controller_junction_demotion_sumo_load_report = (
                                                                    followup_sumo_load_report
                                                                )
                                                                post_teacher_tls_non_controller_junction_demotion_reference_delta_report = (
                                                                    followup_delta_report
                                                                )
                                                                post_teacher_tls_non_controller_junction_demotion_reference_promotion_report = (
                                                                    followup_promotion_report
                                                                )
                                                                reference_visual_detail_comparison_net_file = (
                                                                    followup_demotion_file
                                                                )
                                                                reference_visual_detail_comparison_selection_reason = str(
                                                                    followup_promotion_report.get("reason", "")
                                                                )
                                                                reference_join_post_teacher_audit_report = (
                                                                    followup_delta_report
                                                                )
                                    else:
                                        post_teacher_tls_non_controller_junction_demotion_reference_promotion_report = {
                                            "status": "blocked",
                                            "reason": "sumo_load_not_pass",
                                        }
            if (
                run_teacher_guided_repair_after_build
                and _teacher_guided_direct_replay_needed(
                    repair_promotion_report=teacher_guided_repair_reference_promotion_report,
                    repair_run_report=teacher_guided_repair_run_report,
                )
                and _teacher_guided_queue_has_replay_candidates(teacher_guided_repair_queue_report)
            ):
                direct_replay_source_net_file = (
                    teacher_guided_replay_source_net_file
                    or reference_visual_detail_comparison_net_file
                    or reference_join_audit_candidate_net_file
                )
                if direct_replay_source_net_file is not None:
                    direct_replay_candidates = [
                        dict(candidate)
                        for candidate in teacher_guided_repair_queue_report.get("repair_candidates", []) or []
                        if isinstance(candidate, Mapping)
                        and candidate.get("candidate_status") == "ready_for_teacher_guided_variant"
                        and str(candidate.get("tls_candidate_tl_id", "")).strip()
                        not in teacher_guided_scoped_tls_batch_pass_candidate_ids
                    ]
                    if not direct_replay_candidates:
                        direct_replay_candidates = [
                            dict(candidate)
                            for candidate in teacher_guided_repair_queue_report.get("repair_candidates", []) or []
                            if isinstance(candidate, Mapping)
                            and str(candidate.get("tls_candidate_tl_id", "")).strip()
                            not in teacher_guided_scoped_tls_batch_pass_candidate_ids
                        ]
                    for direct_index, candidate in enumerate(direct_replay_candidates, start=1):
                        trial_queue_report = dict(teacher_guided_repair_queue_report)
                        trial_queue_report["repair_candidates"] = [candidate]
                        trial_queue_report["repair_candidate_count"] = 1
                        trial_queue_report["ready_candidate_count"] = (
                            1 if candidate.get("candidate_status") == "ready_for_teacher_guided_variant" else 0
                        )
                        trial_queue_report["expanded_scope_candidate_count"] = (
                            1 if candidate.get("candidate_status") == "needs_expanded_rebuild_scope" else 0
                        )
                        teacher_guided_direct_replay_report = teacher_guided_direct_replay_func(
                            queue_report=trial_queue_report,
                            source_net_file=direct_replay_source_net_file,
                            output_dir=output_dir / "teacher_guided_direct_replay" / f"attempt_{direct_index:03d}",
                            prefix=f"{prefix}_teacher_guided_direct_replay_{direct_index:03d}",
                            netconvert_binary=netconvert_binary,
                            sumo_binary=sumo_binary,
                            timeout_seconds=timeout_seconds,
                            command_runner=command_runner,
                        )
                        direct_variant_value = str(teacher_guided_direct_replay_report.get("variant_file", ""))
                        direct_variant_file = Path(direct_variant_value) if direct_variant_value else None
                        if direct_variant_file is None or not direct_variant_file.exists():
                            continue
                        teacher_guided_direct_replay_reference_delta_report = reference_join_audit_func(
                            reference_net_file=reference_net_file,
                            candidate_net_file=direct_variant_file,
                            output_dir=(
                                output_dir
                                / "teacher_guided_direct_replay_reference_delta"
                                / f"attempt_{direct_index:03d}"
                            ),
                            prefix=f"{prefix}_teacher_guided_direct_replay_reference_delta_{direct_index:03d}",
                            candidate_cluster_radius_m=topology_cluster_radius_m,
                            candidate_min_cluster_nodes=topology_min_cluster_nodes,
                            structural_only=teacher_guided_seed_structural_only,
                        )
                        teacher_guided_direct_replay_reference_promotion_report = (
                            _movement_rebuild_reference_delta_promotion_decision(
                                candidate_delta_report=teacher_guided_direct_replay_reference_delta_report,
                                baseline_delta_report=teacher_guided_seed_report,
                                structural_guard_delta_report=teacher_guided_seed_report,
                                reason="direct_local_teacher_replay_promoted_by_reference_delta",
                            )
                        )
                        if teacher_guided_direct_replay_reference_promotion_report.get("status") == "pass":
                            teacher_guided_direct_replay_best_variant_file = direct_variant_file
                            reference_visual_detail_comparison_net_file = direct_variant_file
                            reference_visual_detail_comparison_selection_reason = str(
                                teacher_guided_direct_replay_reference_promotion_report.get("reason", "")
                            )
                            reference_join_post_teacher_audit_report = (
                                teacher_guided_direct_replay_reference_delta_report
                            )
                            break
        if road_connectivity_replay_report is None and road_connectivity_seed_edge_ids:
            (
                road_connectivity_replay_report,
                road_connectivity_seed_probe_report,
                road_connectivity_split_root_alias_repair_report,
                road_connection_topology_replay_report,
            ) = _run_road_connectivity_replay_sequence(
                teacher_net_file=reference_net_file,
                candidate_net_file=reference_visual_detail_comparison_net_file or reference_join_audit_candidate_net_file,
                queue_report=None,
                seed_probe_report=road_connectivity_seed_probe_report,
                seed_edge_ids=road_connectivity_seed_edge_ids,
                output_dir=output_dir,
                prefix=prefix,
                max_owner_count=road_connectivity_replay_max_owners,
                sumo_binary=sumo_binary,
                timeout_seconds=timeout_seconds,
                command_runner=command_runner,
                road_connectivity_replay_func=road_connectivity_replay_func,
                road_connectivity_seed_probe_func=road_connectivity_seed_probe_func,
                road_connection_topology_replay_func=road_connection_topology_replay_func,
            )
    return {
        'direct_variant_file': direct_variant_file,
        'post_teacher_tls_connection_repair_movement_rebuild_best_variant_file': post_teacher_tls_connection_repair_movement_rebuild_best_variant_file,
        'post_teacher_tls_connection_repair_movement_rebuild_plain_export_report': post_teacher_tls_connection_repair_movement_rebuild_plain_export_report,
        'post_teacher_tls_connection_repair_movement_rebuild_queue_report': post_teacher_tls_connection_repair_movement_rebuild_queue_report,
        'post_teacher_tls_connection_repair_movement_rebuild_run_report': post_teacher_tls_connection_repair_movement_rebuild_run_report,
        'post_teacher_tls_connection_repair_reference_delta_report': post_teacher_tls_connection_repair_reference_delta_report,
        'post_teacher_tls_connection_repair_reference_promotion_report': post_teacher_tls_connection_repair_reference_promotion_report,
        'post_teacher_tls_connection_repair_report': post_teacher_tls_connection_repair_report,
        'post_teacher_tls_connection_repair_sumo_load_report': post_teacher_tls_connection_repair_sumo_load_report,
        'post_teacher_tls_low_vehicle_control_reference_delta_report': post_teacher_tls_low_vehicle_control_reference_delta_report,
        'post_teacher_tls_low_vehicle_control_reference_promotion_report': post_teacher_tls_low_vehicle_control_reference_promotion_report,
        'post_teacher_tls_low_vehicle_control_report': post_teacher_tls_low_vehicle_control_report,
        'post_teacher_tls_low_vehicle_control_sumo_load_report': post_teacher_tls_low_vehicle_control_sumo_load_report,
        'post_teacher_tls_non_controller_junction_demotion_reference_delta_report': post_teacher_tls_non_controller_junction_demotion_reference_delta_report,
        'post_teacher_tls_non_controller_junction_demotion_reference_promotion_report': post_teacher_tls_non_controller_junction_demotion_reference_promotion_report,
        'post_teacher_tls_non_controller_junction_demotion_report': post_teacher_tls_non_controller_junction_demotion_report,
        'post_teacher_tls_non_controller_junction_demotion_sumo_load_report': post_teacher_tls_non_controller_junction_demotion_sumo_load_report,
        'post_teacher_tls_signal_grouping_reference_delta_report': post_teacher_tls_signal_grouping_reference_delta_report,
        'post_teacher_tls_signal_grouping_reference_promotion_report': post_teacher_tls_signal_grouping_reference_promotion_report,
        'post_teacher_tls_signal_grouping_report': post_teacher_tls_signal_grouping_report,
        'post_teacher_tls_signal_grouping_sumo_load_report': post_teacher_tls_signal_grouping_sumo_load_report,
        'reference_join_aggregation_report': reference_join_aggregation_report,
        'reference_join_audit_candidate_layer': reference_join_audit_candidate_layer,
        'reference_join_audit_candidate_net_file': reference_join_audit_candidate_net_file,
        'reference_join_audit_report': reference_join_audit_report,
        'reference_join_post_teacher_audit_report': reference_join_post_teacher_audit_report,
        'reference_visual_detail_comparison_net_file': reference_visual_detail_comparison_net_file,
        'reference_visual_detail_comparison_selection_reason': reference_visual_detail_comparison_selection_reason,
        'road_connection_topology_replay_report': road_connection_topology_replay_report,
        'road_connectivity_replay_report': road_connectivity_replay_report,
        'road_connectivity_seed_probe_report': road_connectivity_seed_probe_report,
        'road_connectivity_split_root_alias_repair_report': road_connectivity_split_root_alias_repair_report,
        'teacher_guided_direct_replay_best_variant_file': teacher_guided_direct_replay_best_variant_file,
        'teacher_guided_direct_replay_reference_delta_report': teacher_guided_direct_replay_reference_delta_report,
        'teacher_guided_direct_replay_reference_promotion_report': teacher_guided_direct_replay_reference_promotion_report,
        'teacher_guided_direct_replay_report': teacher_guided_direct_replay_report,
        'teacher_guided_plain_export_report': teacher_guided_plain_export_report,
        'teacher_guided_probe_matrix_report': teacher_guided_probe_matrix_report,
        'teacher_guided_repair_best_expanded_scope_net_file': teacher_guided_repair_best_expanded_scope_net_file,
        'teacher_guided_repair_best_variant_file': teacher_guided_repair_best_variant_file,
        'teacher_guided_repair_queue_report': teacher_guided_repair_queue_report,
        'teacher_guided_repair_reference_promotion_report': teacher_guided_repair_reference_promotion_report,
        'teacher_guided_repair_requires_reference_promotion': teacher_guided_repair_requires_reference_promotion,
        'teacher_guided_repair_run_report': teacher_guided_repair_run_report,
        'teacher_guided_repair_seed_source': teacher_guided_repair_seed_source,
        'teacher_guided_scoped_tls_cell_batch_report': teacher_guided_scoped_tls_cell_batch_report,
        'teacher_guided_seed_report': teacher_guided_seed_report,
        'tls_gap_destination_mapping_report': tls_gap_destination_mapping_report,
        'tls_repair_decision_report': tls_repair_decision_report,
        'tls_repair_variant_reference_audit_report': tls_repair_variant_reference_audit_report,
        'tls_repair_variant_report': tls_repair_variant_report,
        'tls_repair_variant_semantic_report': tls_repair_variant_semantic_report,
        'tls_repair_variant_sumo_load_report': tls_repair_variant_sumo_load_report,
    }


def _workflow_reference_comparison_section(
    *,
    command_runner: Callable[..., Any],
    corridor_geometry_simplification_func: Callable[..., dict[str, Any]],
    network_plan: Any,
    osm_file: Any,
    output_dir: Path,
    prefix: str,
    reference_hierarchy_audit_func: Callable[..., dict[str, Any]],
    reference_hierarchy_type_repair_func: Callable[..., dict[str, Any]],
    reference_join_audit_func: Callable[..., dict[str, Any]],
    reference_join_post_teacher_audit_report: dict[str, Any] | None,
    reference_net_file: Path | None,
    reference_scope_audit_func: Callable[..., dict[str, Any]],
    reference_visual_detail_raw_reference_delta_report: dict[str, Any] | None,
    reference_visual_detail_tls_connection_repair_reference_delta_report: dict[str, Any] | None,
    run_corridor_geometry_simplification_after_build: bool,
    run_reference_hierarchy_audit_after_build: bool,
    run_reference_hierarchy_type_repair_after_build: bool,
    run_topology_audit_after_build: bool,
    sumo_binary: str,
    timeout_seconds: float,
    topology_audit_func: Callable[..., dict[str, Any]],
    topology_cluster_radius_m: float,
    topology_min_cluster_nodes: int,
    corridor_geometry_simplification_promotion_report: dict[str, Any],
    corridor_geometry_simplification_reference_delta_report: dict[str, Any] | None,
    corridor_geometry_simplification_report: dict[str, Any] | None,
    corridor_geometry_simplification_sumo_load_report: dict[str, Any] | None,
    corridor_geometry_simplification_topology_report: dict[str, Any] | None,
    reference_hierarchy_audit_candidate_net_file: Path | None,
    reference_hierarchy_audit_report: dict[str, Any] | None,
    reference_hierarchy_type_repair_audit_report: dict[str, Any] | None,
    reference_hierarchy_type_repair_promotion_report: dict[str, Any],
    reference_hierarchy_type_repair_report: dict[str, Any] | None,
    reference_hierarchy_type_repair_sumo_load_report: dict[str, Any] | None,
    reference_visual_detail_comparison_net_file: Path | None,
    topology_audit_report: Any,
) -> dict[str, Any]:
    reference_hierarchy_audit_candidate_layer = _WORKFLOW_UNSET
    reference_scope_audit_report = _WORKFLOW_UNSET
    reference_scope_candidate_net_file = _WORKFLOW_UNSET
    reference_topology_audit_report = _WORKFLOW_UNSET
    reference_visual_detail_comparison_selection_reason = _WORKFLOW_UNSET
    corridor_baseline_delta_report = _WORKFLOW_UNSET
    corridor_variant_file = _WORKFLOW_UNSET
    corridor_variant_value = _WORKFLOW_UNSET
    type_repair_variant_file = _WORKFLOW_UNSET
    type_repair_variant_value = _WORKFLOW_UNSET
    if reference_visual_detail_comparison_net_file is not None and reference_visual_detail_comparison_net_file.exists():
        if (
            run_topology_audit_after_build
            and str(network_plan.get("network_profile", "")) == "reference_matched"
            and reference_net_file is not None
        ):
            reference_topology_audit_report = topology_audit_func(
                net_file=reference_net_file,
                output_dir=output_dir / "reference_topology_audit",
                prefix=f"{prefix}_reference_topology_audit",
                cluster_radius_m=topology_cluster_radius_m,
                min_cluster_nodes=topology_min_cluster_nodes,
                osm_file=osm_file,
            )
        if run_topology_audit_after_build and not _same_path_value(
            None if topology_audit_report is None else topology_audit_report.get("net_file", ""),
            reference_visual_detail_comparison_net_file,
        ):
            topology_audit_report = topology_audit_func(
                net_file=reference_visual_detail_comparison_net_file,
                output_dir=output_dir / "final_topology_audit",
                prefix=f"{prefix}_final_topology_audit",
                cluster_radius_m=topology_cluster_radius_m,
                min_cluster_nodes=topology_min_cluster_nodes,
                osm_file=osm_file,
            )
        if (
            str(network_plan.get("network_profile", "")) == "reference_matched"
            and reference_net_file is not None
            and run_reference_hierarchy_audit_after_build
            and not _same_path_value(reference_hierarchy_audit_candidate_net_file, reference_visual_detail_comparison_net_file)
        ):
            reference_hierarchy_audit_candidate_net_file = reference_visual_detail_comparison_net_file
            reference_hierarchy_audit_candidate_layer = "reference_visual_detail"
            reference_hierarchy_audit_report = reference_hierarchy_audit_func(
                reference_net_file=reference_net_file,
                candidate_net_file=reference_hierarchy_audit_candidate_net_file,
                output_dir=output_dir / "final_reference_hierarchy_audit",
                prefix=f"{prefix}_final_reference_hierarchy_audit",
                resolve_equivalent_fragmentation=True,
            )
        if (
            str(network_plan.get("network_profile", "")) == "reference_matched"
            and reference_net_file is not None
            and run_reference_hierarchy_audit_after_build
            and run_reference_hierarchy_type_repair_after_build
            and reference_hierarchy_audit_report is not None
            and _int_field(reference_hierarchy_audit_report, "high_hierarchy_issue_count") > 0
        ):
            reference_hierarchy_type_repair_report = reference_hierarchy_type_repair_func(
                candidate_net_file=reference_visual_detail_comparison_net_file,
                reference_hierarchy_report=reference_hierarchy_audit_report,
                output_dir=output_dir / "reference_hierarchy_type_repair",
                prefix=f"{prefix}_reference_hierarchy_type_repair",
            )
            type_repair_variant_value = reference_hierarchy_type_repair_report.get(
                "reference_hierarchy_type_repair_variant_file", ""
            )
            type_repair_variant_file = Path(str(type_repair_variant_value)) if type_repair_variant_value else None
            if (
                reference_hierarchy_type_repair_report.get("status") == "pass"
                and type_repair_variant_file is not None
                and type_repair_variant_file.exists()
            ):
                reference_hierarchy_type_repair_sumo_load_report = _sumo_load_net(
                    type_repair_variant_file,
                    output_dir=output_dir / "reference_hierarchy_type_repair_sumo_load",
                    sumo_binary=sumo_binary,
                    timeout_seconds=timeout_seconds,
                    command_runner=command_runner,
                )
                if reference_hierarchy_type_repair_sumo_load_report.get("status") == "pass":
                    reference_hierarchy_type_repair_audit_report = reference_hierarchy_audit_func(
                        reference_net_file=reference_net_file,
                        candidate_net_file=type_repair_variant_file,
                        output_dir=output_dir / "reference_hierarchy_type_repair_audit",
                        prefix=f"{prefix}_reference_hierarchy_type_repair_audit",
                        resolve_equivalent_fragmentation=True,
                    )
                    reference_hierarchy_type_repair_promotion_report = (
                        _reference_hierarchy_type_repair_promotion_decision(
                            baseline_audit_report=reference_hierarchy_audit_report,
                            candidate_audit_report=reference_hierarchy_type_repair_audit_report,
                            sumo_load_report=reference_hierarchy_type_repair_sumo_load_report,
                        )
                    )
                    if reference_hierarchy_type_repair_promotion_report.get("status") == "pass":
                        reference_visual_detail_comparison_net_file = type_repair_variant_file
                        reference_visual_detail_comparison_selection_reason = "reference_hierarchy_type_repair_promoted"
                        reference_hierarchy_audit_report = reference_hierarchy_type_repair_audit_report
                        reference_hierarchy_audit_candidate_net_file = type_repair_variant_file
                        reference_hierarchy_audit_candidate_layer = "reference_visual_detail"
                        if run_topology_audit_after_build:
                            topology_audit_report = topology_audit_func(
                                net_file=reference_visual_detail_comparison_net_file,
                                output_dir=output_dir / "reference_hierarchy_type_repair_topology_audit",
                                prefix=f"{prefix}_reference_hierarchy_type_repair_topology_audit",
                                cluster_radius_m=topology_cluster_radius_m,
                                min_cluster_nodes=topology_min_cluster_nodes,
                                osm_file=osm_file,
                            )
                else:
                    reference_hierarchy_type_repair_promotion_report = {
                        "status": "blocked",
                        "reason": "sumo_load_not_pass",
                    }
            elif reference_hierarchy_type_repair_report.get("reference_hierarchy_type_repair_status") == "not_needed":
                reference_hierarchy_type_repair_promotion_report = {
                    "status": "skipped",
                    "reason": "not_needed",
                }
            else:
                reference_hierarchy_type_repair_promotion_report = {
                    "status": "blocked",
                    "reason": "type_repair_variant_not_created",
                }

        if (
            run_corridor_geometry_simplification_after_build
            and reference_visual_detail_comparison_net_file is not None
        ):
            corridor_geometry_simplification_report = corridor_geometry_simplification_func(
                net_file=reference_visual_detail_comparison_net_file,
                reference_net_file=reference_net_file,
                output_dir=output_dir / "corridor_geometry_simplification",
                prefix=f"{prefix}_corridor_geometry_simplification",
                timeout_seconds=timeout_seconds,
            )
            corridor_variant_value = corridor_geometry_simplification_report.get("variant_file", "")
            corridor_variant_file = Path(str(corridor_variant_value)) if corridor_variant_value else None
            if (
                corridor_geometry_simplification_report.get("status") == "pass"
                and corridor_variant_file is not None
                and corridor_variant_file.exists()
            ):
                corridor_geometry_simplification_sumo_load_report = _sumo_load_net(
                    corridor_variant_file,
                    output_dir=output_dir / "corridor_geometry_simplification_sumo_load",
                    sumo_binary=sumo_binary,
                    timeout_seconds=timeout_seconds,
                    command_runner=command_runner,
                )
                corridor_geometry_simplification_reference_delta_report = reference_join_audit_func(
                    reference_net_file=reference_net_file,
                    candidate_net_file=corridor_variant_file,
                    output_dir=output_dir / "corridor_geometry_simplification_reference_delta",
                    prefix=f"{prefix}_corridor_geometry_simplification_reference_delta",
                    candidate_cluster_radius_m=topology_cluster_radius_m,
                    candidate_min_cluster_nodes=topology_min_cluster_nodes,
                    structural_only=True,
                )
                corridor_geometry_simplification_topology_report = topology_audit_func(
                    net_file=corridor_variant_file,
                    output_dir=output_dir / "corridor_geometry_simplification_topology",
                    prefix=f"{prefix}_corridor_geometry_simplification_topology",
                    cluster_radius_m=topology_cluster_radius_m,
                    min_cluster_nodes=topology_min_cluster_nodes,
                    osm_file=osm_file,
                )
                corridor_baseline_delta_report = (
                    reference_join_post_teacher_audit_report
                    or reference_visual_detail_tls_connection_repair_reference_delta_report
                    or reference_visual_detail_raw_reference_delta_report
                )
                corridor_geometry_simplification_promotion_report = (
                    _corridor_geometry_simplification_promotion_decision(
                        variant_report=corridor_geometry_simplification_report,
                        sumo_load_report=corridor_geometry_simplification_sumo_load_report,
                        baseline_delta_report=corridor_baseline_delta_report,
                        candidate_delta_report=corridor_geometry_simplification_reference_delta_report,
                        baseline_topology_report=topology_audit_report,
                        candidate_topology_report=corridor_geometry_simplification_topology_report,
                    )
                )
                if corridor_geometry_simplification_promotion_report.get("status") == "pass":
                    reference_visual_detail_comparison_net_file = corridor_variant_file
                    reference_visual_detail_comparison_selection_reason = str(
                        corridor_geometry_simplification_promotion_report.get("reason", "")
                    )
                    topology_audit_report = corridor_geometry_simplification_topology_report
                    reference_hierarchy_audit_report = reference_hierarchy_audit_func(
                        reference_net_file=reference_net_file,
                        candidate_net_file=corridor_variant_file,
                        output_dir=output_dir / "corridor_geometry_simplification_hierarchy_audit",
                        prefix=f"{prefix}_corridor_geometry_simplification_hierarchy_audit",
                        resolve_equivalent_fragmentation=True,
                    )
                    reference_hierarchy_audit_candidate_net_file = corridor_variant_file
                    reference_scope_audit_report = reference_scope_audit_func(
                        reference_net_file=reference_net_file,
                        candidate_net_file=corridor_variant_file,
                        output_dir=output_dir / "corridor_geometry_simplification_scope_audit",
                        prefix=f"{prefix}_corridor_geometry_simplification_scope_audit",
                    )
                    reference_scope_candidate_net_file = corridor_variant_file
            elif corridor_geometry_simplification_report.get(
                "corridor_geometry_simplification_status"
            ) == "not_needed":
                corridor_geometry_simplification_promotion_report = {
                    "status": "skipped",
                    "reason": "not_needed",
                }
    return {
        'corridor_geometry_simplification_promotion_report': corridor_geometry_simplification_promotion_report,
        'corridor_geometry_simplification_reference_delta_report': corridor_geometry_simplification_reference_delta_report,
        'corridor_geometry_simplification_report': corridor_geometry_simplification_report,
        'corridor_geometry_simplification_sumo_load_report': corridor_geometry_simplification_sumo_load_report,
        'corridor_geometry_simplification_topology_report': corridor_geometry_simplification_topology_report,
        'reference_hierarchy_audit_candidate_layer': reference_hierarchy_audit_candidate_layer,
        'reference_hierarchy_audit_candidate_net_file': reference_hierarchy_audit_candidate_net_file,
        'reference_hierarchy_audit_report': reference_hierarchy_audit_report,
        'reference_hierarchy_type_repair_audit_report': reference_hierarchy_type_repair_audit_report,
        'reference_hierarchy_type_repair_promotion_report': reference_hierarchy_type_repair_promotion_report,
        'reference_hierarchy_type_repair_report': reference_hierarchy_type_repair_report,
        'reference_hierarchy_type_repair_sumo_load_report': reference_hierarchy_type_repair_sumo_load_report,
        'reference_scope_audit_report': reference_scope_audit_report,
        'reference_scope_candidate_net_file': reference_scope_candidate_net_file,
        'reference_topology_audit_report': reference_topology_audit_report,
        'reference_visual_detail_comparison_net_file': reference_visual_detail_comparison_net_file,
        'reference_visual_detail_comparison_selection_reason': reference_visual_detail_comparison_selection_reason,
        'topology_audit_report': topology_audit_report,
    }


def _workflow_scope_pruning_section(
    *,
    command_runner: Callable[..., Any],
    network_plan: Any,
    osm_file: Any,
    output_dir: Path,
    prefix: str,
    reference_hierarchy_audit_func: Callable[..., dict[str, Any]],
    reference_net_file: Path | None,
    reference_scope_audit_func: Callable[..., dict[str, Any]],
    run_scope_pruning_after_build: bool,
    run_topology_audit_after_build: bool,
    scope_pruning_func: Callable[..., dict[str, Any]],
    sumo_binary: str,
    timeout_seconds: float,
    topology_audit_func: Callable[..., dict[str, Any]],
    topology_cluster_radius_m: float,
    topology_min_cluster_nodes: int,
    reference_scope_candidate_net_file: Path | None,
    reference_scope_final_audit_report: dict[str, Any] | None,
    reference_scope_final_post_prune_audit_report: dict[str, Any] | None,
    reference_scope_final_promotion_report: dict[str, Any],
    reference_scope_final_pruning_report: dict[str, Any] | None,
    reference_scope_final_sumo_load_report: dict[str, Any] | None,
    reference_scope_pruning_report: dict[str, Any] | None,
    reference_visual_detail_comparison_net_file: Path | None,
) -> dict[str, Any]:
    reference_hierarchy_audit_candidate_net_file = _WORKFLOW_UNSET
    reference_hierarchy_audit_report = _WORKFLOW_UNSET
    reference_scope_audit_report = _WORKFLOW_UNSET
    reference_scope_candidate_layer = _WORKFLOW_UNSET
    reference_scope_pruning_promotion_report = _WORKFLOW_UNSET
    reference_visual_detail_comparison_selection_reason = _WORKFLOW_UNSET
    topology_audit_report = _WORKFLOW_UNSET
    final_hierarchy_report = _WORKFLOW_UNSET
    final_scope_variant_file = _WORKFLOW_UNSET
    final_scope_variant_value = _WORKFLOW_UNSET
    if (
        run_scope_pruning_after_build
        and str(network_plan.get("network_profile", "")) == "reference_matched"
        and reference_net_file is not None
        and reference_visual_detail_comparison_net_file is not None
        and reference_visual_detail_comparison_net_file.exists()
    ):
        reference_scope_final_audit_report = reference_scope_audit_func(
            reference_net_file=reference_net_file,
            candidate_net_file=reference_visual_detail_comparison_net_file,
            output_dir=output_dir / "final_reference_scope_audit",
            prefix=f"{prefix}_final_reference_scope_audit",
        )
        if _int_field(reference_scope_final_audit_report, "prune_candidate_count") > 0:
            reference_scope_final_pruning_report = scope_pruning_func(
                net_file=reference_visual_detail_comparison_net_file,
                reference_scope_report=reference_scope_final_audit_report,
                output_dir=output_dir / "final_reference_scope_pruning",
                prefix=f"{prefix}_final_reference_scope_pruning",
                timeout_seconds=timeout_seconds,
            )
            final_scope_variant_value = str(
                reference_scope_final_pruning_report.get("scope_pruning_variant_file", "")
            )
            final_scope_variant_file = Path(final_scope_variant_value) if final_scope_variant_value else None
            if final_scope_variant_file is not None and final_scope_variant_file.exists():
                reference_scope_final_sumo_load_report = _sumo_load_net(
                    final_scope_variant_file,
                    output_dir=output_dir / "final_reference_scope_pruning_sumo_load",
                    sumo_binary=sumo_binary,
                    timeout_seconds=timeout_seconds,
                    command_runner=command_runner,
                )
                reference_scope_final_post_prune_audit_report = reference_scope_audit_func(
                    reference_net_file=reference_net_file,
                    candidate_net_file=final_scope_variant_file,
                    output_dir=output_dir / "final_reference_scope_post_prune_audit",
                    prefix=f"{prefix}_final_reference_scope_post_prune_audit",
                )
                reference_scope_final_promotion_report = _scope_pruning_promotion_decision(
                    pruning_report=reference_scope_final_pruning_report,
                    post_scope_report=reference_scope_final_post_prune_audit_report,
                    sumo_load_report=reference_scope_final_sumo_load_report,
                    source_net_file=reference_scope_candidate_net_file,
                    variant_net_file=final_scope_variant_file,
                )
                if reference_scope_final_promotion_report.get("status") == "pass":
                    final_hierarchy_report = reference_hierarchy_audit_func(
                        reference_net_file=reference_net_file,
                        candidate_net_file=final_scope_variant_file,
                        output_dir=output_dir / "final_reference_scope_hierarchy_audit",
                        prefix=f"{prefix}_final_reference_scope_hierarchy_audit",
                        resolve_equivalent_fragmentation=True,
                    )
                    if _gate_value(final_hierarchy_report) == "pass":
                        reference_visual_detail_comparison_net_file = final_scope_variant_file
                        reference_visual_detail_comparison_selection_reason = (
                            "reference_scope_pruning_promoted_final"
                        )
                        reference_scope_audit_report = reference_scope_final_post_prune_audit_report
                        reference_scope_candidate_net_file = final_scope_variant_file
                        reference_scope_candidate_layer = "reference_visual_detail"
                        reference_scope_pruning_report = reference_scope_final_pruning_report
                        reference_scope_pruning_report["scope_pruning_promotion_status"] = str(
                            reference_scope_final_promotion_report.get("status", "blocked")
                        )
                        reference_scope_pruning_report["scope_pruning_promotion_checks"] = (
                            reference_scope_final_promotion_report.get("checks", {})
                        )
                        reference_scope_pruning_promotion_report = reference_scope_final_promotion_report
                        reference_hierarchy_audit_report = final_hierarchy_report
                        reference_hierarchy_audit_candidate_net_file = final_scope_variant_file
                        if run_topology_audit_after_build:
                            topology_audit_report = topology_audit_func(
                                net_file=final_scope_variant_file,
                                output_dir=output_dir / "final_reference_scope_topology_audit",
                                prefix=f"{prefix}_final_reference_scope_topology_audit",
                                cluster_radius_m=topology_cluster_radius_m,
                                min_cluster_nodes=topology_min_cluster_nodes,
                                osm_file=osm_file,
                            )
                    else:
                        reference_scope_final_promotion_report = {
                            **reference_scope_final_promotion_report,
                            "status": "blocked",
                            "reason": "final_scope_hierarchy_audit_not_pass",
                            "checks": {
                                **dict(reference_scope_final_promotion_report.get("checks", {})),
                                "final_hierarchy_audit": _gate_value(final_hierarchy_report),
                            },
                        }
    return {
        'reference_hierarchy_audit_candidate_net_file': reference_hierarchy_audit_candidate_net_file,
        'reference_hierarchy_audit_report': reference_hierarchy_audit_report,
        'reference_scope_audit_report': reference_scope_audit_report,
        'reference_scope_candidate_layer': reference_scope_candidate_layer,
        'reference_scope_candidate_net_file': reference_scope_candidate_net_file,
        'reference_scope_final_audit_report': reference_scope_final_audit_report,
        'reference_scope_final_post_prune_audit_report': reference_scope_final_post_prune_audit_report,
        'reference_scope_final_promotion_report': reference_scope_final_promotion_report,
        'reference_scope_final_pruning_report': reference_scope_final_pruning_report,
        'reference_scope_final_sumo_load_report': reference_scope_final_sumo_load_report,
        'reference_scope_pruning_promotion_report': reference_scope_pruning_promotion_report,
        'reference_scope_pruning_report': reference_scope_pruning_report,
        'reference_visual_detail_comparison_net_file': reference_visual_detail_comparison_net_file,
        'reference_visual_detail_comparison_selection_reason': reference_visual_detail_comparison_selection_reason,
        'topology_audit_report': topology_audit_report,
    }


def _workflow_reference_visual_detail_section(
    *,
    area_status: Any,
    bbox: str | None,
    build_func: Callable[..., dict[str, Any]],
    build_report: Any,
    cleaned_place_name: Any,
    clip_source_ways_to_bbox: bool,
    historical_date: str | None,
    max_retries: int,
    max_tile_area_km2: float,
    netconvert_binary: str,
    network_plan: Any,
    output_dir: Path,
    overpass_url: str,
    place_report: Any,
    prefix: str,
    reference_source_way_scope: Any,
    reference_visual_detail_highway_classes: Any,
    reference_visual_detail_modal_way_tags: Any,
    retry_pause_seconds: float,
    service_permission_func: Callable[..., dict[str, Any]],
    service_permission_report: Any,
    should_build_reference_visual_detail: Any,
    source_osm_path: Path | None,
    timeout_seconds: float,
    vehicle_core_highway_classes: Any,
    reference_visual_detail_build_report: dict[str, Any],
    reference_visual_detail_net_file: Path | None,
    reference_visual_detail_service_permission_report: dict[str, Any],
    sumo_binary: str = "sumo",
) -> dict[str, Any]:
    reference_visual_detail_comparison_net_file = _WORKFLOW_UNSET
    reference_visual_detail_comparison_selection_reason = _WORKFLOW_UNSET
    reference_visual_detail_status = _WORKFLOW_UNSET
    visual_build_kwargs = _WORKFLOW_UNSET
    visual_source_osm_path = _WORKFLOW_UNSET
    visual_source_osm_value = _WORKFLOW_UNSET
    if should_build_reference_visual_detail:
        visual_source_osm_path = _reference_visual_source_osm_path(
            build_report,
            source_osm_path,
            reference_visual_detail_highway_classes,
            reference_visual_detail_modal_way_tags,
        )
        visual_source_osm_value = str(visual_source_osm_path) if visual_source_osm_path is not None else None
        if not visual_source_osm_value:
            visual_source_osm_value = None
        visual_build_kwargs: dict[str, Any] = {
            "bbox": bbox,
            "output_dir": output_dir,
            "prefix": f"{prefix}_reference_visual_detail",
            "source_osm_path": Path(str(visual_source_osm_value)) if visual_source_osm_value else None,
            "allowed_highways": reference_visual_detail_highway_classes,
            "allowed_way_ids": reference_source_way_scope,
            "historical_date": historical_date,
            "overpass_url": overpass_url,
            "timeout_seconds": timeout_seconds,
            "max_tile_area_km2": max_tile_area_km2,
            "max_retries": max_retries,
            "retry_pause_seconds": retry_pause_seconds,
            "netconvert_profile": "reference_visual_detail",
        }
        if _supports_keyword(build_func, "include_railway"):
            visual_build_kwargs["include_railway"] = bool(
                reference_visual_detail_modal_way_tags.get("railway")
            )
        if _supports_keyword(build_func, "allowed_railways"):
            visual_build_kwargs["allowed_railways"] = set(
                reference_visual_detail_modal_way_tags.get("railway", set())
            ) or None
        if _supports_keyword(build_func, "netconvert_binary"):
            visual_build_kwargs["netconvert_binary"] = netconvert_binary
        if _supports_keyword(build_func, "clip_source_ways_to_bbox"):
            visual_build_kwargs["clip_source_ways_to_bbox"] = clip_source_ways_to_bbox
        reference_visual_detail_build_report = build_func(
            **visual_build_kwargs,
        )
        if _build_gate_value(reference_visual_detail_build_report) not in {"pass", "review_required"}:
            return {
                "status": "fail",
                "claim_status": "construction-invalid",
                "area_input": cleaned_place_name or bbox,
                "area_resolution_status": area_status,
                **_candidate_fields(place_report),
                "user_confirmed_area": "yes" if area_status == "confirmed_by_user" else "confirmed_by_input",
                "network_plan_status": network_plan.get("network_plan_status", "confirmed"),
                "network_profile": network_plan.get("network_profile", ""),
                "reference_target": network_plan.get("reference_target", ""),
                "reference_net_file": network_plan.get("reference_net_file", ""),
                "network_detail_target": network_plan.get("network_detail_target", ""),
                "selected_highway_classes": network_plan.get("highway_classes", []),
                "vehicle_core_highway_classes": sorted(vehicle_core_highway_classes),
                "reference_visual_detail_highway_classes": sorted(reference_visual_detail_highway_classes),
                "reference_visual_detail_status": "failed",
                "network_plan": network_plan,
                "reference_policy": network_plan.get("reference_policy", {}),
                "build": build_report,
                "reference_visual_detail_build": reference_visual_detail_build_report,
                "service_passenger_permissions": service_permission_report,
                "gate_status": {
                    "area_confirmation": "pass",
                    "road_level_scope": "pass",
                    "network_build": _build_gate_value(build_report),
                    "reference_visual_detail": _build_gate_value(reference_visual_detail_build_report),
                    "tls_reality_audit": "not_started",
                    "connectivity": "not_started",
                    "routeability_audit": "not_started",
                    "netedit": "not_started",
                    "sumo_gui": "not_started",
                },
                "warnings": list(build_report.get("warnings", []))
                + list(reference_visual_detail_build_report.get("warnings", [])),
            }
        reference_visual_detail_net_file = Path(str(reference_visual_detail_build_report["net_file"]))
        reference_visual_detail_service_permission_report = service_permission_func(
            reference_visual_detail_net_file,
            policy=str(network_plan.get("service_passenger_policy", "sumo_default")),
            output_dir=output_dir / "reference_visual_detail_service_permissions",
            netconvert_binary=netconvert_binary, sumo_binary=sumo_binary, timeout_seconds=timeout_seconds,
        )
        if reference_visual_detail_service_permission_report.get("status") != "pass":
            return {
                "status": "fail",
                "claim_status": "construction-invalid",
                "area_input": cleaned_place_name or bbox,
                "area_resolution_status": area_status,
                **_candidate_fields(place_report),
                "user_confirmed_area": "yes" if area_status == "confirmed_by_user" else "confirmed_by_input",
                "network_plan_status": network_plan.get("network_plan_status", "confirmed"),
                "network_profile": network_plan.get("network_profile", ""),
                "reference_target": network_plan.get("reference_target", ""),
                "reference_net_file": network_plan.get("reference_net_file", ""),
                "network_detail_target": network_plan.get("network_detail_target", ""),
                "selected_highway_classes": network_plan.get("highway_classes", []),
                "vehicle_core_highway_classes": sorted(vehicle_core_highway_classes),
                "reference_visual_detail_highway_classes": sorted(reference_visual_detail_highway_classes),
                "reference_visual_detail_status": "failed",
                "network_plan": network_plan,
                "reference_policy": network_plan.get("reference_policy", {}),
                "build": build_report,
                "reference_visual_detail_build": reference_visual_detail_build_report,
                "service_passenger_permissions": service_permission_report,
                "reference_visual_detail_service_passenger_permissions": reference_visual_detail_service_permission_report,
                "gate_status": {
                    "area_confirmation": "pass",
                    "road_level_scope": "pass",
                    "network_build": _build_gate_value(build_report),
                    "reference_visual_detail": "fail",
                    "tls_reality_audit": "not_started",
                    "connectivity": "not_started",
                    "routeability_audit": "not_started",
                    "netedit": "not_started",
                    "sumo_gui": "not_started",
                },
                "warnings": list(build_report.get("warnings", []))
                + list(reference_visual_detail_build_report.get("warnings", []))
                + list(reference_visual_detail_service_permission_report.get("warnings", [])),
            }
        reference_visual_detail_net_file = Path(str(reference_visual_detail_service_permission_report.get("net_file") or reference_visual_detail_net_file))
        reference_visual_detail_status = "built"
        reference_visual_detail_comparison_net_file = reference_visual_detail_net_file
        reference_visual_detail_comparison_selection_reason = "raw_visual_detail"
    return {
        'reference_visual_detail_build_report': reference_visual_detail_build_report,
        'reference_visual_detail_comparison_net_file': reference_visual_detail_comparison_net_file,
        'reference_visual_detail_comparison_selection_reason': reference_visual_detail_comparison_selection_reason,
        'reference_visual_detail_net_file': reference_visual_detail_net_file,
        'reference_visual_detail_service_permission_report': reference_visual_detail_service_permission_report,
        'reference_visual_detail_status': reference_visual_detail_status,
    }


def _workflow_reference_matched_gate_section(
    *,
    command_runner: Callable[..., Any],
    net_file: Any,
    network_plan: Any,
    output_dir: Path,
    prefix: str,
    reference_net_file: Path | None,
    reference_scope_audit_func: Callable[..., dict[str, Any]],
    reference_visual_detail_net_file: Path | None,
    run_reference_scope_audit_after_build: bool,
    run_scope_pruning_after_build: bool,
    scope_pruning_func: Callable[..., dict[str, Any]],
    sumo_binary: str,
    timeout_seconds: float,
    reference_scope_audit_report: dict[str, Any] | None,
    reference_scope_candidate_net_file: Path | None,
    reference_scope_post_prune_audit_report: dict[str, Any] | None,
    reference_scope_pruning_promotion_report: dict[str, Any],
    reference_scope_pruning_report: dict[str, Any] | None,
    reference_scope_pruning_sumo_load_report: dict[str, Any] | None,
    reference_visual_detail_comparison_net_file: Path | None,
) -> dict[str, Any]:
    reference_scope_candidate_layer = _WORKFLOW_UNSET
    reference_visual_detail_comparison_selection_reason = _WORKFLOW_UNSET
    scope_variant_file = _WORKFLOW_UNSET
    scope_variant_value = _WORKFLOW_UNSET
    if (
        str(network_plan.get("network_profile", "")) == "reference_matched"
        and reference_net_file is not None
        and run_reference_scope_audit_after_build
    ):
        reference_scope_candidate_net_file = reference_visual_detail_comparison_net_file or reference_visual_detail_net_file or net_file
        reference_scope_candidate_layer = (
            "reference_visual_detail"
            if reference_visual_detail_comparison_net_file is not None or reference_visual_detail_net_file is not None
            else "vehicle_core"
        )
        reference_scope_audit_report = reference_scope_audit_func(
            reference_net_file=reference_net_file,
            candidate_net_file=reference_scope_candidate_net_file,
            output_dir=output_dir / "reference_scope_audit",
            prefix=f"{prefix}_reference_scope_audit",
        )
        if run_scope_pruning_after_build and _int_field(reference_scope_audit_report, "prune_candidate_count") > 0:
            reference_scope_pruning_report = scope_pruning_func(
                net_file=reference_scope_candidate_net_file,
                reference_scope_report=reference_scope_audit_report,
                output_dir=output_dir / "reference_scope_pruning",
                prefix=f"{prefix}_reference_scope_pruning",
                timeout_seconds=timeout_seconds,
            )
            scope_variant_value = str(
                reference_scope_pruning_report.get("scope_pruning_variant_file", "")
            )
            scope_variant_file = Path(scope_variant_value) if scope_variant_value else None
            if (
                reference_scope_pruning_report.get("status") == "pass"
                and scope_variant_file is not None
                and scope_variant_file.exists()
            ):
                reference_scope_pruning_sumo_load_report = _sumo_load_net(
                    scope_variant_file,
                    output_dir=output_dir / "reference_scope_pruning_sumo_load",
                    sumo_binary=sumo_binary,
                    timeout_seconds=timeout_seconds,
                    command_runner=command_runner,
                )
                reference_scope_post_prune_audit_report = reference_scope_audit_func(
                    reference_net_file=reference_net_file,
                    candidate_net_file=scope_variant_file,
                    output_dir=output_dir / "reference_scope_post_prune_audit",
                    prefix=f"{prefix}_reference_scope_post_prune_audit",
                )
                reference_scope_pruning_promotion_report = _scope_pruning_promotion_decision(
                    pruning_report=reference_scope_pruning_report,
                    post_scope_report=reference_scope_post_prune_audit_report,
                    sumo_load_report=reference_scope_pruning_sumo_load_report,
                    source_net_file=reference_scope_candidate_net_file,
                    variant_net_file=scope_variant_file,
                )
                reference_scope_pruning_report["scope_pruning_promotion_status"] = str(
                    reference_scope_pruning_promotion_report.get("status", "blocked")
                )
                reference_scope_pruning_report["scope_pruning_promotion_checks"] = reference_scope_pruning_promotion_report.get(
                    "checks", {}
                )
                if reference_scope_pruning_promotion_report.get("status") == "pass":
                    reference_visual_detail_comparison_net_file = scope_variant_file
                    reference_visual_detail_comparison_selection_reason = "reference_scope_pruning_promoted"
                    reference_scope_candidate_net_file = scope_variant_file
                    reference_scope_candidate_layer = "reference_visual_detail"
                    reference_scope_audit_report = reference_scope_post_prune_audit_report
    return {
        'reference_scope_audit_report': reference_scope_audit_report,
        'reference_scope_candidate_layer': reference_scope_candidate_layer,
        'reference_scope_candidate_net_file': reference_scope_candidate_net_file,
        'reference_scope_post_prune_audit_report': reference_scope_post_prune_audit_report,
        'reference_scope_pruning_promotion_report': reference_scope_pruning_promotion_report,
        'reference_scope_pruning_report': reference_scope_pruning_report,
        'reference_scope_pruning_sumo_load_report': reference_scope_pruning_sumo_load_report,
        'reference_visual_detail_comparison_net_file': reference_visual_detail_comparison_net_file,
        'reference_visual_detail_comparison_selection_reason': reference_visual_detail_comparison_selection_reason,
    }
