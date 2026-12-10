from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import model_validator

from .base import ContractModel, StableToken
from .ids import require_stable_id, stable_id


PedestrianControlKind = Literal[
    "signalized",
    "priority-unsignalized",
    "unprioritized-unsignalized",
    "unknown-unsignalized",
    "runtime-special",
    "shared-space-or-unsupported",
]


class PedestrianCrossingReviewSubject(ContractModel):
    """Stable, raw-ID-free subject for one unmodeled pedestrian crossing."""

    schema_id: str = "torii.corridor.pedestrian-crossing-review-subject/v1"
    review_subject_id: StableToken
    facility_kind: Literal["pedestrian-crossing"]
    control_kind: PedestrianControlKind
    crossing_shape_xy: tuple[tuple[float, float], ...]
    crossing_width_m: float | None
    source_endpoint_shape_xy: tuple[tuple[float, float], ...]
    destination_endpoint_shape_xy: tuple[tuple[float, float], ...]
    crossed_edge_signatures: tuple[StableToken, ...]
    position_xy: tuple[float, float] | None
    physical_cell_id: StableToken | None
    boundary_port_ids: tuple[StableToken, ...]
    permission_contract: dict[str, Any]
    rejection_reasons: tuple[str, ...]
    machine_question: str
    required_observations: tuple[str, ...]

    @model_validator(mode="after")
    def validate_subject(self) -> PedestrianCrossingReviewSubject:
        require_stable_id(self.review_subject_id, kind="review")
        if self.physical_cell_id is not None:
            require_stable_id(self.physical_cell_id, kind="cell")
        for port_id in self.boundary_port_ids:
            require_stable_id(port_id, kind="port")
        for signature in self.crossed_edge_signatures:
            require_stable_id(signature, kind="signature")
        points = (
            *self.crossing_shape_xy,
            *self.source_endpoint_shape_xy,
            *self.destination_endpoint_shape_xy,
        )
        if self.position_xy is not None:
            points = (*points, self.position_xy)
        if any(not math.isfinite(coordinate) for point in points for coordinate in point):
            raise ValueError("Pedestrian review geometry must be finite.")
        if self.crossing_width_m is not None and (
            not math.isfinite(self.crossing_width_m)
            or self.crossing_width_m <= 0
        ):
            raise ValueError("Pedestrian review width must be positive and finite.")
        if not self.rejection_reasons or not self.required_observations:
            raise ValueError(
                "Pedestrian review subjects require rejection reasons and observations."
            )
        semantic_subject = {
            "facility_kind": self.facility_kind,
            "control_kind": self.control_kind,
            "crossing_shape_xy": self.crossing_shape_xy,
            "crossing_width_m": self.crossing_width_m,
            "source_endpoint_shape_xy": self.source_endpoint_shape_xy,
            "destination_endpoint_shape_xy": self.destination_endpoint_shape_xy,
            "crossed_edge_signatures": self.crossed_edge_signatures,
        }
        expected_id = stable_id("review", semantic_subject)
        if self.review_subject_id != expected_id:
            raise ValueError(
                "Pedestrian review subject ID does not match its semantic identity."
            )
        return self


