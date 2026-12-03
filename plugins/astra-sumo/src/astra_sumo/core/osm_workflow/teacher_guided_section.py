"""The teacher-guided repair stage of the OSM cleanup workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable


from .helpers import (
    _filter_teacher_guided_queue_to_mismatch_fields,
    _followup_reference_delta_structural_only,
    _teacher_guided_equivalent_approach_edge_map,
)

from .stages import (
    _movement_rebuild_mismatch_score,
    _movement_rebuild_reference_delta_promotion_decision,
    _restore_followup_internal_regressions,
    _run_teacher_guided_queue_replay,
    _sumo_load_net,
    _teacher_guided_queue_has_replay_candidates,
)
from .teacher_replay import run_final_direct_replay_candidates
from ._shared import _WORKFLOW_UNSET


def _workflow_teacher_guided_repair_section(
    *,
    command_runner: Callable[..., Any],
    netconvert_binary: str,
    output_dir: Path,
    prefix: str,
    reference_join_audit_func: Callable[..., dict[str, Any]],
    reference_join_audit_structural_only: bool,
    reference_net_file: Path | None,
    run_teacher_guided_repair_after_build: bool,
    sumo_binary: str,
    teacher_guided_direct_replay_func: Callable[..., dict[str, Any]],
    teacher_guided_plain_export_func: Callable[..., dict[str, Any]],
    teacher_guided_repair_max_ready_candidates: int | None,
    teacher_guided_repair_queue_func: Callable[..., dict[str, Any]],
    teacher_guided_repair_requires_reference_promotion: Any,
    teacher_guided_repair_run_func: Callable[..., dict[str, Any]],
    teacher_guided_seed_report: dict[str, Any] | None,
    timeout_seconds: float,
    topology_cluster_radius_m: float,
    topology_min_cluster_nodes: int,
    final_movement_rebuild_best_variant_file: Path | None,
    final_movement_rebuild_internal_regression_restore_promotion_report: dict[str, Any] | None,
    final_movement_rebuild_internal_regression_restore_reference_delta_report: dict[str, Any] | None,
    final_movement_rebuild_internal_regression_restore_report: dict[str, Any] | None,
    final_movement_rebuild_internal_regression_restore_sumo_load_report: dict[str, Any] | None,
    final_movement_rebuild_queue_report: dict[str, Any] | None,
    final_movement_rebuild_reference_delta_report: dict[str, Any] | None,
    final_movement_rebuild_reference_promotion_report: dict[str, Any],
    final_movement_rebuild_run_report: dict[str, Any] | None,
    final_movement_rebuild_sumo_load_report: dict[str, Any] | None,
    reference_join_post_teacher_audit_report: dict[str, Any] | None,
    reference_visual_detail_comparison_net_file: Path | None,
) -> dict[str, Any]:
    final_movement_direct_replay_best_variant_file = _WORKFLOW_UNSET
    final_movement_direct_replay_last_queue_report = _WORKFLOW_UNSET
    final_movement_direct_replay_reference_delta_report = _WORKFLOW_UNSET
    final_movement_direct_replay_reference_promotion_report = _WORKFLOW_UNSET
    final_movement_direct_replay_report = _WORKFLOW_UNSET
    final_movement_rebuild_plain_export_report = _WORKFLOW_UNSET
    reference_visual_detail_comparison_selection_reason = _WORKFLOW_UNSET
    current_direct_baseline_report = _WORKFLOW_UNSET
    current_direct_queue_report = _WORKFLOW_UNSET
    current_direct_source_net_file = _WORKFLOW_UNSET
    direct_delta_report = _WORKFLOW_UNSET
    direct_promotion_report = _WORKFLOW_UNSET
    direct_replay_report = _WORKFLOW_UNSET
    direct_variant_file = _WORKFLOW_UNSET
    final_movement_baseline_report = _WORKFLOW_UNSET
    final_movement_candidate_delta_report = _WORKFLOW_UNSET
    final_movement_candidate_file = _WORKFLOW_UNSET
    final_movement_edge_map = _WORKFLOW_UNSET
    final_movement_source_net_file = _WORKFLOW_UNSET
    iteration_label = _WORKFLOW_UNSET
    iteration_number = _WORKFLOW_UNSET
    max_final_direct_replay_iterations = _WORKFLOW_UNSET
    next_iteration_number = _WORKFLOW_UNSET
    restored_final_movement_file = _WORKFLOW_UNSET
    if (
        run_teacher_guided_repair_after_build
        and reference_net_file is not None
        and reference_visual_detail_comparison_net_file is not None
        and reference_join_post_teacher_audit_report is not None
        and _movement_rebuild_mismatch_score(reference_join_post_teacher_audit_report) > 0
    ):
        final_movement_source_net_file = reference_visual_detail_comparison_net_file
        final_movement_baseline_report = reference_join_post_teacher_audit_report
        final_movement_rebuild_queue_report = teacher_guided_repair_queue_func(
            teacher_net_file=reference_net_file,
            candidate_net_file=final_movement_source_net_file,
            reference_join_audit_report=final_movement_baseline_report,
            output_dir=output_dir / "final_movement_rebuild_queue",
            prefix=f"{prefix}_final_movement_rebuild",
            max_ready_candidates=teacher_guided_repair_max_ready_candidates,
        )
        final_movement_rebuild_queue_report = _filter_teacher_guided_queue_to_mismatch_fields(
            final_movement_rebuild_queue_report,
            final_movement_baseline_report,
            {"movement_signature_counts", "internal_function_counts"},
            output_dir=output_dir / "final_movement_rebuild_queue",
            prefix=f"{prefix}_final_movement_rebuild_movement_mismatches",
        )
        if _teacher_guided_queue_has_replay_candidates(final_movement_rebuild_queue_report):
            (
                final_movement_rebuild_plain_export_report,
                final_movement_rebuild_run_report,
                final_movement_rebuild_best_variant_file,
            ) = _run_teacher_guided_queue_replay(
                queue_report=final_movement_rebuild_queue_report,
                source_net_file=final_movement_source_net_file,
                plain_output_dir=output_dir / "final_movement_rebuild_plain",
                run_output_dir=output_dir / "final_movement_rebuild_execution",
                prefix=f"{prefix}_final_movement_rebuild",
                netconvert_binary=netconvert_binary,
                sumo_binary=sumo_binary,
                timeout_seconds=timeout_seconds,
                max_ready_candidates=teacher_guided_repair_max_ready_candidates,
                plain_export_func=teacher_guided_plain_export_func,
                repair_run_func=teacher_guided_repair_run_func,
            )
        if final_movement_rebuild_best_variant_file is not None:
            final_movement_rebuild_sumo_load_report = _sumo_load_net(
                final_movement_rebuild_best_variant_file,
                output_dir=output_dir / "final_movement_rebuild_sumo_load",
                sumo_binary=sumo_binary,
                timeout_seconds=timeout_seconds,
                command_runner=command_runner,
            )
            if final_movement_rebuild_sumo_load_report.get("status") == "pass":
                final_movement_edge_map = _teacher_guided_equivalent_approach_edge_map(
                    final_movement_rebuild_run_report
                )
                final_movement_rebuild_reference_delta_report = reference_join_audit_func(
                    reference_net_file=reference_net_file,
                    candidate_net_file=final_movement_rebuild_best_variant_file,
                    output_dir=output_dir / "final_movement_rebuild_reference_delta",
                    prefix=f"{prefix}_final_movement_rebuild_reference_delta",
                    candidate_cluster_radius_m=topology_cluster_radius_m,
                    candidate_min_cluster_nodes=topology_min_cluster_nodes,
                    structural_only=_followup_reference_delta_structural_only(
                        final_movement_baseline_report,
                        default=reference_join_audit_structural_only,
                    ),
                    equivalent_approach_edge_map=final_movement_edge_map,
                )
                final_movement_candidate_file = final_movement_rebuild_best_variant_file
                final_movement_candidate_delta_report = final_movement_rebuild_reference_delta_report
                final_movement_rebuild_internal_regression_restore_report = _restore_followup_internal_regressions(
                    baseline_delta_report=final_movement_baseline_report,
                    followup_delta_report=final_movement_rebuild_reference_delta_report,
                    baseline_net_file=final_movement_source_net_file,
                    followup_net_file=final_movement_rebuild_best_variant_file,
                    output_dir=output_dir / "final_movement_rebuild_internal_regression_restore",
                    prefix=f"{prefix}_final_movement_rebuild",
                )
                if final_movement_rebuild_internal_regression_restore_report.get("status") == "pass":
                    restored_final_movement_file = Path(
                        str(final_movement_rebuild_internal_regression_restore_report.get("restored_net_file", ""))
                    )
                    final_movement_rebuild_internal_regression_restore_sumo_load_report = _sumo_load_net(
                        restored_final_movement_file,
                        output_dir=output_dir / "final_movement_rebuild_internal_regression_restore_sumo_load",
                        sumo_binary=sumo_binary,
                        timeout_seconds=timeout_seconds,
                        command_runner=command_runner,
                    )
                    if final_movement_rebuild_internal_regression_restore_sumo_load_report.get("status") == "pass":
                        final_movement_rebuild_internal_regression_restore_reference_delta_report = (
                            reference_join_audit_func(
                                reference_net_file=reference_net_file,
                                candidate_net_file=restored_final_movement_file,
                                output_dir=output_dir
                                / "final_movement_rebuild_internal_regression_restore_reference_delta",
                                prefix=(
                                    f"{prefix}_final_movement_rebuild_internal_regression_restore_"
                                    "reference_delta"
                                ),
                                candidate_cluster_radius_m=topology_cluster_radius_m,
                                candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                structural_only=_followup_reference_delta_structural_only(
                                    final_movement_rebuild_reference_delta_report,
                                    default=reference_join_audit_structural_only,
                                ),
                                equivalent_approach_edge_map=final_movement_edge_map,
                            )
                        )
                        final_movement_rebuild_internal_regression_restore_promotion_report = (
                            _movement_rebuild_reference_delta_promotion_decision(
                                candidate_delta_report=(
                                    final_movement_rebuild_internal_regression_restore_reference_delta_report
                                ),
                                baseline_delta_report=final_movement_rebuild_reference_delta_report,
                                reason="final_movement_rebuild_internal_regressions_restored",
                            )
                        )
                        if final_movement_rebuild_internal_regression_restore_promotion_report.get("status") == "pass":
                            final_movement_candidate_file = restored_final_movement_file
                            final_movement_candidate_delta_report = (
                                final_movement_rebuild_internal_regression_restore_reference_delta_report
                            )
                final_movement_rebuild_reference_promotion_report = (
                    _movement_rebuild_reference_delta_promotion_decision(
                        candidate_delta_report=final_movement_candidate_delta_report,
                        baseline_delta_report=final_movement_baseline_report,
                        structural_guard_delta_report=(
                            teacher_guided_seed_report if teacher_guided_repair_requires_reference_promotion else None
                        ),
                        reason="final_movement_rebuild_promoted_by_reference_delta",
                    )
                )
                if final_movement_rebuild_reference_promotion_report.get("status") == "pass":
                    reference_visual_detail_comparison_net_file = final_movement_candidate_file
                    reference_visual_detail_comparison_selection_reason = str(
                        final_movement_rebuild_reference_promotion_report.get("reason", "")
                    )
                    reference_join_post_teacher_audit_report = final_movement_candidate_delta_report
            else:
                final_movement_rebuild_reference_promotion_report = {
                    "status": "blocked",
                    "reason": "sumo_load_not_pass",
                }

        if (
            final_movement_rebuild_reference_promotion_report.get("status") != "pass"
            and _teacher_guided_queue_has_replay_candidates(final_movement_rebuild_queue_report)
        ):
            current_direct_queue_report = final_movement_rebuild_queue_report
            final_movement_direct_replay_last_queue_report = current_direct_queue_report
            current_direct_source_net_file = final_movement_source_net_file
            current_direct_baseline_report = final_movement_baseline_report
            max_final_direct_replay_iterations = 4
            for iteration_number in range(1, max_final_direct_replay_iterations + 1):
                if not _teacher_guided_queue_has_replay_candidates(current_direct_queue_report):
                    break
                iteration_label = f"iteration_{iteration_number:03d}"
                (
                    direct_variant_file,
                    direct_delta_report,
                    direct_promotion_report,
                    direct_replay_report,
                ) = run_final_direct_replay_candidates(
                    current_direct_queue_report,
                    source_net_file=current_direct_source_net_file,
                    baseline_delta_report=current_direct_baseline_report,
                    iteration_label=iteration_label,
                    output_dir=output_dir,
                    prefix=prefix,
                    netconvert_binary=netconvert_binary,
                    sumo_binary=sumo_binary,
                    timeout_seconds=timeout_seconds,
                    command_runner=command_runner,
                    teacher_guided_direct_replay_func=teacher_guided_direct_replay_func,
                    reference_join_audit_func=reference_join_audit_func,
                    reference_join_audit_structural_only=reference_join_audit_structural_only,
                    reference_net_file=reference_net_file,
                    topology_cluster_radius_m=topology_cluster_radius_m,
                    topology_min_cluster_nodes=topology_min_cluster_nodes,
                    teacher_guided_seed_report=teacher_guided_seed_report,
                    teacher_guided_repair_requires_reference_promotion=teacher_guided_repair_requires_reference_promotion,
                )
                if direct_replay_report is not None:
                    final_movement_direct_replay_report = direct_replay_report
                if direct_delta_report is not None:
                    final_movement_direct_replay_reference_delta_report = direct_delta_report
                final_movement_direct_replay_reference_promotion_report = direct_promotion_report
                if direct_variant_file is None or direct_promotion_report.get("status") != "pass":
                    break
                final_movement_direct_replay_best_variant_file = direct_variant_file
                final_movement_rebuild_best_variant_file = direct_variant_file
                final_movement_rebuild_reference_delta_report = direct_delta_report
                final_movement_rebuild_reference_promotion_report = direct_promotion_report
                reference_visual_detail_comparison_net_file = direct_variant_file
                reference_visual_detail_comparison_selection_reason = str(direct_promotion_report.get("reason", ""))
                reference_join_post_teacher_audit_report = direct_delta_report
                if direct_delta_report is None or _movement_rebuild_mismatch_score(direct_delta_report) <= 0:
                    break
                next_iteration_number = iteration_number + 1
                current_direct_queue_report = teacher_guided_repair_queue_func(
                    teacher_net_file=reference_net_file,
                    candidate_net_file=direct_variant_file,
                    reference_join_audit_report=direct_delta_report,
                    output_dir=output_dir / f"final_movement_rebuild_queue_iteration_{next_iteration_number:03d}",
                    prefix=f"{prefix}_final_movement_rebuild_iteration_{next_iteration_number:03d}",
                    max_ready_candidates=teacher_guided_repair_max_ready_candidates,
                )
                current_direct_queue_report = _filter_teacher_guided_queue_to_mismatch_fields(
                    current_direct_queue_report,
                    direct_delta_report,
                    {"movement_signature_counts", "internal_function_counts"},
                    output_dir=output_dir / f"final_movement_rebuild_queue_iteration_{next_iteration_number:03d}",
                    prefix=(
                        f"{prefix}_final_movement_rebuild_iteration_{next_iteration_number:03d}_"
                        "movement_mismatches"
                    ),
                )
                final_movement_direct_replay_last_queue_report = current_direct_queue_report
                current_direct_source_net_file = direct_variant_file
                current_direct_baseline_report = direct_delta_report
    return {
        'final_movement_direct_replay_best_variant_file': final_movement_direct_replay_best_variant_file,
        'final_movement_direct_replay_last_queue_report': final_movement_direct_replay_last_queue_report,
        'final_movement_direct_replay_reference_delta_report': final_movement_direct_replay_reference_delta_report,
        'final_movement_direct_replay_reference_promotion_report': final_movement_direct_replay_reference_promotion_report,
        'final_movement_direct_replay_report': final_movement_direct_replay_report,
        'final_movement_rebuild_best_variant_file': final_movement_rebuild_best_variant_file,
        'final_movement_rebuild_internal_regression_restore_promotion_report': final_movement_rebuild_internal_regression_restore_promotion_report,
        'final_movement_rebuild_internal_regression_restore_reference_delta_report': final_movement_rebuild_internal_regression_restore_reference_delta_report,
        'final_movement_rebuild_internal_regression_restore_report': final_movement_rebuild_internal_regression_restore_report,
        'final_movement_rebuild_internal_regression_restore_sumo_load_report': final_movement_rebuild_internal_regression_restore_sumo_load_report,
        'final_movement_rebuild_plain_export_report': final_movement_rebuild_plain_export_report,
        'final_movement_rebuild_queue_report': final_movement_rebuild_queue_report,
        'final_movement_rebuild_reference_delta_report': final_movement_rebuild_reference_delta_report,
        'final_movement_rebuild_reference_promotion_report': final_movement_rebuild_reference_promotion_report,
        'final_movement_rebuild_run_report': final_movement_rebuild_run_report,
        'final_movement_rebuild_sumo_load_report': final_movement_rebuild_sumo_load_report,
        'reference_join_post_teacher_audit_report': reference_join_post_teacher_audit_report,
        'reference_visual_detail_comparison_net_file': reference_visual_detail_comparison_net_file,
        'reference_visual_detail_comparison_selection_reason': reference_visual_detail_comparison_selection_reason,
    }
