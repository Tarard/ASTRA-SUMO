from __future__ import annotations

import itertools
import math
from collections import Counter, defaultdict
from typing import Literal

import numpy as np
import shapely
from pydantic import Field, ValidationError, model_validator

from .base import ContractModel, StableToken
from .canonicalizer import CanonicalEntity, CanonicalNetworkSnapshot
from .enums import FindingSeverity, GateStatus
from .evidence import Finding
from .exact_diff import build_finding
from .ids import _stable_id_fast, require_stable_id
from .review import PedestrianCoverageGap, PedestrianCrossingReviewSubject


_UNSIGNALIZED_PEDESTRIAN_CONTROL_KINDS = frozenset(
    {
        "priority-unsignalized",
        "unprioritized-unsignalized",
        "unknown-unsignalized",
    }
)


class MovementConflict(ContractModel):
    conflict_id: StableToken
    movement_a_id: StableToken
    movement_b_id: StableToken
    reason: str
    certainty: Literal["confirmed", "potential"]
    minimum_centerline_distance_m: float
    crossing_angle_deg: float | None = None

    @model_validator(mode="after")
    def validate_conflict(self) -> MovementConflict:
        require_stable_id(self.conflict_id, kind="conflict")
        require_stable_id(self.movement_a_id, kind="movement")
        require_stable_id(self.movement_b_id, kind="movement")
        if self.movement_a_id >= self.movement_b_id:
            raise ValueError("Conflict movement IDs must use stable sorted order.")
        return self


class MovementConflictGraph(ContractModel):
    schema_id: str = "torii.corridor.movement-conflict-graph/v1"
    movement_ids: tuple[StableToken, ...]
    conflicts: tuple[MovementConflict, ...]
    envelope_margin_m: float = Field(default=0.25, ge=0.0)
    geometry_missing_movement_ids: tuple[StableToken, ...] = ()
    geometry_unavailable_by_design_movement_ids: tuple[StableToken, ...] = ()

    def conflict_index(self) -> dict[frozenset[str], MovementConflict]:
        return {frozenset((conflict.movement_a_id, conflict.movement_b_id)): conflict for conflict in self.conflicts}


class IndependentSafetyCoverage(ContractModel):
    coverage_entity_count: int
    canonical_movement_count: int
    controlled_connection_count: int
    mapped_controlled_movement_count: int
    unsupported_controlled_connection_count: int
    crossing_edge_count: int
    walkingarea_edge_count: int
    modeled_pedestrian_movement_count: int
    modeled_controlled_pedestrian_movement_count: int
    modeled_uncontrolled_pedestrian_movement_count: int
    modeled_unsignalized_pedestrian_movement_count: int
    modeled_crossing_edge_count: int
    unmodeled_crossing_edge_count: int
    unmodeled_pedestrian_review_subject_count: int
    unmodeled_pedestrian_crossings: tuple[
        PedestrianCrossingReviewSubject,
        ...,
    ]
    pedestrian_coverage_gap_count: int
    pedestrian_coverage_gaps: tuple[PedestrianCoverageGap, ...]
    link_index2_connection_count: int
    unresolved_owner_record_count: int
    movement_mode_class_counts: dict[str, int]

    @model_validator(mode="after")
    def validate_review_subject_count(self) -> IndependentSafetyCoverage:
        if self.unmodeled_pedestrian_review_subject_count != len(
            self.unmodeled_pedestrian_crossings
        ):
            raise ValueError(
                "Pedestrian review-subject count must match the exact records."
            )
        if self.pedestrian_coverage_gap_count != len(
            self.pedestrian_coverage_gaps
        ):
            raise ValueError(
                "Pedestrian coverage-gap count must match the exact records."
            )
        if (
            self.modeled_uncontrolled_pedestrian_movement_count
            != self.modeled_unsignalized_pedestrian_movement_count
        ):
            raise ValueError(
                "The deprecated uncontrolled count must equal the "
                "unsignalized count during the v1 compatibility window."
            )
        return self


class IndependentSafetyReport(ContractModel):
    schema_id: str = "torii.corridor.independent-safety-audit/v1"
    status: GateStatus
    automatic_promotion_gate: GateStatus
    applicability_status: GateStatus
    coverage: IndependentSafetyCoverage
    conflict_graph: MovementConflictGraph
    findings: tuple[Finding, ...]
    protected_conflict_count: int
    permissive_without_yield_count: int
    shared_signal_group_conflict_count: int
    potential_signal_conflict_count: int
    blockers: tuple[str, ...]
    limitations: tuple[str, ...]

    @model_validator(mode="after")
    def validate_report(self) -> IndependentSafetyReport:
        if self.findings and self.automatic_promotion_gate is GateStatus.PASS:
            raise ValueError("Independent safety findings cannot pass automatic promotion.")
        return self


def build_movement_conflict_graph(
    snapshot: CanonicalNetworkSnapshot,
    *,
    envelope_margin_m: float = 0.25,
    use_spatial_broad_phase: bool = True,
) -> MovementConflictGraph:
    if not math.isfinite(envelope_margin_m) or envelope_margin_m < 0:
        raise ValueError("Conflict envelope margin must be non-negative.")
    entities = snapshot.entity_index()
    all_movement_entities = {
        entity.stable_entity_id: entity for entity in snapshot.entities if entity.kind == "movement"
    }
    movement_entities = {
        movement_id: entity
        for movement_id, entity in all_movement_entities.items()
        if not _all_movement_variants_permission_incompatible(entity)
    }
    geometries: dict[str, _MovementGeometry] = {}
    missing: list[str] = []
    unavailable_by_design: list[str] = []
    for movement_id, movement in movement_entities.items():
        require_stable_id(movement_id, kind="movement")
        geometry = _movement_geometry(movement, entities)
        if geometry is None:
            if _movement_path_status(movement, entities) == "no-internal-links":
                unavailable_by_design.append(movement_id)
            else:
                missing.append(movement_id)
        else:
            geometries[movement_id] = geometry
    if use_spatial_broad_phase:
        geometry_pairs = list(
            _candidate_geometry_pairs(
                geometries,
                envelope_margin_m=envelope_margin_m,
            )
        )
    else:
        geometry_pairs = list(itertools.combinations(sorted(geometries), 2))
    conflicts: list[MovementConflict] = []
    for movement_a_id, movement_b_id, reason, distance, angle in _evaluate_geometry_pairs(
        geometries,
        geometry_pairs,
        envelope_margin_m=envelope_margin_m,
    ):
        conflicts.append(
            MovementConflict.model_construct(
                conflict_id=_stable_id_fast(
                    "conflict",
                    {
                        "movement_ids": [movement_a_id, movement_b_id],
                        "reason": reason,
                    },
                ),
                movement_a_id=movement_a_id,
                movement_b_id=movement_b_id,
                reason=reason,
                certainty=("potential" if reason == "lane-envelope-proximity" else "confirmed"),
                minimum_centerline_distance_m=round(distance, 6),
                crossing_angle_deg=round(angle, 6) if angle is not None else None,
            )
        )
    return MovementConflictGraph.model_construct(
        schema_id="torii.corridor.movement-conflict-graph/v1",
        movement_ids=tuple(sorted(movement_entities)),
        conflicts=tuple(conflicts),
        envelope_margin_m=envelope_margin_m,
        geometry_missing_movement_ids=tuple(sorted(missing)),
        geometry_unavailable_by_design_movement_ids=tuple(sorted(unavailable_by_design)),
    )


