"""Contract tests for the ``osm_workflow_tail`` compatibility extraction."""

from __future__ import annotations

import inspect
from pathlib import Path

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


def test_replay_and_its_batch_caller_share_the_module_tests_patch() -> None:
    # tests replace the replay where the batch looks it up, so both must be defined in teacher_replay
    from astra_sumo.core.osm_workflow import teacher_replay

    assert not hasattr(tail_module, "_run_direct_local_teacher_replay")
    assert not hasattr(tail_module, "run_scoped_teacher_tls_cell_batch")
    replay = getattr(facade, "_run_direct_local_teacher_replay")
    batch = getattr(facade, "run_scoped_teacher_tls_cell_batch")
    assert replay.__module__ == teacher_replay.__name__
    assert batch.__module__ == teacher_replay.__name__


def test_representative_tail_helpers_keep_behavior() -> None:
    assert tail_module._reference_scope_gate(None) == "skipped"
    assert tail_module._reference_scope_gate({"status": "pass"}) == "pass"
    assert tail_module._reference_scope_gate({"status": "blocked"}) == "blocked"
    assert tail_module._teacher_guided_queue_has_replay_candidates(None) is False
    assert tail_module._teacher_guided_queue_has_replay_candidates(
        {"ready_candidate_count": 2}
    ) is True
    assert tail_module._teacher_guided_queue_has_replay_candidates(
        {"expanded_scope_candidate_count": 1}
    ) is True
    assert tail_module._teacher_guided_queue_has_replay_candidates({}) is False
    assert tail_module._tls_semantic_delta_score(None) == 0
    assert tail_module._tls_semantic_delta_score(
        {"network_structural_missing_counts": {"tls_controlled_connection_count": 3}}
    ) == 3
    assert tail_module._movement_rebuild_mismatch_score(None) == 0
    assert tail_module._movement_rebuild_mismatch_score(
        {"junction_pattern_mismatch_count": 4}
    ) == 4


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


def test_tls_movement_smoke_ignores_stale_output_files(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    net_file.write_text(
        """<net>
    <edge id="a"><lane id="a_0" index="0" allow="passenger"/></edge>
    <edge id="b"><lane id="b_0" index="0" allow="passenger"/></edge>
    <connection from="a" to="b" fromLane="0" toLane="0" tl="J" linkIndex="0"/>
</net>""",
        encoding="utf-8",
    )
    output_dir = tmp_path / "smoke"
    output_dir.mkdir()
    summary_file = output_dir / "m.sum.xml"
    tripinfo_file = output_dir / "m.ti.xml"
    summary_file.write_text(
        '<summary><step loaded="1" inserted="1" arrived="1" teleports="0" collisions="0"/></summary>',
        encoding="utf-8",
    )
    tripinfo_file.write_text("<tripinfos/>", encoding="utf-8")

    report = tail_module._run_tls_movement_routeability_smoke(
        net_file=net_file,
        controller_id="J",
        output_dir=output_dir,
        prefix="candidate",
        sumo_binary="sumo",
        timeout_seconds=1.0,
        command_runner=lambda *_args, **_kwargs: {"status": "pass", "returncode": 0},
    )

    assert report["status"] == "blocked"
    assert report["arrived"] == -1
    assert not summary_file.exists()
    assert not tripinfo_file.exists()
