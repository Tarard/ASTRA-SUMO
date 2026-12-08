from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


VEHICLE_CORE_TYPES = {
    "highway.primary",
    "highway.secondary",
    "highway.tertiary",
    "highway.unclassified",
    "highway.residential",
    "highway.living_street",
}


@dataclass(frozen=True)
class ModalRole:
    modal_primary_role: str
    modal_aggregation_decision: str
    modal_review_action: str
    modal_reason: str
    modal_risk_flags: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "modal_primary_role": self.modal_primary_role,
            "modal_aggregation_decision": self.modal_aggregation_decision,
            "modal_review_action": self.modal_review_action,
            "modal_reason": self.modal_reason,
            "modal_risk_flags": list(self.modal_risk_flags),
        }


def classify_modal_role_from_edge(edge: Mapping[str, Any]) -> ModalRole:
    type_id = str(edge.get("type", "") or "")
    function = str(edge.get("function", "") or "")
    text = " ".join(
        str(edge.get(key, "") or "").lower() for key in ("id", "type", "function", "allow", "disallow", "name")
    )
    if type_id.startswith("railway."):
        return _modal_role(
            "rail", "never_join", "railway edge must not be joined into vehicle core", ("railway_present",)
        )
    if type_id in {"highway.motorway", "highway.trunk"} or type_id.endswith("_link"):
        return _modal_role(
            "ramp",
            "never_join",
            "motorway/trunk/link geometry uses ramp or interchange semantics",
            ("ramp_or_interchange",),
        )
    if any(token in text for token in ("bridge", "tunnel", "layer=")):
        return _modal_role(
            "grade_separated",
            "never_join",
            "bridge/tunnel/layer evidence blocks same-level joining",
            ("grade_separation",),
        )
    if "roundabout" in text:
        return _modal_role("roundabout", "never_join", "roundabout topology should be preserved", ("roundabout",))
    if function in {"crossing", "walkingarea"} or "footway" in type_id or "crossing" in type_id:
        return _modal_role(
            "pedestrian",
            "shape_support",
            "pedestrian crossing/walkingarea supports review but not vehicle-core joining",
            ("pedestrian_support",),
        )
    if "cycleway" in type_id or "bicycle" in text:
        return _modal_role(
            "bicycle",
            "shape_support",
            "bicycle infrastructure is support evidence unless map/reference includes it in the core",
            ("bicycle_support",),
        )
    if "service" in type_id or any(
        token in text for token in ("driveway", "parking_aisle", "parking", "private", "alley")
    ):
        return _modal_role(
            "service",
            "protected_terminal",
            "service or parking access is a protected terminal by default",
            ("service_terminal_present",),
        )
    if type_id in VEHICLE_CORE_TYPES or "passenger" in text:
        return _modal_role("vehicle_core", "join_core", "ordinary passenger-drivable urban road", ())
    return _modal_role(
        "unknown", "review_required", "modal role is unknown from SUMO edge attributes", ("unknown_modal_role",)
    )


def _modal_role(primary: str, decision: str, reason: str, flags: tuple[str, ...]) -> ModalRole:
    return ModalRole(
        modal_primary_role=primary,
        modal_aggregation_decision=decision,
        modal_review_action=_modal_review_action(decision),
        modal_reason=reason,
        modal_risk_flags=flags,
    )


def _modal_review_action(decision: str) -> str:
    if decision in {"never_join", "protected_terminal"}:
        return "exclude_from_join"
    if decision == "join_core":
        return "safe_vehicle_core_candidate"
    if decision == "shape_support":
        return "review_modal_support"
    return "review_vehicle_core_boundary"
