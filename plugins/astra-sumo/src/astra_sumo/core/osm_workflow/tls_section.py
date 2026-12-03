"""The TLS aggregation stage of the OSM cleanup workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping


from .helpers import (
    _low_vehicle_control_candidate_limits,
    _reference_visual_tls_guess_signal_distances,
    _tls_aggregation_preserves_controlled_connections,
    _tls_guess_signal_distance_label,
    _tls_representative_id_map,
)

from .stages import (
    _reference_delta_promotion_decision,
    _should_run_tls_aggregation,
    _sumo_load_net,
    _tls_connection_repair_promotion_decision,
    _tls_semantic_delta_score,
)
from ._shared import _WORKFLOW_UNSET


def _workflow_tls_aggregation_section(
    *,
    command_runner: Callable[..., Any],
    map_target_date: str | None,
    map_temporal_scope: str,
    network_plan: Any,
    osm_file: Any,
    output_dir: Path,
    prefix: str,
    reference_join_audit_func: Callable[..., dict[str, Any]],
    reference_net_file: Path | None,
    reference_visual_detail_net_file: Path | None,
    reference_visual_detail_tls_aggregation_candidates: list[dict[str, Any]],
    reference_visual_detail_tls_low_vehicle_control_candidates: list[dict[str, Any]],
    run_tls_aggregation_after_build: bool,
    sumo_binary: str,
    timeout_seconds: float,
    tls_aggregation_func: Callable[..., dict[str, Any]],
    tls_audit_func: Callable[..., dict[str, Any]],
    tls_connection_repair_func: Callable[..., dict[str, Any]],
    tls_low_vehicle_control_func: Callable[..., dict[str, Any]],
    tls_signal_grouping_func: Callable[..., dict[str, Any]],
    topology_cluster_radius_m: float,
    topology_min_cluster_nodes: int,
    reference_visual_detail_comparison_net_file: Path | None,
    reference_visual_detail_raw_reference_delta_report: dict[str, Any] | None,
    reference_visual_detail_tls_aggregation_reference_delta_report: dict[str, Any] | None,
    reference_visual_detail_tls_aggregation_reference_promotion_report: dict[str, Any],
    reference_visual_detail_tls_aggregation_report: dict[str, Any] | None,
    reference_visual_detail_tls_connection_repair_promotion_report: dict[str, Any],
    reference_visual_detail_tls_connection_repair_reference_delta_report: dict[str, Any] | None,
    reference_visual_detail_tls_connection_repair_report: dict[str, Any] | None,
    reference_visual_detail_tls_connection_repair_sumo_load_report: dict[str, Any] | None,
    reference_visual_detail_tls_low_vehicle_control_reference_promotion_report: dict[str, Any],
    reference_visual_detail_tls_report: dict[str, Any] | None,
    reference_visual_detail_tls_signal_grouping_reference_delta_report: dict[str, Any] | None,
    reference_visual_detail_tls_signal_grouping_reference_promotion_report: dict[str, Any],
    reference_visual_detail_tls_signal_grouping_report: dict[str, Any] | None,
    reference_visual_detail_tls_signal_grouping_sumo_load_report: dict[str, Any] | None,
    tls_aggregation_report: dict[str, Any] | None,
) -> dict[str, Any]:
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
    missing_shared_groups = _WORKFLOW_UNSET
    reference_visual_detail_comparison_selection_reason = _WORKFLOW_UNSET
    reference_visual_detail_tls_low_vehicle_control_reference_delta_report = _WORKFLOW_UNSET
    reference_visual_detail_tls_low_vehicle_control_report = _WORKFLOW_UNSET
    reference_visual_detail_tls_low_vehicle_control_sumo_load_report = _WORKFLOW_UNSET
    repair_variant_file = _WORKFLOW_UNSET
    repair_variant_value = _WORKFLOW_UNSET
    selected_low_vehicle_candidate = _WORKFLOW_UNSET
    signal_grouping_variant_file = _WORKFLOW_UNSET
    signal_grouping_variant_value = _WORKFLOW_UNSET
    if reference_visual_detail_net_file is not None and run_tls_aggregation_after_build:
        reference_visual_detail_tls_report = tls_audit_func(
            net_file=reference_visual_detail_net_file,
            output_dir=output_dir / "reference_visual_detail_tls_audit",
            prefix=f"{prefix}_reference_visual_detail_tls_audit",
            osm_file=osm_file,
            google_maps_temporal_scope=map_temporal_scope,
            google_maps_target_date=map_target_date,
        )
        if _should_run_tls_aggregation(reference_visual_detail_tls_report, tls_aggregation_func):
            reference_matched_tls_delta = (
                reference_net_file is not None and str(network_plan.get("network_profile", "")) == "reference_matched"
            )
            selected_tls_candidate: tuple[
                dict[str, Any],
                dict[str, Any] | None,
                dict[str, Any],
                Path,
            ] | None = None
            best_scored_tls_candidate: tuple[
                int,
                dict[str, Any],
                dict[str, Any],
                dict[str, Any],
                Path,
            ] | None = None
            first_tls_aggregation_report: dict[str, Any] | None = None
            rejected_controlled_connection_variant_file: Path | None = None
            tls_guess_signal_distances = _reference_visual_tls_guess_signal_distances(
                reference_net_file=reference_net_file,
                network_profile=str(network_plan.get("network_profile", "")),
            )
            for index, tls_guess_signals_dist_m in enumerate(tls_guess_signal_distances):
                candidate_label = _tls_guess_signal_distance_label(tls_guess_signals_dist_m)
                primary_candidate = index == 0
                aggregation_output_dir = (
                    output_dir / "reference_visual_detail_tls_aggregation"
                    if primary_candidate
                    else output_dir / f"reference_visual_detail_tls_aggregation_{candidate_label}"
                )
                aggregation_prefix = (
                    f"{prefix}_reference_visual_detail_tls_aggregation"
                    if primary_candidate
                    else f"{prefix}_reference_visual_detail_tls_aggregation_{candidate_label}"
                )
                tls_aggregation_report = tls_aggregation_func(
                    net_file=reference_visual_detail_net_file,
                    tls_audit_report=reference_visual_detail_tls_report,
                    output_dir=aggregation_output_dir,
                    prefix=aggregation_prefix,
                    timeout_seconds=timeout_seconds,
                    tls_guess_signals_dist_m=tls_guess_signals_dist_m,
                )
                if first_tls_aggregation_report is None:
                    first_tls_aggregation_report = tls_aggregation_report
                visual_tls_variant_value = tls_aggregation_report.get("tls_aggregation_variant_file", "")
                candidate_record: dict[str, Any] = {
                    "tls_guess_signals_dist_m": tls_guess_signals_dist_m,
                    "candidate_label": candidate_label,
                    "status": tls_aggregation_report.get("status", "fail"),
                    "tls_aggregation_status": tls_aggregation_report.get("tls_aggregation_status", "fail"),
                    "tls_aggregation_variant_file": visual_tls_variant_value,
                }
                netconvert_report = tls_aggregation_report.get("tls_aggregation_netconvert", {})
                if isinstance(netconvert_report, Mapping):
                    candidate_record["netconvert_returncode"] = netconvert_report.get("returncode")
                candidate_visual_tls_net_file = Path(str(visual_tls_variant_value)) if visual_tls_variant_value else None
                if (
                    tls_aggregation_report.get("status") == "pass"
                    and candidate_visual_tls_net_file is not None
                    and candidate_visual_tls_net_file.exists()
                ):
                    if reference_matched_tls_delta:
                        if reference_visual_detail_raw_reference_delta_report is None:
                            reference_visual_detail_raw_reference_delta_report = reference_join_audit_func(
                                reference_net_file=reference_net_file,
                                candidate_net_file=reference_visual_detail_net_file,
                                output_dir=output_dir / "reference_visual_detail_raw_reference_delta",
                                prefix=f"{prefix}_reference_visual_detail_raw_reference_delta",
                                candidate_cluster_radius_m=topology_cluster_radius_m,
                                candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                structural_only=True,
                            )
                        delta_output_dir = (
                            output_dir / "reference_visual_detail_tls_aggregation_reference_delta"
                            if primary_candidate
                            else output_dir / f"reference_visual_detail_tls_aggregation_reference_delta_{candidate_label}"
                        )
                        delta_prefix = (
                            f"{prefix}_reference_visual_detail_tls_aggregation_reference_delta"
                            if primary_candidate
                            else f"{prefix}_reference_visual_detail_tls_aggregation_reference_delta_{candidate_label}"
                        )
                        tls_aggregation_delta_report = reference_join_audit_func(
                            reference_net_file=reference_net_file,
                            candidate_net_file=candidate_visual_tls_net_file,
                            output_dir=delta_output_dir,
                            prefix=delta_prefix,
                            candidate_cluster_radius_m=topology_cluster_radius_m,
                            candidate_min_cluster_nodes=topology_min_cluster_nodes,
                            structural_only=True,
                        )
                        tls_aggregation_promotion_report = _reference_delta_promotion_decision(
                            candidate_delta_report=tls_aggregation_delta_report,
                            baseline_delta_report=reference_visual_detail_raw_reference_delta_report,
                            reason="tls_aggregation_promoted_by_reference_delta",
                        )
                        candidate_score = _tls_semantic_delta_score(tls_aggregation_delta_report)
                        candidate_record.update(
                            {
                                "reference_tls_semantic_delta_score": candidate_score,
                                "reference_delta_file": tls_aggregation_delta_report.get("summary_file", ""),
                                "reference_promotion_status": tls_aggregation_promotion_report.get("status", ""),
                            }
                        )
                        if best_scored_tls_candidate is None or candidate_score < best_scored_tls_candidate[0]:
                            best_scored_tls_candidate = (
                                candidate_score,
                                tls_aggregation_report,
                                tls_aggregation_delta_report,
                                tls_aggregation_promotion_report,
                                candidate_visual_tls_net_file,
                            )
                        if tls_aggregation_promotion_report.get("status") == "pass" and (
                            selected_tls_candidate is None
                            or candidate_score
                            < _tls_semantic_delta_score(selected_tls_candidate[1])
                        ):
                            selected_tls_candidate = (
                                tls_aggregation_report,
                                tls_aggregation_delta_report,
                                tls_aggregation_promotion_report,
                                candidate_visual_tls_net_file,
                            )
                    elif _tls_aggregation_preserves_controlled_connections(tls_aggregation_report):
                        selected_tls_candidate = (
                            tls_aggregation_report,
                            None,
                            {
                                "status": "pass",
                                "reason": "tls_aggregation_preserved_controlled_connections",
                            },
                            candidate_visual_tls_net_file,
                        )
                        candidate_record["reference_promotion_status"] = "not_applicable"
                        reference_visual_detail_tls_aggregation_candidates.append(candidate_record)
                        break
                    else:
                        rejected_controlled_connection_variant_file = candidate_visual_tls_net_file
                reference_visual_detail_tls_aggregation_candidates.append(candidate_record)

            if selected_tls_candidate is not None:
                (
                    reference_visual_detail_tls_aggregation_report,
                    reference_visual_detail_tls_aggregation_reference_delta_report,
                    reference_visual_detail_tls_aggregation_reference_promotion_report,
                    candidate_visual_tls_net_file,
                ) = selected_tls_candidate
                reference_visual_detail_comparison_net_file = candidate_visual_tls_net_file
                reference_visual_detail_comparison_selection_reason = str(
                    reference_visual_detail_tls_aggregation_reference_promotion_report.get("reason", "")
                )
            elif best_scored_tls_candidate is not None:
                (
                    _best_tls_score,
                    reference_visual_detail_tls_aggregation_report,
                    reference_visual_detail_tls_aggregation_reference_delta_report,
                    reference_visual_detail_tls_aggregation_reference_promotion_report,
                    candidate_visual_tls_net_file,
                ) = best_scored_tls_candidate
                reference_visual_detail_comparison_net_file = candidate_visual_tls_net_file
                reference_visual_detail_comparison_selection_reason = (
                    "tls_aggregation_rejected_controlled_connection_regression"
                )
            else:
                reference_visual_detail_tls_aggregation_report = first_tls_aggregation_report
                candidate_visual_tls_net_file = rejected_controlled_connection_variant_file
                if rejected_controlled_connection_variant_file is not None:
                    reference_visual_detail_comparison_selection_reason = (
                        "tls_aggregation_rejected_controlled_connection_regression"
                    )

            if (
                selected_tls_candidate is not None
                and reference_visual_detail_tls_aggregation_reference_delta_report is not None
            ):
                missing_counts = reference_visual_detail_tls_aggregation_reference_delta_report.get(
                    "network_structural_missing_counts", {}
                )
                missing_shared_groups = int(missing_counts.get("tls_shared_linkindex_group_count", 0) or 0)
                if missing_shared_groups > 0:
                    reference_visual_detail_tls_signal_grouping_report = tls_signal_grouping_func(
                        source_net_file=candidate_visual_tls_net_file,
                        output_dir=output_dir / "reference_visual_detail_tls_signal_grouping",
                        prefix=f"{prefix}_reference_visual_detail_tls_signal_grouping",
                        max_shared_linkindex_groups=missing_shared_groups,
                    )
                    signal_grouping_variant_value = reference_visual_detail_tls_signal_grouping_report.get(
                        "tls_signal_grouping_variant_file", ""
                    )
                    signal_grouping_variant_file = (
                        Path(str(signal_grouping_variant_value)) if signal_grouping_variant_value else None
                    )
                    if signal_grouping_variant_file is not None and signal_grouping_variant_file.exists():
                        reference_visual_detail_tls_signal_grouping_sumo_load_report = _sumo_load_net(
                            signal_grouping_variant_file,
                            output_dir=output_dir / "reference_visual_detail_tls_signal_grouping",
                            sumo_binary=sumo_binary,
                            timeout_seconds=timeout_seconds,
                            command_runner=command_runner,
                        )
                        if reference_visual_detail_tls_signal_grouping_sumo_load_report.get("status") == "pass":
                            reference_visual_detail_tls_signal_grouping_reference_delta_report = (
                                reference_join_audit_func(
                                    reference_net_file=reference_net_file,
                                    candidate_net_file=signal_grouping_variant_file,
                                    output_dir=output_dir
                                    / "reference_visual_detail_tls_signal_grouping_reference_delta",
                                    prefix=f"{prefix}_reference_visual_detail_tls_signal_grouping_reference_delta",
                                    candidate_cluster_radius_m=topology_cluster_radius_m,
                                    candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                    structural_only=True,
                                )
                            )
                            reference_visual_detail_tls_signal_grouping_reference_promotion_report = (
                                _reference_delta_promotion_decision(
                                    candidate_delta_report=reference_visual_detail_tls_signal_grouping_reference_delta_report,
                                    baseline_delta_report=reference_visual_detail_tls_aggregation_reference_delta_report,
                                    reason="tls_signal_grouping_promoted_by_reference_delta",
                                )
                            )
                        else:
                            reference_visual_detail_tls_signal_grouping_reference_promotion_report = {
                                "status": "blocked",
                                "reason": "sumo_load_not_pass",
                            }
                        if (
                            reference_visual_detail_tls_signal_grouping_reference_promotion_report.get("status")
                            == "pass"
                        ):
                            reference_visual_detail_comparison_net_file = signal_grouping_variant_file
                            reference_visual_detail_comparison_selection_reason = str(
                                reference_visual_detail_tls_signal_grouping_reference_promotion_report.get(
                                    "reason", ""
                                )
                            )
            low_vehicle_baseline_delta_report = (
                reference_visual_detail_tls_signal_grouping_reference_delta_report
                if reference_visual_detail_tls_signal_grouping_reference_promotion_report.get("status") == "pass"
                else reference_visual_detail_tls_aggregation_reference_delta_report
            )
            low_vehicle_source_net_file = reference_visual_detail_comparison_net_file
            if (
                low_vehicle_source_net_file is not None
                and low_vehicle_baseline_delta_report is not None
                and reference_matched_tls_delta
            ):
                low_vehicle_queue = low_vehicle_baseline_delta_report.get("tls_control_review_queue", [])
                selected_low_vehicle_candidate: tuple[
                    int,
                    dict[str, Any],
                    dict[str, Any],
                    dict[str, Any],
                    dict[str, Any],
                    Path,
                ] | None = None
                for low_vehicle_limit in _low_vehicle_control_candidate_limits(low_vehicle_baseline_delta_report):
                    low_vehicle_label = str(low_vehicle_limit["label"])
                    low_vehicle_output_dir = output_dir / f"reference_visual_detail_tls_low_vehicle_control_{low_vehicle_label}"
                    low_vehicle_report = tls_low_vehicle_control_func(
                        source_net_file=low_vehicle_source_net_file,
                        tls_control_review_queue=low_vehicle_queue,
                        output_dir=low_vehicle_output_dir,
                        prefix=f"{prefix}_reference_visual_detail_tls_low_vehicle_control_{low_vehicle_label}",
                        max_removed_controlled_connections=low_vehicle_limit["max_removed_controlled_connections"],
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
                    low_vehicle_variant_value = low_vehicle_report.get("tls_low_vehicle_control_variant_file", "")
                    low_vehicle_variant_file = Path(str(low_vehicle_variant_value)) if low_vehicle_variant_value else None
                    if low_vehicle_variant_file is not None and low_vehicle_variant_file.exists():
                        low_vehicle_sumo_load_report = _sumo_load_net(
                            low_vehicle_variant_file,
                            output_dir=low_vehicle_output_dir,
                            sumo_binary=sumo_binary,
                            timeout_seconds=timeout_seconds,
                            command_runner=command_runner,
                        )
                        low_vehicle_candidate_record["sumo_load_status"] = low_vehicle_sumo_load_report.get(
                            "status", "fail"
                        )
                        if low_vehicle_sumo_load_report.get("status") == "pass":
                            low_vehicle_delta_report = reference_join_audit_func(
                                reference_net_file=reference_net_file,
                                candidate_net_file=low_vehicle_variant_file,
                                output_dir=output_dir
                                / f"reference_visual_detail_tls_low_vehicle_control_reference_delta_{low_vehicle_label}",
                                prefix=f"{prefix}_reference_visual_detail_tls_low_vehicle_control_reference_delta_{low_vehicle_label}",
                                candidate_cluster_radius_m=topology_cluster_radius_m,
                                candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                structural_only=True,
                            )
                            low_vehicle_promotion_report = _reference_delta_promotion_decision(
                                candidate_delta_report=low_vehicle_delta_report,
                                baseline_delta_report=low_vehicle_baseline_delta_report,
                                reason="tls_low_vehicle_control_promoted_by_reference_delta",
                            )
                            low_vehicle_score = _tls_semantic_delta_score(low_vehicle_delta_report)
                            low_vehicle_candidate_record.update(
                                {
                                    "reference_tls_semantic_delta_score": low_vehicle_score,
                                    "reference_delta_file": low_vehicle_delta_report.get("summary_file", ""),
                                    "reference_promotion_status": low_vehicle_promotion_report.get("status", ""),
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
                    reference_visual_detail_tls_low_vehicle_control_candidates.append(low_vehicle_candidate_record)
                if selected_low_vehicle_candidate is not None:
                    (
                        _low_vehicle_score,
                        reference_visual_detail_tls_low_vehicle_control_report,
                        reference_visual_detail_tls_low_vehicle_control_sumo_load_report,
                        reference_visual_detail_tls_low_vehicle_control_reference_delta_report,
                        reference_visual_detail_tls_low_vehicle_control_reference_promotion_report,
                        low_vehicle_variant_file,
                    ) = selected_low_vehicle_candidate
                    reference_visual_detail_comparison_net_file = low_vehicle_variant_file
                    reference_visual_detail_comparison_selection_reason = str(
                        reference_visual_detail_tls_low_vehicle_control_reference_promotion_report.get("reason", "")
                    )
            if candidate_visual_tls_net_file is not None and reference_matched_tls_delta:
                tls_id_map = (
                    {}
                    if reference_visual_detail_tls_aggregation_reference_promotion_report.get("status") == "pass"
                    else _tls_representative_id_map(reference_visual_detail_tls_aggregation_report or {})
                )
                if tls_id_map:
                    reference_visual_detail_tls_connection_repair_report = tls_connection_repair_func(
                        source_net_file=reference_visual_detail_net_file,
                        candidate_net_file=candidate_visual_tls_net_file,
                        output_dir=output_dir / "reference_visual_detail_tls_connection_repair",
                        prefix=f"{prefix}_reference_visual_detail_tls_connection_repair",
                        tls_id_map=tls_id_map,
                        copy_unmapped_tls=False,
                        require_target_link_index_capacity=True,
                        pad_mapped_tllogic_capacity=True,
                        add_green_phases_for_padded_links=True,
                        add_yellow_phases_for_generated_green=True,
                    )
                    repair_variant_value = reference_visual_detail_tls_connection_repair_report.get(
                        "variant_file", ""
                    )
                    repair_variant_file = Path(str(repair_variant_value)) if repair_variant_value else None
                    if repair_variant_file is not None and repair_variant_file.exists():
                        reference_visual_detail_tls_connection_repair_sumo_load_report = _sumo_load_net(
                            repair_variant_file,
                            output_dir=output_dir / "reference_visual_detail_tls_connection_repair",
                            sumo_binary=sumo_binary,
                            timeout_seconds=timeout_seconds,
                            command_runner=command_runner,
                        )
                        reference_visual_detail_tls_connection_repair_reference_delta_report = (
                            reference_join_audit_func(
                                reference_net_file=reference_net_file,
                                candidate_net_file=repair_variant_file,
                                output_dir=output_dir
                                / "reference_visual_detail_tls_connection_repair_reference_delta",
                                prefix=f"{prefix}_reference_visual_detail_tls_connection_repair_reference_delta",
                                candidate_cluster_radius_m=topology_cluster_radius_m,
                                candidate_min_cluster_nodes=topology_min_cluster_nodes,
                                structural_only=True,
                            )
                        )
                    reference_visual_detail_tls_connection_repair_promotion_report = (
                        _tls_connection_repair_promotion_decision(
                            repair_report=reference_visual_detail_tls_connection_repair_report,
                            sumo_load_report=reference_visual_detail_tls_connection_repair_sumo_load_report,
                            repair_delta_report=reference_visual_detail_tls_connection_repair_reference_delta_report,
                            rejected_delta_report=reference_visual_detail_tls_aggregation_reference_delta_report,
                        )
                    )
                    if (
                        reference_visual_detail_tls_connection_repair_promotion_report.get("status") == "pass"
                        and repair_variant_file is not None
                    ):
                        reference_visual_detail_comparison_net_file = repair_variant_file
                        reference_visual_detail_comparison_selection_reason = str(
                            reference_visual_detail_tls_connection_repair_promotion_report.get("reason", "")
                        )
    return {
        'low_vehicle_candidate_record': low_vehicle_candidate_record,
        'low_vehicle_delta_report': low_vehicle_delta_report,
        'low_vehicle_label': low_vehicle_label,
        'low_vehicle_limit': low_vehicle_limit,
        'low_vehicle_output_dir': low_vehicle_output_dir,
        'low_vehicle_promotion_report': low_vehicle_promotion_report,
        'low_vehicle_report': low_vehicle_report,
        'low_vehicle_score': low_vehicle_score,
        'low_vehicle_sumo_load_report': low_vehicle_sumo_load_report,
        'low_vehicle_variant_file': low_vehicle_variant_file,
        'low_vehicle_variant_value': low_vehicle_variant_value,
        'missing_shared_groups': missing_shared_groups,
        'reference_visual_detail_comparison_net_file': reference_visual_detail_comparison_net_file,
        'reference_visual_detail_comparison_selection_reason': reference_visual_detail_comparison_selection_reason,
        'reference_visual_detail_raw_reference_delta_report': reference_visual_detail_raw_reference_delta_report,
        'reference_visual_detail_tls_aggregation_reference_delta_report': reference_visual_detail_tls_aggregation_reference_delta_report,
        'reference_visual_detail_tls_aggregation_reference_promotion_report': reference_visual_detail_tls_aggregation_reference_promotion_report,
        'reference_visual_detail_tls_aggregation_report': reference_visual_detail_tls_aggregation_report,
        'reference_visual_detail_tls_connection_repair_promotion_report': reference_visual_detail_tls_connection_repair_promotion_report,
        'reference_visual_detail_tls_connection_repair_reference_delta_report': reference_visual_detail_tls_connection_repair_reference_delta_report,
        'reference_visual_detail_tls_connection_repair_report': reference_visual_detail_tls_connection_repair_report,
        'reference_visual_detail_tls_connection_repair_sumo_load_report': reference_visual_detail_tls_connection_repair_sumo_load_report,
        'reference_visual_detail_tls_low_vehicle_control_reference_delta_report': reference_visual_detail_tls_low_vehicle_control_reference_delta_report,
        'reference_visual_detail_tls_low_vehicle_control_reference_promotion_report': reference_visual_detail_tls_low_vehicle_control_reference_promotion_report,
        'reference_visual_detail_tls_low_vehicle_control_report': reference_visual_detail_tls_low_vehicle_control_report,
        'reference_visual_detail_tls_low_vehicle_control_sumo_load_report': reference_visual_detail_tls_low_vehicle_control_sumo_load_report,
        'reference_visual_detail_tls_report': reference_visual_detail_tls_report,
        'reference_visual_detail_tls_signal_grouping_reference_delta_report': reference_visual_detail_tls_signal_grouping_reference_delta_report,
        'reference_visual_detail_tls_signal_grouping_reference_promotion_report': reference_visual_detail_tls_signal_grouping_reference_promotion_report,
        'reference_visual_detail_tls_signal_grouping_report': reference_visual_detail_tls_signal_grouping_report,
        'reference_visual_detail_tls_signal_grouping_sumo_load_report': reference_visual_detail_tls_signal_grouping_sumo_load_report,
        'repair_variant_file': repair_variant_file,
        'repair_variant_value': repair_variant_value,
        'selected_low_vehicle_candidate': selected_low_vehicle_candidate,
        'signal_grouping_variant_file': signal_grouping_variant_file,
        'signal_grouping_variant_value': signal_grouping_variant_value,
        'tls_aggregation_report': tls_aggregation_report,
    }