class PedestrianCoverageGap(ContractModel):
    """Stable review entity for one pedestrian facility outside model coverage."""

    schema_id: str = "torii.corridor.pedestrian-coverage-gap/v1"
    coverage_gap_id: StableToken
    review_subject_id: StableToken
    crossing_signature: StableToken
    source_crossing_edge_signature: StableToken
    owner_candidate_physical_cell_ids: tuple[StableToken, ...]
    walkingarea_chain_candidate_signatures: tuple[StableToken, ...]
    crossed_edge_signatures: tuple[StableToken, ...]
    boundary_port_candidate_ids: tuple[StableToken, ...]
    affected_movement_candidate_ids: tuple[StableToken, ...]
    control_kind: PedestrianControlKind
    crossing_shape_xy: tuple[tuple[float, float], ...]
    crossing_width_m: float | None
    position_xy: tuple[float, float] | None
    permission_contract: dict[str, Any]
    rejection_reasons: tuple[str, ...]
    primary_classification: Literal[
        "safety-coverage-blocker",
        "structural-blocker",
        "review-task",
        "ood-evidence",
        "evidence-insufficiency",
    ]
    secondary_classifications: tuple[str, ...]
    ood_dimensions: tuple[str, ...]
    machine_question: str
    required_observations: tuple[str, ...]

    @model_validator(mode="after")
    def validate_gap(self) -> PedestrianCoverageGap:
        require_stable_id(self.coverage_gap_id, kind="coverage")
        require_stable_id(self.review_subject_id, kind="review")
        require_stable_id(self.crossing_signature, kind="signature")
        require_stable_id(
            self.source_crossing_edge_signature,
            kind="signature",
        )
        for cell_id in self.owner_candidate_physical_cell_ids:
            require_stable_id(cell_id, kind="cell")
        for signature in (
            *self.walkingarea_chain_candidate_signatures,
            *self.crossed_edge_signatures,
        ):
            require_stable_id(signature, kind="signature")
        for port_id in self.boundary_port_candidate_ids:
            require_stable_id(port_id, kind="port")
        for movement_id in self.affected_movement_candidate_ids:
            require_stable_id(movement_id, kind="movement")
        points = self.crossing_shape_xy
        if self.position_xy is not None:
            points = (*points, self.position_xy)
        if any(
            not math.isfinite(coordinate)
            for point in points
            for coordinate in point
        ):
            raise ValueError("Pedestrian coverage-gap geometry must be finite.")
        if self.crossing_width_m is not None and (
            not math.isfinite(self.crossing_width_m)
            or self.crossing_width_m <= 0
        ):
            raise ValueError(
                "Pedestrian coverage-gap width must be positive and finite."
            )
        if not self.rejection_reasons or not self.required_observations:
            raise ValueError(
                "Pedestrian coverage gaps require rejection reasons and observations."
            )
        expected_id = stable_id(
            "coverage",
            {
                "review_subject_id": self.review_subject_id,
                "crossing_signature": self.crossing_signature,
                "source_crossing_edge_signature": (
                    self.source_crossing_edge_signature
                ),
                "control_kind": self.control_kind,
            },
        )
        if self.coverage_gap_id != expected_id:
            raise ValueError(
                "Pedestrian coverage-gap ID does not match its semantic identity."
            )
        return self


def build_pedestrian_coverage_gap(
    subject: PedestrianCrossingReviewSubject,
) -> PedestrianCoverageGap:
    """Promote a legacy review subject into an exact stable coverage entity."""

    crossing_signature = stable_id(
        "signature",
        {
            "facility_kind": subject.facility_kind,
            "shape_xy": subject.crossing_shape_xy,
            "width_m": subject.crossing_width_m,
            "permission_contract": subject.permission_contract,
        },
    )
    walkingarea_signatures = tuple(
        stable_id(
            "signature",
            {
                "endpoint_role": role,
                "shape_xy": shape,
            },
        )
        for role, shape in (
            ("source", subject.source_endpoint_shape_xy),
            ("destination", subject.destination_endpoint_shape_xy),
        )
        if shape
    )
    ood_dimensions: set[str] = set()
    for reason in subject.rejection_reasons:
        if "owner" in reason:
            ood_dimensions.add("physical-cell-ownership")
        if "port" in reason:
            ood_dimensions.add("boundary-port-closure")
        if "continuation" in reason:
            ood_dimensions.add("walkingarea-continuation")
        if "permission" in reason:
            ood_dimensions.add("mode-permission")
    semantic_identity = {
        "review_subject_id": subject.review_subject_id,
        "crossing_signature": crossing_signature,
        "source_crossing_edge_signature": crossing_signature,
        "control_kind": subject.control_kind,
    }
    return PedestrianCoverageGap(
        coverage_gap_id=stable_id("coverage", semantic_identity),
        review_subject_id=subject.review_subject_id,
        crossing_signature=crossing_signature,
        source_crossing_edge_signature=crossing_signature,
        owner_candidate_physical_cell_ids=(
            (subject.physical_cell_id,)
            if subject.physical_cell_id is not None
            else ()
        ),
        walkingarea_chain_candidate_signatures=walkingarea_signatures,
        crossed_edge_signatures=subject.crossed_edge_signatures,
        boundary_port_candidate_ids=subject.boundary_port_ids,
        affected_movement_candidate_ids=(),
        control_kind=subject.control_kind,
        crossing_shape_xy=subject.crossing_shape_xy,
        crossing_width_m=subject.crossing_width_m,
        position_xy=subject.position_xy,
        permission_contract=subject.permission_contract,
        rejection_reasons=subject.rejection_reasons,
        primary_classification="safety-coverage-blocker",
        secondary_classifications=(
            ("review-required", "out-of-domain")
            if ood_dimensions
            else ("review-required",)
        ),
        ood_dimensions=tuple(sorted(ood_dimensions)),
        machine_question=subject.machine_question,
        required_observations=subject.required_observations,
    )