def audit_independent_movement_safety(
    snapshot: CanonicalNetworkSnapshot,
    *,
    envelope_margin_m: float = 0.25,
) -> IndependentSafetyReport:
    graph = build_movement_conflict_graph(
        snapshot,
        envelope_margin_m=envelope_margin_m,
    )
    conflict_index = graph.conflict_index()
    signal_groups = {entity.stable_entity_id: entity for entity in snapshot.entities if entity.kind == "signal_group"}
    movement_entities = {
        entity.stable_entity_id: entity
        for entity in snapshot.entities
        if entity.kind == "movement"
    }
    request_rows_by_cell = _request_rows_by_physical_cell(snapshot)
    pedestrian_control_bindings: dict[str, list[CanonicalEntity]] = defaultdict(
        list
    )
    for entity in snapshot.entities:
        if entity.kind != "pedestrian_control_binding":
            continue
        movement_id = str(entity.payload.get("movement_id", ""))
        if movement_id:
            pedestrian_control_bindings[movement_id].append(entity)
    findings: dict[str, Finding] = {}
    protected_conflict_count = 0
    permissive_without_yield_count = 0
    shared_signal_group_conflict_count = 0
    potential_signal_conflict_count = 0
    coverage_entities = [entity for entity in snapshot.entities if entity.kind == "safety_coverage"]
    review_diagnostics: dict[str, tuple[tuple[PedestrianCrossingReviewSubject, ...], int, tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {}
    review_subjects: dict[str, PedestrianCrossingReviewSubject] = {}
    review_subject_locations: dict[str, list[str]] = defaultdict(list)
    for coverage_entity in coverage_entities:
        diagnostic = _pedestrian_review_subject_diagnostic(coverage_entity)
        review_diagnostics[coverage_entity.stable_entity_id] = diagnostic
        for subject in diagnostic[0]:
            review_subjects.setdefault(subject.review_subject_id, subject)
            review_subject_locations[subject.review_subject_id].append(coverage_entity.stable_entity_id)

    coverage_gaps: dict[str, PedestrianCoverageGap] = {}
    coverage_gap_subject_ids: dict[str, list[str]] = defaultdict(list)
    coverage_gap_errors: list[str] = []
    for entity in snapshot.entities:
        if entity.kind != "pedestrian_coverage_gap":
            continue
        try:
            coverage_gap = PedestrianCoverageGap.model_validate(entity.payload)
        except ValidationError as error:
            coverage_gap_errors.append(f"{entity.stable_entity_id}:{_validation_error_details(error)}")
            continue
        if coverage_gap.coverage_gap_id != entity.stable_entity_id:
            coverage_gap_errors.append(f"{entity.stable_entity_id}:entity_id_mismatch")
            continue
        coverage_gaps[coverage_gap.coverage_gap_id] = coverage_gap
        coverage_gap_subject_ids[coverage_gap.review_subject_id].append(coverage_gap.coverage_gap_id)

    coverage = _summarize_coverage(
        coverage_entities,
        pedestrian_review_subjects=tuple(review_subjects[sid] for sid in sorted(review_subjects)),
        pedestrian_coverage_gaps=tuple(coverage_gaps[gid] for gid in sorted(coverage_gaps)),
    )
    limitations: list[str] = []
    manifest_subject_id = _stable_id_fast("manifest", {"canonical_snapshot": snapshot.source_sha256 or "in-memory"})

    def add_finding(category: str, severity: FindingSeverity, subject_id: str, witness: dict) -> None:
        finding = build_finding(
            category=category,
            severity=severity,
            subject_id=subject_id,
            witness=witness,
            confidence=1.0,
        )
        findings[finding.finding_id] = finding

    for movement in (entity for entity in snapshot.entities if entity.kind == "movement"):
        incompatible_signatures = _incompatible_path_signatures(movement)
        if incompatible_signatures:
            add_finding(
                "movement_path_permission_empty",
                FindingSeverity.SAFETY,
                movement.stable_entity_id,
                {
                    "incompatible_path_signatures": incompatible_signatures,
                    "variant_count": len(movement.payload.get("variants", ())),
                },
            )

    if not coverage_entities:
        limitations.append("canonical_safety_coverage_missing")
        add_finding("canonical_safety_coverage_missing", FindingSeverity.REVIEW, manifest_subject_id, {"coverage_entity_count": 0})
    for review_subject_id, locations in sorted(review_subject_locations.items()):
        if len(locations) > 1:
            add_finding(
                "unmodeled_pedestrian_review_subject_duplicate_assignment",
                FindingSeverity.SAFETY,
                review_subject_id,
                {"coverage_entity_ids": tuple(sorted(locations))},
            )

    review_subject_id_set = set(review_subjects)
    coverage_gap_subject_id_set = set(coverage_gap_subject_ids)
    duplicate_gap_subject_ids = tuple(
        sorted(sid for sid, gap_ids in coverage_gap_subject_ids.items() if len(gap_ids) != 1)
    )
    if review_subject_id_set != coverage_gap_subject_id_set or duplicate_gap_subject_ids or coverage_gap_errors:
        add_finding(
            "pedestrian_coverage_gap_closure_mismatch",
            FindingSeverity.SAFETY,
            manifest_subject_id,
            {
                "missing_gap_review_subject_ids": tuple(sorted(review_subject_id_set - coverage_gap_subject_id_set)),
                "orphan_gap_review_subject_ids": tuple(sorted(coverage_gap_subject_id_set - review_subject_id_set)),
                "duplicate_gap_review_subject_ids": duplicate_gap_subject_ids,
                "invalid_gap_errors": tuple(coverage_gap_errors),
            },
        )

    for coverage_entity in coverage_entities:
        payload = coverage_entity.payload
        exact_review_subjects, review_record_count, review_record_errors, duplicate_review_subject_ids, ownership_mismatch_subject_ids = (
            review_diagnostics[coverage_entity.stable_entity_id]
        )
        unsupported_count = int(payload.get("unsupported_controlled_connection_count", 0) or 0)
        if unsupported_count:
            add_finding(
                "controlled_link_outside_independent_conflict_model",
                FindingSeverity.SAFETY,
                coverage_entity.stable_entity_id,
                {
                    "count": unsupported_count,
                    "connections": payload.get("unsupported_controlled_connections", ()),
                    "ownership_status": payload.get("ownership_status", "unknown"),
                },
            )
        link_index2_count = int(payload.get("link_index2_connection_count", 0) or 0)
        if link_index2_count:
            add_finding(
                "link_index2_outside_independent_conflict_model",
                FindingSeverity.SAFETY,
                coverage_entity.stable_entity_id,
                {"count": link_index2_count},
            )
        unmodeled_crossings = int(payload.get("unmodeled_crossing_edge_count", 0) or 0)
        if (
            unmodeled_crossings != review_record_count
            or review_record_count != len(exact_review_subjects)
            or review_record_errors
            or duplicate_review_subject_ids
            or ownership_mismatch_subject_ids
        ):
            add_finding(
                "unmodeled_pedestrian_review_subject_closure_mismatch",
                FindingSeverity.SAFETY,
                coverage_entity.stable_entity_id,
                {
                    "unmodeled_crossing_edge_count": unmodeled_crossings,
                    "review_subject_record_count": review_record_count,
                    "valid_unique_review_subject_count": len(exact_review_subjects),
                    "review_subject_ids": tuple(s.review_subject_id for s in exact_review_subjects),
                    "invalid_record_errors": review_record_errors,
                    "duplicate_review_subject_ids": duplicate_review_subject_ids,
                    "ownership_mismatch_subject_ids": ownership_mismatch_subject_ids,
                },
            )
        if unmodeled_crossings:
            limitation = "pedestrian_facilities_outside_independent_conflict_model"
            limitations.append(limitation)
            add_finding(
                limitation,
                FindingSeverity.REVIEW,
                coverage_entity.stable_entity_id,
                {
                    "crossing_edge_count": payload.get("crossing_edge_count", 0),
                    "walkingarea_edge_count": payload.get("walkingarea_edge_count", 0),
                    "modeled_crossing_edge_count": payload.get("modeled_crossing_edge_count", 0),
                    "unmodeled_crossing_edge_count": unmodeled_crossings,
                    "unmodeled_pedestrian_crossings": tuple(s.model_dump(mode="python") for s in exact_review_subjects),
                    "pedestrian_coverage_gap_ids": tuple(
                        gid for s in exact_review_subjects for gid in coverage_gap_subject_ids.get(s.review_subject_id, ())
                    ),
                },
            )
        pedestrian_facilities = int(payload.get("crossing_edge_count", 0) or 0) + int(payload.get("walkingarea_edge_count", 0) or 0)
        if pedestrian_facilities and payload.get("ownership_status", "unknown") != "resolved":
            limitation = "pedestrian_facility_ownership_unresolved"
            limitations.append(limitation)
            add_finding(
                limitation,
                FindingSeverity.REVIEW,
                coverage_entity.stable_entity_id,
                {
                    "crossing_edge_count": payload.get("crossing_edge_count", 0),
                    "walkingarea_edge_count": payload.get("walkingarea_edge_count", 0),
                    "ownership_status": payload.get("ownership_status", "unknown"),
                },
            )
        mode_counts = payload.get("movement_mode_class_counts", {})
        unsupported_modes = {
            mode: int(mode_counts.get(mode, 0) or 0)
            for mode in ("bicycle", "rail", "unspecified", "incompatible")
            if int(mode_counts.get(mode, 0) or 0)
        }
        if unsupported_modes:
            limitation = "movement_modes_outside_certified_conflict_applicability"
            limitations.append(limitation)
            add_finding(limitation, FindingSeverity.REVIEW, coverage_entity.stable_entity_id, {"mode_counts": unsupported_modes})

    signal_group_movement_ids = {
        str(mid) for sg in signal_groups.values() for mid in sg.payload.get("movement_ids", ())
    }
    pedestrian_crossing_movement_ids = {
        mid for mid, movement in movement_entities.items() if _is_pedestrian_crossing_movement(movement)
    }
    signalized_pedestrian_movement_ids: set[str] = set()
    unsignalized_pedestrian_movement_ids: set[str] = set()
    for movement_id in sorted(pedestrian_crossing_movement_ids):
        bindings = pedestrian_control_bindings.get(movement_id, ())
        control_kinds = {str(b.payload.get("control_kind", "")) for b in bindings}
        if len(bindings) != 1 or (
            control_kinds != {"signalized"}
            and not (len(control_kinds) == 1 and next(iter(control_kinds), "") in _UNSIGNALIZED_PEDESTRIAN_CONTROL_KINDS)
        ):
            add_finding(
                "pedestrian_control_binding_missing_or_ambiguous",
                FindingSeverity.SAFETY,
                movement_id,
                {
                    "binding_entity_ids": tuple(sorted(b.stable_entity_id for b in bindings)),
                    "control_kinds": tuple(sorted(control_kinds)),
                },
            )
            continue
        if control_kinds == {"signalized"}:
            signalized_pedestrian_movement_ids.add(movement_id)
        else:
            unsignalized_pedestrian_movement_ids.add(movement_id)

    for movement_id in sorted(signalized_pedestrian_movement_ids - signal_group_movement_ids):
        add_finding(
            "controlled_pedestrian_effective_program_unresolved",
            FindingSeverity.SAFETY,
            movement_id,
            {
                "movement_id": movement_id,
                "control_kind": "signalized",
                "binding_payloads": tuple(b.payload for b in pedestrian_control_bindings.get(movement_id, ())),
            },
        )
    for movement_id in sorted(unsignalized_pedestrian_movement_ids & signal_group_movement_ids):
        add_finding(
            "unsignalized_pedestrian_unexpected_signal_group",
            FindingSeverity.SAFETY,
            movement_id,
            {
                "movement_id": movement_id,
                "control_kinds": tuple(
                    sorted(str(b.payload.get("control_kind", "")) for b in pedestrian_control_bindings.get(movement_id, ()))
                ),
            },
        )
    for conflict in graph.conflicts:
        movement_ids = {conflict.movement_a_id, conflict.movement_b_id}
        unsignalized_ids = sorted(movement_ids & unsignalized_pedestrian_movement_ids)
        if not unsignalized_ids or movement_ids <= pedestrian_crossing_movement_ids:
            continue
        limitations.append("pedestrian_unsignalized_right_of_way_not_independently_verified")
        add_finding(
            (
                "pedestrian_vehicle_conflict_requires_right_of_way_review"
                if conflict.certainty == "confirmed"
                else "pedestrian_vehicle_envelope_requires_right_of_way_review"
            ),
            FindingSeverity.REVIEW,
            conflict.conflict_id,
            {
                "movement_ids": tuple(sorted(movement_ids)),
                "unsignalized_pedestrian_movement_ids": tuple(unsignalized_ids),
                "control_kinds": tuple(
                    sorted(
                        {
                            str(b.payload.get("control_kind", ""))
                            for mid in unsignalized_ids
                            for b in pedestrian_control_bindings.get(mid, ())
                        }
                    )
                ),
                "conflict_id": conflict.conflict_id,
                "conflict_certainty": conflict.certainty,
                "right_of_way_source": "unverified",
            },
        )

    for signal_group_id, signal_group in signal_groups.items():
        movement_ids = tuple(sorted(map(str, signal_group.payload.get("movement_ids", ()))))
        for movement_a_id, movement_b_id in itertools.combinations(movement_ids, 2):
            conflict = conflict_index.get(frozenset((movement_a_id, movement_b_id)))
            if conflict is None:
                continue
            confirmed = conflict.certainty == "confirmed"
            if confirmed:
                shared_signal_group_conflict_count += 1
            else:
                potential_signal_conflict_count += 1
            add_finding(
                "conflicting_movements_share_signal_group" if confirmed else "potentially_conflicting_movements_share_signal_group",
                FindingSeverity.SAFETY if confirmed else FindingSeverity.REVIEW,
                signal_group_id,
                {"movement_ids": (movement_a_id, movement_b_id), "conflict_id": conflict.conflict_id},
            )

    for program in (entity for entity in snapshot.entities if entity.kind == "controller_program"):
        for phase_index, phase in enumerate(program.payload.get("phases", ())):
            protected: set[str] = set()
            permissive: set[str] = set()
            for group_state in phase.get("group_states", ()):
                signal_group_id = str(group_state.get("signal_group_id", ""))
                group = signal_groups.get(signal_group_id)
                if group is None:
                    continue
                states = tuple(map(str, group_state.get("states", ())))
                movement_ids = set(map(str, group.payload.get("movement_ids", ())))
                if len(set(states)) > 1 or "?" in states:
                    add_finding(
                        "signal_group_phase_state_inconsistent",
                        FindingSeverity.SAFETY,
                        program.stable_entity_id,
                        {"phase_index": phase_index, "signal_group_id": signal_group_id, "states": states},
                    )
                    continue
                state = states[0] if states else "?"
                if state == "G":
                    protected.update(movement_ids)
                elif state == "g":
                    permissive.update(movement_ids)
            for movement_a_id, movement_b_id in itertools.combinations(sorted(protected), 2):
                conflict = conflict_index.get(frozenset((movement_a_id, movement_b_id)))
                if conflict is None:
                    continue
                confirmed = conflict.certainty == "confirmed"
                if confirmed:
                    protected_conflict_count += 1
                else:
                    potential_signal_conflict_count += 1
                add_finding(
                    "protected_green_movement_conflict" if confirmed else "protected_green_potential_envelope_conflict",
                    FindingSeverity.SAFETY if confirmed else FindingSeverity.REVIEW,
                    program.stable_entity_id,
                    {"phase_index": phase_index, "movement_ids": (movement_a_id, movement_b_id), "conflict_id": conflict.conflict_id},
                )
            for permissive_id in sorted(permissive):
                for other_id in sorted((protected | permissive) - {permissive_id}):
                    if permissive_id >= other_id and other_id in permissive:
                        continue
                    conflict = conflict_index.get(frozenset((permissive_id, other_id)))
                    if conflict is None:
                        continue
                    confirmed = conflict.certainty == "confirmed"
                    yield_status, yield_witness = _permissive_yield_status(
                        permissive_id,
                        other_id,
                        movement_entities=movement_entities,
                        request_rows_by_cell=request_rows_by_cell,
                        allow_reverse=other_id in permissive,
                    )
                    if yield_status == "proven":
                        continue
                    if confirmed and yield_status == "absent":
                        permissive_without_yield_count += 1
                    elif not confirmed:
                        potential_signal_conflict_count += 1
                    add_finding(
                        (
                            "permissive_conflict_without_yield_relation"
                            if confirmed and yield_status == "absent"
                            else "permissive_conflict_requires_independent_yield_review"
                            if confirmed
                            else "permissive_potential_envelope_conflict_requires_review"
                        ),
                        FindingSeverity.SAFETY if confirmed and yield_status == "absent" else FindingSeverity.REVIEW,
                        program.stable_entity_id,
                        {
                            "phase_index": phase_index,
                            "permissive_movement_id": permissive_id,
                            "conflicting_movement_id": other_id,
                            "conflict_id": conflict.conflict_id,
                            "yield_status": yield_status,
                            "request_relation": yield_witness,
                        },
                    )

    if graph.geometry_missing_movement_ids:
        add_finding(
            "movement_geometry_missing_for_independent_safety",
            FindingSeverity.SAFETY,
            manifest_subject_id,
            {"movement_ids": graph.geometry_missing_movement_ids},
        )
    if graph.geometry_unavailable_by_design_movement_ids:
        limitation = "movement_geometry_unavailable_no_internal_links"
        limitations.append(limitation)
        add_finding(
            limitation,
            FindingSeverity.REVIEW,
            manifest_subject_id,
            {"movement_ids": graph.geometry_unavailable_by_design_movement_ids},
        )
    safety_findings = [finding for finding in findings.values() if finding.severity is FindingSeverity.SAFETY]
    review_findings = [finding for finding in findings.values() if finding.severity is FindingSeverity.REVIEW]
    blockers = []
    if safety_findings:
        blockers.append("independent_movement_safety_not_proven")
    if review_findings:
        blockers.append(
            "independent_safety_applicability_incomplete" if limitations else "independent_safety_review_required"
        )
    status = GateStatus.BLOCKED if safety_findings else GateStatus.REVIEW if review_findings else GateStatus.PASS
    applicability_status = GateStatus.REVIEW if limitations else GateStatus.PASS
    return IndependentSafetyReport(
        status=status,
        automatic_promotion_gate=(GateStatus.PASS if status is GateStatus.PASS else GateStatus.BLOCKED),
        applicability_status=applicability_status,
        coverage=coverage,
        conflict_graph=graph,
        findings=tuple(findings[finding_id] for finding_id in sorted(findings)),
        protected_conflict_count=protected_conflict_count,
        permissive_without_yield_count=permissive_without_yield_count,
        shared_signal_group_conflict_count=shared_signal_group_conflict_count,
        potential_signal_conflict_count=potential_signal_conflict_count,
        blockers=tuple(blockers),
        limitations=tuple(sorted(set(limitations))),
    )


def _request_rows_by_physical_cell(
    snapshot: CanonicalNetworkSnapshot,
) -> dict[str, dict[int, dict]]:
    result: dict[str, dict[int, dict]] = {}
    invalid_cells: set[str] = set()
    for entity in snapshot.entities:
        if entity.kind != "request_foes":
            continue
        cell_id = str(entity.payload.get("physical_cell_id", ""))
        raw_rows = entity.payload.get("request_rows", ())
        if not cell_id or not isinstance(raw_rows, (list, tuple)):
            continue
        rows: dict[int, dict] = {}
        valid = True
        for raw_row in raw_rows:
            if not isinstance(raw_row, dict):
                valid = False
                break
            index = raw_row.get("index")
            if not isinstance(index, int) or index in rows:
                valid = False
                break
            rows[index] = raw_row
        if (
            not valid
            or set(rows) != set(range(len(rows)))
            or cell_id in result
        ):
            invalid_cells.add(cell_id)
            continue
        result[cell_id] = rows
    for cell_id in invalid_cells:
        result.pop(cell_id, None)
    return result


def _permissive_yield_status(
    permissive_movement_id: str,
    conflicting_movement_id: str,
    *,
    movement_entities: dict[str, CanonicalEntity],
    request_rows_by_cell: dict[str, dict[int, dict]],
    allow_reverse: bool,
) -> tuple[Literal["proven", "absent", "unresolved"], dict]:
    relations = [
        _directional_yield_relation(
            permissive_movement_id,
            conflicting_movement_id,
            movement_entities=movement_entities,
            request_rows_by_cell=request_rows_by_cell,
        )
    ]
    if allow_reverse:
        relations.append(
            _directional_yield_relation(
                conflicting_movement_id,
                permissive_movement_id,
                movement_entities=movement_entities,
                request_rows_by_cell=request_rows_by_cell,
            )
        )
    statuses = {relation[0] for relation in relations}
    status: Literal["proven", "absent", "unresolved"]
    if "proven" in statuses:
        status = "proven"
    elif statuses == {"absent"}:
        status = "absent"
    else:
        status = "unresolved"
    return status, {
        "bit_order": "rightmost-bit-is-index-zero",
        "allow_reverse": allow_reverse,
        "directions": tuple(relation[1] for relation in relations),
    }


def _directional_yield_relation(
    yielding_movement_id: str,
    priority_movement_id: str,
    *,
    movement_entities: dict[str, CanonicalEntity],
    request_rows_by_cell: dict[str, dict[int, dict]],
) -> tuple[Literal["proven", "absent", "unresolved"], dict]:
    yielding = movement_entities.get(yielding_movement_id)
    priority = movement_entities.get(priority_movement_id)
    witness: dict = {
        "yielding_movement_id": yielding_movement_id,
        "priority_movement_id": priority_movement_id,
    }
    if yielding is None or priority is None:
        witness["reason"] = "movement_entity_missing"
        return "unresolved", witness
    yielding_cells = tuple(yielding.owner_physical_cell_ids)
    priority_cells = tuple(priority.owner_physical_cell_ids)
    if (
        len(yielding_cells) != 1
        or yielding_cells != priority_cells
    ):
        witness["reason"] = "request_scope_not_shared_single_cell"
        return "unresolved", witness
    cell_id = yielding_cells[0]
    rows = request_rows_by_cell.get(cell_id)
    yielding_index = _movement_request_index(yielding)
    priority_index = _movement_request_index(priority)
    witness.update(
        {
            "physical_cell_id": cell_id,
            "yielding_request_index": yielding_index,
            "priority_request_index": priority_index,
        }
    )
    if rows is None or yielding_index is None or priority_index is None:
        witness["reason"] = "request_binding_unresolved"
        return "unresolved", witness
    row = rows.get(yielding_index)
    if row is None:
        witness["reason"] = "yielding_request_row_missing"
        return "unresolved", witness
    response = str(row.get("response", ""))
    foes = str(row.get("foes", ""))
    if (
        len(response) != len(rows)
        or len(foes) != len(rows)
        or set(response) - {"0", "1"}
        or set(foes) - {"0", "1"}
        or not 0 <= priority_index < len(rows)
    ):
        witness["reason"] = "request_bit_matrix_invalid"
        return "unresolved", witness
    response_bit = _request_bit(response, priority_index)
    foe_bit = _request_bit(foes, priority_index)
    witness.update(
        {
            "response": response,
            "foes": foes,
            "response_bit": response_bit,
            "foe_bit": foe_bit,
            "reason": (
                "explicit_response_and_foe_relation"
                if response_bit and foe_bit
                else "explicit_yield_relation_absent"
            ),
        }
    )
    return (
        "proven" if response_bit and foe_bit else "absent",
        witness,
    )


def _movement_request_index(movement: CanonicalEntity) -> int | None:
    indices = {
        index
        for variant in movement.payload.get("variants", ())
        if isinstance((index := variant.get("request_index")), int)
    }
    return indices.pop() if len(indices) == 1 else None


def _request_bit(value: str, index: int) -> bool:
    return value[-1 - index] == "1"


def _validation_error_details(error: ValidationError) -> str:
    return ",".join(
        f"{'.'.join(map(str, item['loc']))}:{item['type']}"
        for item in error.errors(include_input=False, include_url=False)
    )


def _pedestrian_review_subject_diagnostic(
    coverage_entity: CanonicalEntity,
) -> tuple[tuple[PedestrianCrossingReviewSubject, ...], int, tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    raw_records = coverage_entity.payload.get("unmodeled_pedestrian_crossings", ())
    if not isinstance(raw_records, (list, tuple)):
        return (), 0, ("records:not_a_sequence",), (), ()
    subjects_by_id: dict[str, PedestrianCrossingReviewSubject] = {}
    duplicate_ids: list[str] = []
    errors: list[str] = []
    ownership_mismatches: list[str] = []
    ownership_status = str(coverage_entity.payload.get("ownership_status", "unknown"))
    owner_cell_ids = set(coverage_entity.owner_physical_cell_ids)
    for index, raw_record in enumerate(raw_records):
        try:
            subject = PedestrianCrossingReviewSubject.model_validate(raw_record)
        except ValidationError as error:
            errors.append(f"record:{index}:{_validation_error_details(error)}")
            continue
        if subject.review_subject_id in subjects_by_id:
            duplicate_ids.append(subject.review_subject_id)
        else:
            subjects_by_id[subject.review_subject_id] = subject
        if ownership_status == "resolved":
            if len(owner_cell_ids) != 1 or subject.physical_cell_id not in owner_cell_ids:
                ownership_mismatches.append(subject.review_subject_id)
        elif ownership_status != "unresolved" or subject.physical_cell_id is not None:
            ownership_mismatches.append(subject.review_subject_id)
    subjects = tuple(subjects_by_id[sid] for sid in sorted(subjects_by_id))
    return subjects, len(raw_records), tuple(errors), tuple(sorted(set(duplicate_ids))), tuple(sorted(set(ownership_mismatches)))


def _summarize_coverage(
    entities: list[CanonicalEntity],
    *,
    pedestrian_review_subjects: tuple[PedestrianCrossingReviewSubject, ...],
    pedestrian_coverage_gaps: tuple[PedestrianCoverageGap, ...],
) -> IndependentSafetyCoverage:
    mode_counts: Counter[str] = Counter()
    for entity in entities:
        mode_counts.update({str(m): int(c) for m, c in entity.payload.get("movement_mode_class_counts", {}).items()})

    def total(key: str, fallback: str | None = None) -> int:
        return sum(
            int((e.payload.get(key, e.payload.get(fallback, 0)) if fallback else e.payload.get(key, 0)) or 0)
            for e in entities
        )

    return IndependentSafetyCoverage(
        coverage_entity_count=len(entities),
        canonical_movement_count=total("canonical_movement_count"),
        controlled_connection_count=total("controlled_connection_count"),
        mapped_controlled_movement_count=total("mapped_controlled_movement_count"),
        unsupported_controlled_connection_count=total("unsupported_controlled_connection_count"),
        crossing_edge_count=total("crossing_edge_count"),
        walkingarea_edge_count=total("walkingarea_edge_count"),
        modeled_pedestrian_movement_count=total("modeled_pedestrian_movement_count", "modeled_controlled_pedestrian_movement_count"),
        modeled_controlled_pedestrian_movement_count=total("modeled_controlled_pedestrian_movement_count"),
        modeled_uncontrolled_pedestrian_movement_count=total("modeled_uncontrolled_pedestrian_movement_count"),
        modeled_unsignalized_pedestrian_movement_count=total(
            "modeled_unsignalized_pedestrian_movement_count", "modeled_uncontrolled_pedestrian_movement_count"
        ),
        modeled_crossing_edge_count=total("modeled_crossing_edge_count"),
        unmodeled_crossing_edge_count=total("unmodeled_crossing_edge_count"),
        unmodeled_pedestrian_review_subject_count=len(pedestrian_review_subjects),
        unmodeled_pedestrian_crossings=pedestrian_review_subjects,
        pedestrian_coverage_gap_count=len(pedestrian_coverage_gaps),
        pedestrian_coverage_gaps=pedestrian_coverage_gaps,
        link_index2_connection_count=total("link_index2_connection_count"),
        unresolved_owner_record_count=sum(e.payload.get("ownership_status") == "unresolved" for e in entities),
        movement_mode_class_counts=dict(sorted(mode_counts.items())),
    )


class _PolyGeom:
    __slots__ = (
        "pts",
        "ax",
        "ay",
        "bx",
        "by",
        "x0",
        "x1",
        "y0",
        "y1",
        "dx",
        "dy",
        "len_sq",
        "safe_len_sq",
        "bbox",
    )

    def __init__(self, polyline: tuple[tuple[float, float], ...]) -> None:
        pts = np.asarray(polyline, dtype=np.float64)
        self.pts = pts
        ax = pts[:-1, 0]
        ay = pts[:-1, 1]
        bx = pts[1:, 0]
        by = pts[1:, 1]
        self.ax = ax
        self.ay = ay
        self.bx = bx
        self.by = by
        self.x0 = np.minimum(ax, bx)
        self.x1 = np.maximum(ax, bx)
        self.y0 = np.minimum(ay, by)
        self.y1 = np.maximum(ay, by)
        dx = bx - ax
        dy = by - ay
        self.dx = dx
        self.dy = dy
        len_sq = dx * dx + dy * dy
        self.len_sq = len_sq
        self.safe_len_sq = np.where(len_sq > 0.0, len_sq, 1.0)
        self.bbox = (
            float(pts[:, 0].min()),
            float(pts[:, 1].min()),
            float(pts[:, 0].max()),
            float(pts[:, 1].max()),
        )


class _MovementGeometry:
    __slots__ = (
        "polylines",
        "poly_geoms",
        "half_width_m",
        "source_boundary_port_id",
        "source_lane_role_id",
        "destination_lane_role_id",
    )

    def __init__(
        self,
        *,
        polylines: tuple[tuple[tuple[float, float], ...], ...],
        half_width_m: float,
        source_boundary_port_id: str,
        source_lane_role_id: str,
        destination_lane_role_id: str,
    ) -> None:
        self.polylines = polylines
        self.poly_geoms = tuple(_PolyGeom(polyline) for polyline in polylines)
        self.half_width_m = half_width_m
        self.source_boundary_port_id = source_boundary_port_id
        self.source_lane_role_id = source_lane_role_id
        self.destination_lane_role_id = destination_lane_role_id


def _candidate_geometry_pairs(
    geometries: dict[str, _MovementGeometry],
    *,
    envelope_margin_m: float,
) -> tuple[tuple[str, str], ...]:
    """Conservatively reject pairs whose expanded AABBs cannot interact."""

    bounds = {
        movement_id: _expanded_geometry_bounds(
            geometry,
            extra_margin_m=envelope_margin_m / 2.0,
        )
        for movement_id, geometry in geometries.items()
    }
    candidates: set[tuple[str, str]] = set()
    records = sorted(
        (
            minimum_x,
            maximum_x,
            minimum_y,
            maximum_y,
            movement_id,
        )
        for movement_id, (
            minimum_x,
            minimum_y,
            maximum_x,
            maximum_y,
        ) in bounds.items()
    )
    active: list[tuple[float, float, float, str]] = []
    for minimum_x, maximum_x, minimum_y, maximum_y, movement_id in records:
        active = [record for record in active if record[0] >= minimum_x]
        geometry = geometries[movement_id]
        for _, other_minimum_y, other_maximum_y, other_id in active:
            other_geometry = geometries[other_id]
            if geometry.source_lane_role_id == other_geometry.source_lane_role_id:
                continue
            if maximum_y < other_minimum_y or other_maximum_y < minimum_y:
                continue
            candidates.add(tuple(sorted((movement_id, other_id))))
        active.append((maximum_x, minimum_y, maximum_y, movement_id))

    by_destination: dict[str, list[str]] = defaultdict(list)
    for movement_id, geometry in geometries.items():
        if geometry.destination_lane_role_id:
            by_destination[geometry.destination_lane_role_id].append(movement_id)
    for movement_ids in by_destination.values():
        for movement_a_id, movement_b_id in itertools.combinations(
            sorted(movement_ids),
            2,
        ):
            if geometries[movement_a_id].source_lane_role_id == geometries[movement_b_id].source_lane_role_id:
                continue
            candidates.add((movement_a_id, movement_b_id))
    return tuple(sorted(candidates))


def _expanded_geometry_bounds(
    geometry: _MovementGeometry,
    *,
    extra_margin_m: float,
) -> tuple[float, float, float, float]:
    margin = geometry.half_width_m + extra_margin_m
    bboxes = geometry.poly_geoms
    return (
        min(pg.bbox[0] for pg in bboxes) - margin,
        min(pg.bbox[1] for pg in bboxes) - margin,
        max(pg.bbox[2] for pg in bboxes) + margin,
        max(pg.bbox[3] for pg in bboxes) + margin,
    )


def _movement_geometry(
    movement: CanonicalEntity,
    entities: dict[tuple[str, str], CanonicalEntity],
) -> _MovementGeometry | None:
    variants = tuple(movement.payload.get("variants", ()))
    path_id = str(movement.payload.get("internal_path_id", ""))
    path_entity = entities.get(("internal_path", path_id))
    if not variants or path_entity is None:
        return None
    path_variants = tuple(path_entity.payload.get("path_variants", ()))
    incompatible_signatures = set(_incompatible_path_signatures(movement))
    polylines: list[tuple[tuple[float, float], ...]] = []
    widths: list[float] = []
    for path_variant in path_variants:
        if str(path_variant.get("path_signature", "")) in incompatible_signatures:
            continue
        path = path_variant.get("path", {})
        points: list[tuple[float, float]] = []
        for segment in path.get("segments", ()):
            shape = tuple((float(point[0]), float(point[1])) for point in segment.get("shape_xy", ()))
            if not shape:
                continue
            if points and points[-1] == shape[0]:
                points.extend(shape[1:])
            else:
                points.extend(shape)
            width = segment.get("width_m")
            if isinstance(width, (int, float)) and width > 0:
                widths.append(float(width))
        if len(points) >= 2:
            polylines.append(tuple(points))
    if not polylines:
        return None
    first_variant = variants[0]
    return _MovementGeometry(
        polylines=tuple(polylines),
        half_width_m=(max(widths) / 2.0 if widths else 1.6),
        source_boundary_port_id=str(
            first_variant.get("source_boundary_port_id", "")
        ),
        source_lane_role_id=str(first_variant.get("source_lane_role_id", "")),
        destination_lane_role_id=str(first_variant.get("destination_lane_role_id", "")),
    )


def _incompatible_path_signatures(
    movement: CanonicalEntity,
) -> tuple[str, ...]:
    return tuple(
        sorted(
            str(variant.get("path_signature", ""))
            for variant in movement.payload.get("variants", ())
            if "incompatible" in set(map(str, variant.get("mode_classes", ()))) and variant.get("path_signature")
        )
    )


def _all_movement_variants_permission_incompatible(
    movement: CanonicalEntity,
) -> bool:
    variants = tuple(movement.payload.get("variants", ()))
    return bool(variants) and all(
        "incompatible" in set(map(str, variant.get("mode_classes", ()))) for variant in variants
    )


def _is_pedestrian_crossing_movement(
    movement: CanonicalEntity,
) -> bool:
    return any(
        variant.get("movement_kind") == "pedestrian-crossing-occupancy"
        for variant in movement.payload.get("variants", ())
    )


def _movement_path_status(
    movement: CanonicalEntity,
    entities: dict[tuple[str, str], CanonicalEntity],
) -> str:
    path_id = str(movement.payload.get("internal_path_id", ""))
    path_entity = entities.get(("internal_path", path_id))
    if path_entity is None:
        return "missing"
    statuses = {
        str(path_variant.get("path", {}).get("status", "missing"))
        for path_variant in path_entity.payload.get("path_variants", ())
    }
    return statuses.pop() if len(statuses) == 1 else "mixed"


def _pair_sq_distances_arrays(
    ax: np.ndarray,
    ay: np.ndarray,
    bx: np.ndarray,
    by: np.ndarray,
    dx1: np.ndarray,
    dy1: np.ndarray,
    l1: np.ndarray,
    sl1: np.ndarray,
    cx: np.ndarray,
    cy: np.ndarray,
    dx: np.ndarray,
    dy: np.ndarray,
    dx2: np.ndarray,
    dy2: np.ndarray,
    l2: np.ndarray,
    sl2: np.ndarray,
) -> np.ndarray:
    m1 = l1 > 0.0
    m2 = l2 > 0.0

    r = np.where(m2, np.minimum(1.0, np.maximum(0.0, ((ax - cx) * dx2 + (ay - cy) * dy2) / sl2)), 0.0)
    rx = ax - (cx + r * dx2)
    ry = ay - (cy + r * dy2)
    d2 = rx * rx + ry * ry

    r = np.where(m2, np.minimum(1.0, np.maximum(0.0, ((bx - cx) * dx2 + (by - cy) * dy2) / sl2)), 0.0)
    rx = bx - (cx + r * dx2)
    ry = by - (cy + r * dy2)
    d2 = np.minimum(d2, rx * rx + ry * ry)

    r = np.where(m1, np.minimum(1.0, np.maximum(0.0, ((cx - ax) * dx1 + (cy - ay) * dy1) / sl1)), 0.0)
    rx = cx - (ax + r * dx1)
    ry = cy - (ay + r * dy1)
    d2 = np.minimum(d2, rx * rx + ry * ry)

    r = np.where(m1, np.minimum(1.0, np.maximum(0.0, ((dx - ax) * dx1 + (dy - ay) * dy1) / sl1)), 0.0)
    rx = dx - (ax + r * dx1)
    ry = dy - (ay + r * dy1)
    return np.minimum(d2, rx * rx + ry * ry)


def _evaluate_geometry_pairs(
    geometries: dict[str, _MovementGeometry],
    geometry_pairs: list[tuple[str, str]],
    *,
    envelope_margin_m: float,
) -> list[tuple[str, str, str, float, float | None]]:
    if not geometry_pairs:
        return []
    valid_pairs = [
        (a, b)
        for a, b in geometry_pairs
        if not (geometries[a].source_lane_role_id and geometries[a].source_lane_role_id == geometries[b].source_lane_role_id)
    ]
    if not valid_pairs:
        return []

    # Batched GEOS C++ distance screening across all candidate movement pairs.
    used_ids = {mid for pair in valid_pairs for mid in pair}
    finite_ids = {mid for mid in used_ids if all(np.isfinite(pg.pts).all() for pg in geometries[mid].poly_geoms)}
    ls_map = {
        mid: (
            shapely.MultiLineString(geometries[mid].polylines)
            if len(geometries[mid].polylines) > 1
            else shapely.LineString(geometries[mid].polylines[0])
        )
        for mid in finite_ids
    }
    finite_idx: list[int] = []
    for idx, (a, b) in enumerate(valid_pairs):
        if a in finite_ids and b in finite_ids:
            finite_idx.append(idx)
    dists_list = [math.inf] * len(valid_pairs)
    if finite_idx:
        arr_a = np.empty(len(finite_idx), dtype=object)
        arr_b = np.empty(len(finite_idx), dtype=object)
        for pos, idx in enumerate(finite_idx):
            a, b = valid_pairs[idx]
            arr_a[pos] = ls_map[a]
            arr_b[pos] = ls_map[b]
        for pos, d_val in zip(finite_idx, shapely.distance(arr_a, arr_b).tolist(), strict=False):
            dists_list[pos] = d_val

    # Concatenate every polyline's segments into one flat table for a single vectorized pass.
    seg_offsets: dict[tuple[str, int], int] = {}
    seg_chunks: list[_PolyGeom] = []
    offset = 0
    for mid in used_ids:
        for p_idx, pg in enumerate(geometries[mid].poly_geoms):
            seg_offsets[(mid, p_idx)] = offset
            seg_chunks.append(pg)
            offset += pg.ax.size

    pair_meta: list[tuple[int, str, str, bool, bool, float, bool, float | None]] = []
    batch_k: list[np.ndarray] = []
    batch_i: list[np.ndarray] = []
    batch_j: list[np.ndarray] = []
    batch_zero: list[np.ndarray] = []

    for orig_idx, ((a, b), d_raw) in enumerate(zip(valid_pairs, dists_list, strict=False)):
        ga, gb = geometries[a], geometries[b]
        same_dest = ga.destination_lane_role_id == gb.destination_lane_role_id
        same_src = bool(ga.source_boundary_port_id and ga.source_boundary_port_id == gb.source_boundary_port_id)
        env_dist = ga.half_width_m + gb.half_width_m + envelope_margin_m
        finite_d = math.isfinite(d_raw)
        if not same_dest and finite_d:
            if same_src:
                if d_raw > 1e-5:
                    continue
            elif d_raw > env_dist + 1e-5:
                continue

        if finite_d:
            tol = max(1e-5, abs(d_raw) * 1e-9)
            cutoff_sq = (d_raw + tol) ** 2
        else:
            cutoff_sq = math.inf
        multi_poly = len(ga.poly_geoms) > 1 or len(gb.poly_geoms) > 1
        interior_proper = False
        preserved_interior_angle: float | None = None
        seen_earlier_zero_poly = False
        local_i: list[np.ndarray] = []
        local_j: list[np.ndarray] = []
        local_zero: list[np.ndarray] = []
        for p1_idx, p1 in enumerate(ga.poly_geoms):
            p1x0, p1y0, p1x1, p1y1 = p1.bbox
            off1 = seg_offsets[(a, p1_idx)]
            for p2_idx, p2 in enumerate(gb.poly_geoms):
                p2x0, p2y0, p2x1, p2y1 = p2.bbox
                pdx = p1x0 - p2x1 if p1x0 > p2x1 else (p2x0 - p1x1 if p2x0 > p1x1 else 0.0)
                pdy = p1y0 - p2y1 if p1y0 > p2y1 else (p2y0 - p1y1 if p2y0 > p1y1 else 0.0)
                poly_d2 = pdx * pdx + pdy * pdy
                if (not finite_d or d_raw <= 1e-5) and poly_d2 <= 1e-18:
                    iv_angle = _interior_vertex_crossing_angle(p1.pts, p2.pts)
                    if iv_angle is not None:
                        interior_proper = True
                        if multi_poly and seen_earlier_zero_poly:
                            if preserved_interior_angle is None or iv_angle > preserved_interior_angle:
                                preserved_interior_angle = iv_angle
                elif poly_d2 > cutoff_sq + 1e-12:
                    continue
                if multi_poly and not seen_earlier_zero_poly and finite_d and d_raw == 0.0:
                    if shapely.distance(shapely.LineString(ga.polylines[p1_idx]), shapely.LineString(gb.polylines[p2_idx])) == 0.0:
                        seen_earlier_zero_poly = True
                ddx = np.maximum(0.0, np.maximum(p1.x0[:, None] - p2.x1, p2.x0 - p1.x1[:, None]))
                ddy = np.maximum(0.0, np.maximum(p1.y0[:, None] - p2.y1, p2.y0 - p1.y1[:, None]))
                box_d2 = ddx * ddx + ddy * ddy
                ii, jj = np.nonzero(box_d2 <= cutoff_sq + 1e-12)
                if ii.size == 0 and same_dest:
                    ii, jj = np.nonzero(np.ones(box_d2.shape, dtype=bool))
                if ii.size > 0:
                    local_i.append(ii + off1)
                    local_j.append(jj + seg_offsets[(b, p2_idx)])
                    local_zero.append(box_d2[ii, jj] <= 1e-8)
        if not local_i:
            continue
        local_k = len(pair_meta)
        pair_meta.append((orig_idx, a, b, same_dest, same_src, env_dist, interior_proper, preserved_interior_angle))
        ci = local_i[0] if len(local_i) == 1 else np.concatenate(local_i)
        cj = local_j[0] if len(local_j) == 1 else np.concatenate(local_j)
        cz = local_zero[0] if len(local_zero) == 1 else np.concatenate(local_zero)
        batch_k.append(np.full(ci.size, local_k, dtype=np.int32))
        batch_i.append(ci)
        batch_j.append(cj)
        batch_zero.append(cz)

    results: dict[int, tuple[str, float, float | None]] = {}
    if pair_meta and seg_chunks:
        g_ax = np.concatenate([pg.ax for pg in seg_chunks])
        g_ay = np.concatenate([pg.ay for pg in seg_chunks])
        g_bx = np.concatenate([pg.bx for pg in seg_chunks])
        g_by = np.concatenate([pg.by for pg in seg_chunks])
        g_x0 = np.concatenate([pg.x0 for pg in seg_chunks])
        g_x1 = np.concatenate([pg.x1 for pg in seg_chunks])
        g_y0 = np.concatenate([pg.y0 for pg in seg_chunks])
        g_y1 = np.concatenate([pg.y1 for pg in seg_chunks])
        g_dx = np.concatenate([pg.dx for pg in seg_chunks])
        g_dy = np.concatenate([pg.dy for pg in seg_chunks])
        g_lsq = np.concatenate([pg.len_sq for pg in seg_chunks])
        g_slsq = np.concatenate([pg.safe_len_sq for pg in seg_chunks])

        all_k = np.concatenate(batch_k)
        all_i = np.concatenate(batch_i)
        all_j = np.concatenate(batch_j)
        all_zero = np.concatenate(batch_zero)
        n_pairs = len(pair_meta)
        pair_proper = np.array([m[6] for m in pair_meta], dtype=bool)
        pair_collinear = np.zeros(n_pairs, dtype=bool)

        zero_idx = np.nonzero(all_zero)[0]
        is_hit = np.zeros(all_k.size, dtype=bool)
        if zero_idx.size > 0:
            zi, zj = all_i[zero_idx], all_j[zero_idx]
            o1 = g_dx[zi] * (g_ay[zj] - g_ay[zi]) - g_dy[zi] * (g_ax[zj] - g_ax[zi])
            o2 = g_dx[zi] * (g_by[zj] - g_ay[zi]) - g_dy[zi] * (g_bx[zj] - g_ax[zi])
            o3 = g_dx[zj] * (g_ay[zi] - g_ay[zj]) - g_dy[zj] * (g_ax[zi] - g_ax[zj])
            o4 = g_dx[zj] * (g_by[zi] - g_ay[zj]) - g_dy[zj] * (g_bx[zi] - g_ax[zj])
            is_prop = (o1 * o2 < 0.0) & (o3 * o4 < 0.0)
            if is_prop.any():
                pair_proper[all_k[zero_idx[is_prop]]] = True
            col_cand = (~is_prop) & (np.abs(o1) <= 1e-9) & (np.abs(o2) <= 1e-9) & (np.abs(o3) <= 1e-9) & (np.abs(o4) <= 1e-9)
            is_col = np.zeros(zero_idx.size, dtype=bool)
            if col_cand.any():
                ci, cj = zi[col_cand], zj[col_cand]
                is_col[col_cand] = (
                    (np.maximum(g_x0[ci], g_x0[cj]) < np.minimum(g_x1[ci], g_x1[cj]) - 1e-9)
                    | (np.maximum(g_y0[ci], g_y0[cj]) < np.minimum(g_y1[ci], g_y1[cj]) - 1e-9)
                )
                if is_col.any():
                    pair_collinear[all_k[zero_idx[is_col]]] = True
            is_hit[zero_idx] = is_prop | is_col

        d2 = np.zeros(all_k.size, dtype=np.float64)
        non_hit = np.nonzero(~is_hit)[0]
        if non_hit.size > 0:
            ni, nj = all_i[non_hit], all_j[non_hit]
            d2[non_hit] = _pair_sq_distances_arrays(
                g_ax[ni], g_ay[ni], g_bx[ni], g_by[ni], g_dx[ni], g_dy[ni], g_lsq[ni], g_slsq[ni],
                g_ax[nj], g_ay[nj], g_bx[nj], g_by[nj], g_dx[nj], g_dy[nj], g_lsq[nj], g_slsq[nj],
            )

        pair_d2_min = np.full(n_pairs, np.inf, dtype=np.float64)
        np.minimum.at(pair_d2_min, all_k, d2)
        pair_min_dist = np.sqrt(pair_d2_min)

        near_win = np.nonzero(d2 <= pair_d2_min[all_k] + 1e-15 * np.maximum(1.0, pair_d2_min[all_k]))[0]
        win = near_win[np.sqrt(d2[near_win]) == pair_min_dist[all_k[near_win]]]
        pair_best_angle = np.full(n_pairs, -1.0, dtype=np.float64)
        if win.size > 0:
            wi, wj, wk = all_i[win], all_j[win], all_k[win]
            valid = (g_lsq[wi] > 0.0) & (g_lsq[wj] > 0.0)
            if valid.any():
                vi, vj, vk = wi[valid], wj[valid], wk[valid]
                dx1, dy1, dx2, dy2 = g_dx[vi], g_dy[vi], g_dx[vj], g_dy[vj]
                angles = np.degrees(np.arctan2(np.abs(dx1 * dy2 - dy1 * dx2), np.abs(dx1 * dx2 + dy1 * dy2)))
                np.maximum.at(pair_best_angle, vk, angles)

        for local_k, (orig_idx, _a, _b, same_dest, same_src, env_dist, _ip, iv_angle) in enumerate(pair_meta):
            min_d = float(pair_min_dist[local_k])
            raw_angle = float(pair_best_angle[local_k])
            angle = None if raw_angle < 0.0 else raw_angle
            if iv_angle is not None and min_d == 0.0 and (angle is None or iv_angle > angle):
                angle = iv_angle
            if same_dest:
                results[orig_idx] = ("shared-destination-merge", min_d, angle)
            elif pair_proper[local_k]:
                results[orig_idx] = ("centerline-crossing", min_d, angle)
            elif pair_collinear[local_k]:
                results[orig_idx] = ("collinear-path-overlap", min_d, angle)
            elif not same_src and min_d <= env_dist and angle is not None and angle >= 20.0:
                results[orig_idx] = ("lane-envelope-proximity", min_d, angle)

    return [
        (a, b, res[0], res[1], res[2])
        for orig_idx, (a, b) in enumerate(valid_pairs)
        if (res := results.get(orig_idx)) is not None
    ]


def _interior_vertex_crossing_angle(first: np.ndarray, second: np.ndarray) -> float | None:
    """Recognize a centerline crossing represented by a shared inner vertex."""
    if first.shape[0] < 3 or second.shape[0] < 3:
        return None
    f_int = first[1:-1]
    s_int = second[1:-1]
    dx = f_int[:, 0:1] - s_int[:, 0]
    dy = f_int[:, 1:2] - s_int[:, 1]
    hi, hj = np.nonzero((np.abs(dx) <= 1e-9) & (np.abs(dy) <= 1e-9))
    if hi.size == 0:
        return None
    best: float | None = None
    for i_raw, j_raw in zip(hi.tolist(), hj.tolist(), strict=False):
        if math.hypot(float(dx[i_raw, j_raw]), float(dy[i_raw, j_raw])) > 1e-9:
            continue
        i = i_raw + 1
        j = j_raw + 1
        angle = _crossing_angle(
            ((float(first[i - 1, 0]), float(first[i - 1, 1])), (float(first[i + 1, 0]), float(first[i + 1, 1]))),
            ((float(second[j - 1, 0]), float(second[j - 1, 1])), (float(second[j + 1, 0]), float(second[j + 1, 1]))),
        )
        if angle is not None and angle > 1e-6 and (best is None or angle > best):
            best = angle
    return best


def _crossing_angle(
    first: tuple[tuple[float, float], tuple[float, float]],
    second: tuple[tuple[float, float], tuple[float, float]],
) -> float | None:
    first_vector = (first[1][0] - first[0][0], first[1][1] - first[0][1])
    second_vector = (second[1][0] - second[0][0], second[1][1] - second[0][1])
    if not math.hypot(*first_vector) or not math.hypot(*second_vector):
        return None
    cross = first_vector[0] * second_vector[1] - first_vector[1] * second_vector[0]
    dot = first_vector[0] * second_vector[0] + first_vector[1] * second_vector[1]
    return math.degrees(math.atan2(abs(cross), abs(dot)))
