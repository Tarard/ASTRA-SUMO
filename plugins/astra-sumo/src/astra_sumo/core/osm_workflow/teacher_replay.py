"""Direct replay of teacher junctions and scoped TLS cell batches for the OSM cleanup workflow."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Mapping

from ..command_runner import run_command
from ..junction.junction_rebuild_candidate import (
    _stage_file,
    build_shared_teacher_tls_controller_replay_plan,
    build_scoped_teacher_tls_cell_replay_plan,
    _restore_false_traffic_light_junction_types,
    _restore_replayed_geometry_attrs,
    restore_off_scope_netconvert_artifacts,
    restore_teacher_tls_connection_semantics_after_normalize,
    restore_scoped_pedestrian_internal_semantics_after_normalize,
    write_scoped_teacher_tls_cell_replay_net,
    write_shared_teacher_tls_controller_replay_net,
    write_teacher_target_internal_replay_net,
    write_teacher_tllogic_net,
)
from ..junction.junction_teacher_model import extract_teacher_junction_model
from ..junction.junction_connection_audit import (
    compare_shared_tls_via_path_semantics,
    compare_tls_via_path_semantics,
)

from .helpers import (
    _followup_reference_delta_structural_only,
    _hash_scoped_tls_batch_artifacts,
    _int_field,
    _queue_path_value,
    _safe_path_part,
    _scoped_tls_batch_artifact_paths,
    _teacher_tls_has_multiple_internal_owners,
)

from .stages import (
    _movement_rebuild_mismatch_score,
    _movement_rebuild_reference_delta_promotion_decision,
    _normalize_sumo_net,
    _run_tls_movement_routeability_smoke,
    _sumo_load_net,
    _teacher_guided_queue_has_replay_candidates,
    _tls_semantic_delta_score,
    _total_structural_delta_score,
)


def _run_direct_local_teacher_replay(
    *,
    queue_report: dict[str, Any] | None,
    source_net_file: Path,
    output_dir: Path,
    prefix: str,
    netconvert_binary: str,
    sumo_binary: str,
    timeout_seconds: float,
    command_runner: Callable[..., Any],
    shared_controller_source_net_file: Path | None = None,
) -> dict[str, Any]:
    if not _teacher_guided_queue_has_replay_candidates(queue_report):
        return {"status": "skipped", "reason": "no_replay_candidates", "variant_reports": []}
    teacher_net_file = _queue_path_value(queue_report, "teacher_net_file")
    if teacher_net_file is None or not teacher_net_file.exists():
        return {"status": "blocked", "reason": "teacher_net_file_missing", "variant_reports": []}
    if not source_net_file.exists():
        return {"status": "blocked", "reason": "source_net_file_missing", "variant_reports": []}

    output_dir.mkdir(parents=True, exist_ok=True)
    candidates = [
        candidate for candidate in queue_report.get("repair_candidates", []) or [] if isinstance(candidate, Mapping)
    ]
    variant_reports: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates, start=1):
        tls_candidate_junction_id = str(candidate.get("tls_candidate_tl_id", "")).strip()
        tls_candidate_junction_ids = {
            str(item)
            for item in candidate.get("tls_candidate_junction_ids", []) or []
            if str(item)
        }
        scoped_candidate = bool(tls_candidate_junction_id and len(tls_candidate_junction_ids) > 1)
        candidate_status = str(candidate.get("candidate_status", ""))
        if candidate_status != "ready_for_teacher_guided_variant" and not (
            scoped_candidate and candidate_status == "needs_expanded_rebuild_scope"
        ):
            continue
        junction_id = str(
            tls_candidate_junction_id
            or candidate.get("junction_id")
            or candidate.get("candidate_junction_id")
            or candidate.get("candidate_id")
            or ""
        ).strip()
        teacher_junction_id = str(
            candidate.get("tls_reference_tl_id")
            or candidate.get("reference_id")
            or candidate.get("teacher_junction_id")
            or ""
        ).strip()
        teacher_junction_id = teacher_junction_id or junction_id
        edge_map_value = candidate.get("edge_map", {})
        edge_map = {str(key): str(value) for key, value in edge_map_value.items()} if isinstance(edge_map_value, Mapping) else {}
        scoped_plan: dict[str, Any] | None = None
        shared_controller_plan: dict[str, Any] | None = None
        shared_controller_candidate = False
        candidate_source_net_file = source_net_file
        candidate_shared_source = str(candidate.get("shared_controller_candidate_net_file", "")).strip()
        candidate_has_shared_controller = _teacher_tls_has_multiple_internal_owners(
            teacher_net_file=teacher_net_file,
            teacher_junction_id=teacher_junction_id,
        )
        if candidate_shared_source and candidate_has_shared_controller:
            candidate_shared_source_file = Path(candidate_shared_source)
            if candidate_shared_source_file.exists():
                candidate_source_net_file = candidate_shared_source_file
        elif (
            candidate_status == "needs_expanded_rebuild_scope"
            and candidate_has_shared_controller
            and shared_controller_source_net_file is not None
            and shared_controller_source_net_file.exists()
        ):
            candidate_source_net_file = shared_controller_source_net_file
        collapse_junction_ids: set[str] = set()
        junction_map: dict[str, str] = {}
        if scoped_candidate:
            approach_pairs = [
                dict(item)
                for item in candidate.get("tls_approach_pairs", []) or []
                if isinstance(item, Mapping)
            ]
            if (
                candidate_source_net_file != source_net_file
                and candidate_status == "needs_expanded_rebuild_scope"
            ):
                shared_controller_plan = build_shared_teacher_tls_controller_replay_plan(
                    candidate_net_file=candidate_source_net_file,
                    teacher_net_file=teacher_net_file,
                    teacher_controller_id=teacher_junction_id,
                    candidate_controller_id=junction_id,
                    candidate_junction_ids=tls_candidate_junction_ids,
                    approach_pairs=approach_pairs,
                    collapse_junction_ids=tls_candidate_junction_ids,
                )
                if shared_controller_plan.get("status") == "pass":
                    shared_controller_candidate = True
                    edge_map = {
                        str(key): str(value)
                        for key, value in (shared_controller_plan.get("edge_map", {}) or {}).items()
                        if str(key) and str(value)
                    }
                    collapse_junction_ids = {
                        str(item)
                        for item in shared_controller_plan.get("candidate_junction_ids", []) or []
                        if str(item)
                    }
                    junction_map = {
                        str(key): str(value)
                        for key, value in (shared_controller_plan.get("junction_map", {}) or {}).items()
                        if str(key) and str(value)
                    }
                else:
                    variant_report = {
                        "candidate_index": index,
                        "junction_id": junction_id,
                        "teacher_junction_id": teacher_junction_id,
                        "shared_controller_replay_plan": shared_controller_plan,
                        "status": "blocked",
                        "reason": "shared_controller_replay_plan_not_pass",
                    }
                    variant_reports.append(variant_report)
                    continue
            else:
                scoped_plan = build_scoped_teacher_tls_cell_replay_plan(
                    candidate_net_file=candidate_source_net_file,
                    teacher_net_file=teacher_net_file,
                    teacher_junction_id=teacher_junction_id,
                    candidate_junction_id=junction_id,
                    candidate_junction_ids=tls_candidate_junction_ids,
                    approach_pairs=approach_pairs,
                )
                if scoped_plan.get("status") == "pass":
                    edge_map = {
                        str(key): str(value)
                        for key, value in (scoped_plan.get("edge_map", {}) or {}).items()
                        if str(key) and str(value)
                    }
                    collapse_junction_ids = {
                        str(item)
                        for item in scoped_plan.get("candidate_junction_ids", []) or []
                        if str(item)
                    }
                    junction_map = {
                        str(key): str(value)
                        for key, value in (scoped_plan.get("junction_map", {}) or {}).items()
                        if str(key) and str(value)
                    }
                elif candidate_status == "needs_expanded_rebuild_scope":
                    variant_report = {
                        "candidate_index": index,
                        "junction_id": junction_id,
                        "teacher_junction_id": teacher_junction_id,
                        "scoped_tls_cell_plan": scoped_plan,
                        "status": "blocked",
                        "reason": "scoped_tls_cell_plan_not_pass",
                    }
                    variant_reports.append(variant_report)
                    continue
            if candidate_status == "needs_expanded_rebuild_scope" and not shared_controller_candidate and scoped_plan is None:
                variant_report = {
                    "candidate_index": index,
                    "junction_id": junction_id,
                    "teacher_junction_id": teacher_junction_id,
                    "shared_controller_candidate_source_net_file": str(candidate_source_net_file),
                    "status": "blocked",
                    "reason": "shared_controller_candidate_source_missing",
                }
                variant_reports.append(variant_report)
                continue
        if not junction_id:
            variant_report = {
                "candidate_index": index,
                "junction_id": junction_id,
                "teacher_junction_id": teacher_junction_id,
                "status": "blocked",
                "reason": "junction_id_missing",
            }
            variant_reports.append(variant_report)
            continue
        variant_dir = output_dir / f"candidate_{index:03d}_{_safe_path_part(junction_id)}"
        variant_report: dict[str, Any] = {
            "candidate_index": index,
            "junction_id": junction_id,
            "teacher_junction_id": teacher_junction_id,
            "scoped_tls_cell": scoped_candidate,
            "candidate_source_net_file": str(candidate_source_net_file),
            "shared_controller_candidate": shared_controller_candidate,
        }
        if scoped_plan is not None:
            variant_report["scoped_tls_cell_plan"] = scoped_plan
        if shared_controller_plan is not None:
            variant_report["shared_controller_replay_plan"] = shared_controller_plan
        if not edge_map:
            variant_report.update({"status": "blocked", "reason": "edge_map_missing"})
            variant_reports.append(variant_report)
            continue

        replay_prefix = f"{prefix}_candidate_{index:03d}"
        replay_file = _stage_file(variant_dir, replay_prefix, "target_internal_replay.net.xml")
        if shared_controller_candidate and shared_controller_plan is not None:
            replay_report = write_shared_teacher_tls_controller_replay_net(
                candidate_net_file=candidate_source_net_file,
                teacher_net_file=teacher_net_file,
                output_file=replay_file,
                candidate_controller_id=junction_id,
                teacher_controller_id=teacher_junction_id,
                owner_map={
                    str(key): str(value)
                    for key, value in (shared_controller_plan.get("owner_map", {}) or {}).items()
                    if str(key) and str(value)
                },
                edge_map=edge_map,
                junction_map=junction_map,
                collapse_junction_ids=collapse_junction_ids,
            )
        elif scoped_candidate and scoped_plan is not None and scoped_plan.get("status") == "pass":
            replay_report = write_scoped_teacher_tls_cell_replay_net(
                candidate_net_file=candidate_source_net_file,
                teacher_net_file=teacher_net_file,
                output_file=replay_file,
                junction_id=junction_id,
                teacher_junction_id=teacher_junction_id,
                edge_map=edge_map,
                collapse_junction_ids=collapse_junction_ids,
                junction_map=junction_map,
            )
        else:
            replay_report = write_teacher_target_internal_replay_net(
                candidate_net_file=candidate_source_net_file,
                teacher_net_file=teacher_net_file,
                output_file=replay_file,
                junction_id=junction_id,
                teacher_junction_id=teacher_junction_id,
                edge_map=edge_map,
            )
        variant_report["target_internal_replay"] = replay_report
        if replay_report.get("status") != "pass":
            variant_report.update({"status": "blocked", "reason": "target_internal_replay_not_pass"})
            variant_reports.append(variant_report)
            continue
        if scoped_candidate:
            base_replay_report = replay_report.get("base_replay_report", {})
            ignored_off_scope_tls_connections = (
                int(base_replay_report.get("ignored_off_scope_tls_connection_count", 0) or 0)
                if isinstance(base_replay_report, Mapping)
                else 0
            )
            shared_controlled_connection_count = (
                int(replay_report.get("teacher_controlled_connection_count", 0) or 0)
                if shared_controller_candidate
                else 0
            )
            variant_report["scoped_tls_replay_coverage"] = {
                "status": "pass"
                if ignored_off_scope_tls_connections == 0
                and (not shared_controller_candidate or shared_controlled_connection_count > 0)
                else "blocked",
                "ignored_off_scope_tls_connection_count": ignored_off_scope_tls_connections,
                "shared_controller_teacher_controlled_connection_count": shared_controlled_connection_count,
                "ignored_off_scope_tls_connections": list(
                    base_replay_report.get("ignored_off_scope_tls_connections", []) or []
                )
                if isinstance(base_replay_report, Mapping)
                else [],
                "policy": "all teacher-controlled movements must remain in the scoped candidate before TLS restore",
            }
            if ignored_off_scope_tls_connections or (
                shared_controller_candidate and shared_controlled_connection_count == 0
            ):
                variant_report.update(
                    {
                        "status": "blocked",
                        "reason": "scoped_tls_teacher_connections_off_scope",
                    }
                )
                variant_reports.append(variant_report)
                continue

        teacher_model = extract_teacher_junction_model(teacher_net_file, teacher_junction_id)
        tllogic_file = _stage_file(variant_dir, replay_prefix, "teacher_tllogic.net.xml")
        tllogic_report = write_teacher_tllogic_net(
            candidate_net_file=replay_file,
            output_file=tllogic_file,
            junction_id=junction_id,
            teacher_model=teacher_model,
        )
        variant_report["tl_logic"] = tllogic_report
        if tllogic_report.get("status") != "pass":
            variant_report.update({"status": "blocked", "reason": "teacher_tllogic_not_pass"})
            variant_reports.append(variant_report)
            continue

        tllogic_sumo_load = _sumo_load_net(
            tllogic_file,
            output_dir=variant_dir / "sumo_load_tllogic",
            sumo_binary=sumo_binary,
            timeout_seconds=timeout_seconds,
            command_runner=command_runner,
        )
        variant_report["tllogic_sumo_load"] = tllogic_sumo_load

        normalized_file = _stage_file(variant_dir, replay_prefix, "normalized.net.xml")
        normalize_report = _normalize_sumo_net(
            net_file=tllogic_file,
            output_file=normalized_file,
            output_dir=variant_dir,
            netconvert_binary=netconvert_binary,
            timeout_seconds=timeout_seconds,
            command_runner=command_runner,
        )
        variant_report["normalize"] = normalize_report
        if normalize_report.get("status") == "pass" and normalized_file.exists():
            effective_replay_edge_map = {
                str(key): str(value)
                for key, value in (
                    replay_report.get("effective_edge_map", edge_map)
                    if isinstance(replay_report, Mapping)
                    else edge_map
                ).items()
                if str(key) and str(value)
            }
            restore_owner_ids = [junction_id]
            if shared_controller_candidate and shared_controller_plan is not None:
                restore_owner_ids = sorted(
                    {
                        str(value)
                        for value in (shared_controller_plan.get("owner_map", {}) or {}).values()
                        if str(value)
                    }
                )
            off_scope_restore_report = restore_off_scope_netconvert_artifacts(
                source_file=tllogic_file,
                target_file=normalized_file,
                mutable_junction_ids={
                    *restore_owner_ids,
                    *(
                        str(value)
                        for value in (
                            replay_report.get("collapse_junction_ids", ())
                            if isinstance(replay_report, Mapping)
                            else ()
                        )
                        if str(value)
                    ),
                },
                mutable_edge_ids=set(effective_replay_edge_map.values()),
            )
            normalize_report["off_scope_netconvert_restore"] = off_scope_restore_report
            if off_scope_restore_report.get("status") != "pass":
                variant_report.update(
                    {
                        "status": "blocked",
                        "reason": "off_scope_netconvert_restore_not_pass",
                    }
                )
                variant_reports.append(variant_report)
                continue
            if scoped_candidate:
                pedestrian_semantic_restore_reports: dict[str, Any] = {}
                pedestrian_restore_failed = False
                for restore_owner_id in restore_owner_ids:
                    pedestrian_semantic_restore_report = restore_scoped_pedestrian_internal_semantics_after_normalize(
                        source_net_file=tllogic_file,
                        target_net_file=normalized_file,
                        junction_id=restore_owner_id,
                        edge_map=effective_replay_edge_map,
                    )
                    pedestrian_semantic_restore_reports[restore_owner_id] = pedestrian_semantic_restore_report
                    if pedestrian_semantic_restore_report.get("status") != "pass":
                        pedestrian_restore_failed = True
                normalize_report["pedestrian_semantic_restore"] = (
                    pedestrian_semantic_restore_reports
                    if shared_controller_candidate
                    else pedestrian_semantic_restore_reports.get(junction_id, {})
                )
                if pedestrian_restore_failed:
                    variant_report.update(
                        {
                            "status": "blocked",
                            "reason": "pedestrian_semantic_restore_not_pass",
                        }
                    )
                    variant_reports.append(variant_report)
                    continue
                tls_semantic_restore_report = restore_teacher_tls_connection_semantics_after_normalize(
                    source_net_file=tllogic_file,
                    target_net_file=normalized_file,
                    junction_id=junction_id,
                )
                normalize_report["teacher_tls_semantic_restore"] = tls_semantic_restore_report
                if tls_semantic_restore_report.get("status") != "pass":
                    variant_report.update(
                        {
                            "status": "blocked",
                            "reason": "teacher_tls_semantic_restore_not_pass",
                        }
                    )
                    variant_reports.append(variant_report)
                    continue
            normalize_report["false_traffic_light_type_restore"] = _restore_false_traffic_light_junction_types(
                source_file=tllogic_file,
                target_file=normalized_file,
                exclude_junction_ids=(
                    {
                        str(value)
                        for value in (shared_controller_plan.get("owner_map", {}) or {}).values()
                        if str(value)
                    }
                    if shared_controller_candidate and shared_controller_plan is not None
                    else {junction_id}
                ),
            )
            if shared_controller_candidate and shared_controller_plan is not None:
                geometry_restore_reports: dict[str, Any] = {}
                for restore_owner_id in sorted(
                    {
                        str(value)
                        for value in (shared_controller_plan.get("owner_map", {}) or {}).values()
                        if str(value)
                    }
                ):
                    geometry_restore_reports[restore_owner_id] = _restore_replayed_geometry_attrs(
                        source_file=tllogic_file,
                        target_file=normalized_file,
                        junction_id=restore_owner_id,
                    )
                normalize_report["geometry_restore"] = geometry_restore_reports
                shared_tls_restore_after_geometry = restore_teacher_tls_connection_semantics_after_normalize(
                    source_net_file=tllogic_file,
                    target_net_file=normalized_file,
                    junction_id=junction_id,
                )
                normalize_report["shared_controller_tls_semantic_restore_after_geometry"] = (
                    shared_tls_restore_after_geometry
                )
                if shared_tls_restore_after_geometry.get("status") != "pass":
                    variant_report.update(
                        {
                            "status": "blocked",
                            "reason": "shared_controller_tls_semantic_restore_not_pass",
                        }
                    )
                    variant_reports.append(variant_report)
                    continue
            else:
                normalize_report["geometry_restore"] = _restore_replayed_geometry_attrs(
                    source_file=tllogic_file,
                    target_file=normalized_file,
                    junction_id=junction_id,
                )
            normalized_sumo_load = _sumo_load_net(
                normalized_file,
                output_dir=variant_dir / "sumo_load_normalized",
                sumo_binary=sumo_binary,
                timeout_seconds=timeout_seconds,
                command_runner=command_runner,
            )
            variant_report["sumo_load"] = normalized_sumo_load
            if normalized_sumo_load.get("status") == "pass":
                routeability_smoke = _run_tls_movement_routeability_smoke(
                    net_file=normalized_file,
                    controller_id=junction_id,
                    output_dir=variant_dir / "routeability_smoke",
                    prefix=replay_prefix,
                    sumo_binary=sumo_binary,
                    timeout_seconds=timeout_seconds,
                    command_runner=command_runner,
                )
                variant_report["routeability_smoke"] = routeability_smoke
                if routeability_smoke.get("status") != "pass":
                    variant_report.update(
                        {
                            "status": "blocked",
                            "reason": "routeability_smoke_not_pass",
                        }
                    )
                    variant_reports.append(variant_report)
                    continue
                if scoped_candidate:
                    if shared_controller_candidate and shared_controller_plan is not None:
                        tls_via_path_semantics = compare_shared_tls_via_path_semantics(
                            teacher_net_file,
                            normalized_file,
                            teacher_junction_id,
                            junction_id,
                            owner_map={
                                str(key): str(value)
                                for key, value in (shared_controller_plan.get("owner_map", {}) or {}).items()
                                if str(key) and str(value)
                            },
                            teacher_edge_map=effective_replay_edge_map,
                        )
                    else:
                        tls_via_path_semantics = compare_tls_via_path_semantics(
                            teacher_net_file,
                            normalized_file,
                            teacher_junction_id,
                            junction_id,
                            teacher_edge_map=effective_replay_edge_map,
                            teacher_internal_scope_id=teacher_junction_id,
                            candidate_internal_scope_id=junction_id,
                        )
                    variant_report["tls_via_path_semantics"] = tls_via_path_semantics
                    if tls_via_path_semantics.get("status") != "pass":
                        variant_report.update(
                            {
                                "status": "blocked",
                                "reason": "tls_via_path_semantics_not_pass",
                            }
                        )
                        variant_reports.append(variant_report)
                        continue
                variant_report.update(
                    {
                        "status": "pass",
                        "final_net_file": str(normalized_file),
                        "variant_file": str(normalized_file),
                    }
                )
                variant_reports.append(variant_report)
                return {
                    "status": "pass",
                    "claim_status": "diagnostic-demo",
                    "variant_file": str(normalized_file),
                    "final_net_file": str(normalized_file),
                    "candidate_index": index,
                    "junction_id": junction_id,
                    "teacher_junction_id": teacher_junction_id,
                    "sumo_load": normalized_sumo_load,
                    "variant_reports": variant_reports,
                }

        if scoped_candidate and normalize_report.get("status") != "pass":
            variant_report.update(
                {
                    "status": "blocked",
                    "reason": "scoped_tls_normalize_not_pass",
                }
            )
            variant_reports.append(variant_report)
            continue
        if tllogic_sumo_load.get("status") == "pass":
            variant_report.update(
                {
                    "status": "pass",
                    "final_net_file": str(tllogic_file),
                    "variant_file": str(tllogic_file),
                }
            )
            variant_reports.append(variant_report)
            return {
                "status": "pass",
                "claim_status": "diagnostic-demo",
                "variant_file": str(tllogic_file),
                "final_net_file": str(tllogic_file),
                "candidate_index": index,
                "junction_id": junction_id,
                "teacher_junction_id": teacher_junction_id,
                "sumo_load": tllogic_sumo_load,
                "variant_reports": variant_reports,
            }
        variant_report.update({"status": "blocked", "reason": "sumo_load_not_pass"})
        variant_reports.append(variant_report)
        continue
    return {
        "status": "blocked",
        "reason": "no_direct_local_replay_candidate_passed",
        "variant_reports": variant_reports,
    }


def run_scoped_teacher_tls_cell_batch(
    *,
    queue_report: Mapping[str, Any] | None,
    source_net_file: Path,
    output_dir: Path,
    prefix: str,
    netconvert_binary: str,
    sumo_binary: str,
    timeout_seconds: float,
    command_runner: Callable[..., Any] = run_command,
    shared_controller_source_net_file: Path | None = None,
) -> dict[str, Any]:
    """Run every enriched split-TLS candidate as an independent gated variant.

    Each cell is evaluated against the same untouched source network.  The
    variants are deliberately not merged here: a cell can pass local
    construction/TLS gates while the global reference topology still needs a
    separate promotion decision.
    """

    if not queue_report:
        return {"status": "skipped", "reason": "queue_missing", "cell_reports": []}
    candidates = []
    seen: set[tuple[str, str, tuple[str, ...]]] = set()
    for candidate in queue_report.get("repair_candidates", []) or []:
        if not isinstance(candidate, Mapping):
            continue
        candidate_tl_id = str(candidate.get("tls_candidate_tl_id", "")).strip()
        member_ids = tuple(sorted(str(item) for item in candidate.get("tls_candidate_junction_ids", []) or [] if str(item)))
        reference_tl_id = str(candidate.get("tls_reference_tl_id", "")).strip()
        if not candidate_tl_id or len(member_ids) <= 1 or not reference_tl_id:
            continue
        key = (reference_tl_id, candidate_tl_id, member_ids)
        if key in seen:
            continue
        seen.add(key)
        candidates.append(candidate)
    if not candidates:
        return {"status": "skipped", "reason": "no_scoped_tls_candidates", "cell_reports": []}
    if not source_net_file.exists():
        return {"status": "blocked", "reason": "source_net_file_missing", "cell_reports": []}

    output_dir.mkdir(parents=True, exist_ok=True)
    cell_reports: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates, start=1):
        candidate_tl_id = str(candidate.get("tls_candidate_tl_id", "")).strip()
        cell_dir = output_dir / f"cell_{index:03d}_{_safe_path_part(candidate_tl_id)}"
        trial_queue = dict(queue_report)
        trial_queue["repair_candidates"] = [dict(candidate)]
        trial_queue["repair_candidate_count"] = 1
        trial_queue["ready_candidate_count"] = 0
        trial_queue["expanded_scope_candidate_count"] = 1
        direct_report = _run_direct_local_teacher_replay(
            queue_report=trial_queue,
            source_net_file=source_net_file,
            output_dir=cell_dir,
            prefix=f"{prefix}_cell_{index:03d}",
            netconvert_binary=netconvert_binary,
            sumo_binary=sumo_binary,
            timeout_seconds=timeout_seconds,
            command_runner=command_runner,
            shared_controller_source_net_file=shared_controller_source_net_file,
        )
        cell_report = {
            "cell_index": index,
            "reference_tl_id": str(candidate.get("tls_reference_tl_id", "")),
            "candidate_tl_id": candidate_tl_id,
            "candidate_junction_ids": list(candidate.get("tls_candidate_junction_ids", []) or []),
            "status": str(direct_report.get("status", "fail")),
            "direct_replay": direct_report,
        }
        cell_reports.append(cell_report)

    report = {
        "status": "pass" if all(item["status"] == "pass" for item in cell_reports) else "fail",
        "claim_status": "diagnostic-demo",
        "source_net_file": str(source_net_file),
        "cell_count": len(cell_reports),
        "pass_count": sum(item["status"] == "pass" for item in cell_reports),
        "blocked_count": sum(item["status"] == "blocked" for item in cell_reports),
        "fail_count": sum(item["status"] == "fail" for item in cell_reports),
        "cell_reports": cell_reports,
        "policy": "independent scoped variants; no main-network merge without global promotion gates",
    }
    report_file = output_dir / f"{prefix}_scoped_tls_cell_batch.json"
    report["report_file"] = str(report_file)
    manifest_file = output_dir / f"{prefix}_scoped_tls_cell_batch_manifest.json"
    artifact_paths = _scoped_tls_batch_artifact_paths(
        report=report,
        source_net_file=source_net_file,
        output_dir=output_dir,
    )
    artifact_hashes, artifact_hash_gate = _hash_scoped_tls_batch_artifacts(
        artifact_paths,
        base_dir=output_dir,
    )
    report["artifact_manifest_file"] = str(manifest_file)
    report["artifact_hashes"] = artifact_hashes
    report["artifact_hash_gate"] = artifact_hash_gate
    report["artifact_manifest_status"] = (
        "pass" if report["status"] == "pass" and artifact_hash_gate["status"] == "pass" else "fail"
    )
    report_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    report_hashes, report_hash_gate = _hash_scoped_tls_batch_artifacts(
        {"batch_report": report_file},
        base_dir=output_dir,
    )
    manifest_hashes = {**artifact_hashes, **report_hashes}
    manifest_gate = {
        "status": (
            "pass"
            if artifact_hash_gate["status"] == "pass"
            and report_hash_gate["status"] == "pass"
            and report["status"] == "pass"
            else "fail"
        ),
        "algorithm": "sha256",
        "hashed_artifact_count": len([item for item in manifest_hashes.values() if item.get("status") == "pass"]),
        "missing_artifacts": sorted(
            [key for key, item in manifest_hashes.items() if item.get("status") == "missing"]
        ),
        "unreadable_artifacts": sorted(
            [key for key, item in manifest_hashes.items() if item.get("status") == "unreadable"]
        ),
        "batch_status": report["status"],
    }
    manifest = {
        "schema_version": 1,
        "artifact_manifest_kind": "scoped_tls_cell_batch",
        "status": manifest_gate["status"],
        "claim_status": "diagnostic-demo",
        "source_net_file": str(source_net_file),
        "report_file": str(report_file),
        "cell_count": report["cell_count"],
        "pass_count": report["pass_count"],
        "blocked_count": report["blocked_count"],
        "fail_count": report["fail_count"],
        "netconvert_binary": netconvert_binary,
        "sumo_binary": sumo_binary,
        "policy": "hash every source/report/variant artifact; no main-network merge is implied",
        "artifact_hashes": manifest_hashes,
        "artifact_hash_gate": manifest_gate,
        "rebuild_inputs": {
            "prefix": prefix,
            "timeout_seconds": timeout_seconds,
            "source_net_sha256": manifest_hashes.get("source_net_file", {}).get("sha256", ""),
        },
    }
    manifest_file.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def run_final_direct_replay_candidates(
    queue_report: Mapping[str, Any],
    *,
    source_net_file: Path,
    baseline_delta_report: Mapping[str, Any],
    iteration_label: str,
    output_dir: Path,
    prefix: str,
    netconvert_binary: str,
    sumo_binary: str,
    timeout_seconds: float,
    command_runner: Callable[..., Any],
    teacher_guided_direct_replay_func: Callable[..., Any],
    reference_join_audit_func: Callable[..., Any],
    reference_join_audit_structural_only: bool,
    reference_net_file: Path | None,
    topology_cluster_radius_m: float,
    topology_min_cluster_nodes: int,
    teacher_guided_seed_report: Mapping[str, Any] | None,
    teacher_guided_repair_requires_reference_promotion: bool,
) -> tuple[Path | None, dict[str, Any] | None, dict[str, Any], dict[str, Any] | None]:
    final_direct_candidates = [
        candidate
        for candidate in queue_report.get("repair_candidates", []) or []
        if isinstance(candidate, Mapping)
        and candidate.get("candidate_status") == "ready_for_teacher_guided_variant"
    ]
    selected_variant_file: Path | None = None
    selected_delta_report: dict[str, Any] | None = None
    selected_replay_report: dict[str, Any] | None = None
    selected_promotion_report: dict[str, Any] = {
        "status": "skipped",
        "reason": "no_replay_candidates",
    }
    selected_rank: tuple[int, int, int, int, int] | None = None
    for direct_index, candidate in enumerate(final_direct_candidates, start=1):
        trial_queue_report = dict(queue_report)
        trial_queue_report["repair_candidates"] = [dict(candidate)]
        trial_queue_report["repair_candidate_count"] = 1
        trial_queue_report["ready_candidate_count"] = 1
        trial_queue_report["expanded_scope_candidate_count"] = 0
        replay_output_dir = output_dir / "final_movement_direct_replay" / f"attempt_{direct_index:03d}"
        delta_output_dir = (
            output_dir / "final_movement_direct_replay_reference_delta" / f"attempt_{direct_index:03d}"
        )
        delta_prefix = f"{prefix}_final_movement_direct_replay_reference_delta_{direct_index:03d}"
        if iteration_label != "iteration_001":
            replay_output_dir = (
                output_dir
                / "final_movement_direct_replay"
                / iteration_label
                / f"attempt_{direct_index:03d}"
            )
            delta_output_dir = (
                output_dir
                / "final_movement_direct_replay_reference_delta"
                / iteration_label
                / f"attempt_{direct_index:03d}"
            )
            delta_prefix = (
                f"{prefix}_final_movement_direct_replay_{iteration_label}_"
                f"reference_delta_{direct_index:03d}"
            )
        replay_report = teacher_guided_direct_replay_func(
            queue_report=trial_queue_report,
            source_net_file=source_net_file,
            output_dir=replay_output_dir,
            prefix=f"{prefix}_final_movement_rebuild_direct_replay",
            netconvert_binary=netconvert_binary,
            sumo_binary=sumo_binary,
            timeout_seconds=timeout_seconds,
            command_runner=command_runner,
        )
        last_replay_report = replay_report
        direct_variant_value = str(replay_report.get("variant_file", ""))
        direct_variant_file = Path(direct_variant_value) if direct_variant_value else None
        if direct_variant_file is None or not direct_variant_file.exists():
            if selected_replay_report is None:
                selected_replay_report = last_replay_report
            continue
        delta_report = reference_join_audit_func(
            reference_net_file=reference_net_file,
            candidate_net_file=direct_variant_file,
            output_dir=delta_output_dir,
            prefix=delta_prefix,
            candidate_cluster_radius_m=topology_cluster_radius_m,
            candidate_min_cluster_nodes=topology_min_cluster_nodes,
            structural_only=_followup_reference_delta_structural_only(
                baseline_delta_report,
                default=reference_join_audit_structural_only,
            ),
        )
        promotion_report = _movement_rebuild_reference_delta_promotion_decision(
            candidate_delta_report=delta_report,
            baseline_delta_report=baseline_delta_report,
            structural_guard_delta_report=(
                teacher_guided_seed_report if teacher_guided_repair_requires_reference_promotion else None
            ),
            reason="final_direct_local_teacher_replay_promoted_by_reference_delta",
        )
        if promotion_report.get("status") != "pass":
            if selected_rank is None:
                selected_delta_report = delta_report
                selected_promotion_report = promotion_report
                selected_replay_report = last_replay_report
            continue
        candidate_rank = (
            _movement_rebuild_mismatch_score(delta_report),
            _int_field(delta_report, "junction_pattern_mismatch_count"),
            _total_structural_delta_score(delta_report),
            _tls_semantic_delta_score(delta_report),
            direct_index,
        )
        if selected_rank is None or candidate_rank < selected_rank:
            selected_rank = candidate_rank
            selected_variant_file = direct_variant_file
            selected_delta_report = delta_report
            selected_promotion_report = promotion_report
            selected_replay_report = last_replay_report
    return (
        selected_variant_file,
        selected_delta_report,
        selected_promotion_report,
        selected_replay_report,
    )
