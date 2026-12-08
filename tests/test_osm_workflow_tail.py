"""Contract tests for the ``osm_workflow_tail`` compatibility extraction."""

from __future__ import annotations

import inspect

from astra_sumo.core.network import network_plan
from astra_sumo.core import osm_workflow as facade
from astra_sumo.core.osm_workflow import stages as tail_module
from astra_sumo.core.road import road_scope


def _defined_functions(module: object) -> list[str]:
    """Function names whose definitions live in ``module`` (not re-imports)."""
    return [
        name
        for name, value in inspect.getmembers(module, inspect.isfunction)
        if getattr(value, "__module__", None) == module.__name__
    ]


def test_facade_reexports_every_tail_function() -> None:
    tail_functions = _defined_functions(tail_module)
    missing = [name for name in tail_functions if not hasattr(facade, name)]
    assert missing == [], missing

    mismatched = [
        name
        for name in tail_functions
        if getattr(facade, name) is not getattr(tail_module, name)
    ]
    assert mismatched == [], mismatched


def test_facade_preserves_pre_extraction_public_constants() -> None:
    assert facade.NETWORK_PLAN_QUESTION is network_plan.NETWORK_PLAN_QUESTION
    assert facade.ROAD_LEVEL_SCOPE_OPTIONS is road_scope.ROAD_LEVEL_SCOPE_OPTIONS
    assert facade.RECOMMENDED_ROAD_LEVEL_SCOPE is road_scope.RECOMMENDED_ROAD_LEVEL_SCOPE


def test_pending_traffic_light_map_review_needs_review_instead_of_failing() -> None:
    passing_tls = {"status": "pass"}
    assert tail_module._tls_gate_value(passing_tls, {"tls_reality_review_status": "pass"}) == "pass"
    assert tail_module._tls_gate_value(passing_tls, {"tls_reality_review_status": "review_required"}) == "review_required"
    assert tail_module._tls_gate_value({"status": "fail"}, {"tls_reality_review_status": "review_required"}) == "fail"

    assert tail_module._cleanup_outcome(True, "pass") == ("pass", "diagnostic-demo")
    assert tail_module._cleanup_outcome(True, "review_required") == ("review_required", "diagnostic-demo")
    assert tail_module._cleanup_outcome(True, "fail") == ("fail", "construction-invalid")
    assert tail_module._cleanup_outcome(False, "pass") == ("fail", "construction-invalid")
    assert tail_module._cleanup_outcome(False, "review_required") == ("fail", "construction-invalid")


def test_review_gates_cap_a_sound_cleanup_run_at_review_required() -> None:
    assert tail_module._cleanup_outcome(True, "pass", ("network_build",)) == ("review_required", "diagnostic-demo")
    assert tail_module._cleanup_outcome(True, "review_required", ("network_build",)) == (
        "review_required",
        "diagnostic-demo",
    )
    assert tail_module._cleanup_outcome(False, "pass", ("network_build",)) == ("fail", "construction-invalid")
    assert tail_module._cleanup_outcome(True, "fail", ("network_build",)) == ("fail", "construction-invalid")
    assert tail_module._cleanup_outcome(True, "blocked", ()) == ("fail", "construction-invalid")

    gate_status = {
        "network_build": "review_required",
        "tls_reality_audit": "pass",
        "topology_audit": "blocked",
        "routeability_audit": "review_required",
        "connection_mode_audit": "review_required",
        "reference_visual_detail": "pass",
    }
    reports = {
        "network_build": {"status": "review_required", "osm_access_correction": {"connectivity_review_required": True}},
        "reference_visual_detail": {"status": "pass"},
        "tls_reality_audit": {"tls_reality_review_status": "pass"},
        "topology_audit": {"status": "blocked"},
        "routeability_audit": {"status": "review_required", "reason": "unresolved_endpoint_mapping"},
        "connection_mode_audit": {"status": "review_required"},
    }
    entries = tail_module._cleanup_review_required_gates(gate_status, reports, review_when_blocked=("topology_audit",))
    by_gate = {entry["gate"]: entry["reason"] for entry in entries}
    assert set(by_gate) == {"network_build", "topology_audit", "routeability_audit", "connection_mode_audit"}
    assert by_gate["network_build"] == "newly_allowed_modes_require_connectivity_review"
    assert by_gate["routeability_audit"] == "unresolved_endpoint_mapping"
    assert all(reason for reason in by_gate.values())

    # A blocked gate caps only when the caller declares that blocked means review for it.
    entries = tail_module._cleanup_review_required_gates(gate_status, reports)
    assert "topology_audit" not in {entry["gate"] for entry in entries}
    assert tail_module._cleanup_review_required_gates({"network_build": "pass"}, {"network_build": {}}) == []
