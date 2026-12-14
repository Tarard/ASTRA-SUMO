"""Properties of the OSM cleanup workflow's gates, stage list and project record, drawn from the bugs fixed in
``core/osm_workflow``."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
from unittest import mock

from hypothesis import given, settings, strategies as st

from astra_sumo.core.candidate_contracts import file_sha256
from astra_sumo.core.osm_workflow import cleanup
from astra_sumo.core.osm_workflow.helpers import (
    _boundary_completeness_gate_value,
    _build_gate_value,
    _connection_mode_gate_value,
    _gate_value,
)
from astra_sumo.core.osm_workflow.record import _STAGES, write_osm_workflow_record
from astra_sumo.core.osm_workflow.stages import (
    _REVIEW_GATE_DEFAULT_REASONS,
    _cleanup_outcome,
    _cleanup_review_required_gates,
    _tls_gate_value,
)

_GATE_WORDS = ("pass", "review_required", "blocked", "fail", "skipped", "not_applicable", "not_started", "partial")
_GATES = ("network_build", "tls_reality_audit", "topology_audit", "routeability_audit", "connection_mode_audit",
          "boundary_completeness", "connectivity")
_RECORD_WORDS = {"pass", "review_required", "blocked", "not_applicable"}


@given(st.booleans(), st.sampled_from(_GATE_WORDS), st.lists(st.sampled_from(_GATES), max_size=3))
def test_open_review_gates_cap_a_sound_run_at_review_required_and_never_fail_it(structure_ok, tls_gate, review_gates):
    """438a3a84: a run fails only for an unsound structure or a traffic-light gate that is neither pass nor
    review_required; otherwise it passes exactly when no review is open and needs review with any gate open, so
    adding an open review gate never fails a run and never lets it pass."""
    status, claim = _cleanup_outcome(structure_ok, tls_gate, review_gates)
    sound = structure_ok and tls_gate in {"pass", "review_required"}
    assert status in {"pass", "review_required", "fail"}
    assert (status == "fail") == (not sound) and (claim == "construction-invalid") == (not sound)
    assert (status == "pass") == (sound and tls_gate == "pass" and not review_gates)
    more = _cleanup_outcome(structure_ok, tls_gate, [*review_gates, "network_build"])[0]
    assert more == ("review_required" if sound else "fail")


@st.composite
def gate_reports(draw):
    reports, status = {}, {}
    for gate in draw(st.lists(st.sampled_from(_GATES), unique=True)):
        report = draw(st.sampled_from([None, {}, {"reason": ""}, {"reason": "  named_reason "},
                                       {"osm_access_correction": {"connectivity_review_required": True}},
                                       {"reason": "named_reason",
                                        "osm_access_correction": {"connectivity_review_required": True}},
                                       {"osm_access_correction": {"connectivity_review_required": False}}]))
        reports[gate] = report
        if draw(st.integers(0, 5)):
            status[gate] = draw(st.sampled_from(_GATE_WORDS))
    for gate in draw(st.lists(st.sampled_from(_GATES), unique=True)):
        status.setdefault(gate, draw(st.sampled_from(_GATE_WORDS)))
    return status, reports, draw(st.lists(st.sampled_from(_GATES), unique=True))


@given(gate_reports())
def test_review_gates_are_the_reported_gates_at_review_required_each_with_a_reason(case):
    """438a3a84: the gates that hold a run at review are exactly the gates with a report whose value is
    review_required, or blocked where blocked is declared to mean review, in report order; each carries the report's
    reason, else the access-correction reason, else its default, and the reason is never empty."""
    status, reports, blocked_review = case
    entries = _cleanup_review_required_gates(status, reports, review_when_blocked=blocked_review)
    expected = [gate for gate in reports
                if status.get(gate) == "review_required" or (status.get(gate) == "blocked" and gate in blocked_review)]
    assert [entry["gate"] for entry in entries] == expected
    for entry in entries:
        report = reports[entry["gate"]] or {}
        if (report.get("reason") or "").strip():
            assert entry["reason"] == "named_reason"
        elif (report.get("osm_access_correction") or {}).get("connectivity_review_required"):
            assert entry["reason"] == "newly_allowed_modes_require_connectivity_review"
        else:
            assert entry["reason"] == _REVIEW_GATE_DEFAULT_REASONS.get(entry["gate"], "review_required")
        assert entry["reason"]
    assert _cleanup_outcome(True, "pass", [entry["gate"] for entry in entries])[0] == (
        "review_required" if expected else "pass")
    assert _cleanup_review_required_gates(status, reports) == [
        entry for entry in entries if status.get(entry["gate"]) == "review_required"]


_STATUS = st.sampled_from([None, "pass", "review_required", "blocked", "fail", "measured", "", "error"])


@given(_STATUS, st.sampled_from([None, "", "  ", "out/osm.net.xml"]),
       st.lists(st.sampled_from(["sumo_binaries_missing", "interior_gap", "edges_off_boundary_paths"]), unique=True),
       st.sampled_from([None, "pass", "pending"]))
def test_gate_values_keep_review_states_and_send_everything_unknown_to_fail(status, net_file, reasons, tls_review):
    """438a3a84, 9557016d: a gate value is one of the gate words. A build that needs review and wrote a network
    stays review_required; a boundary audit blocked only for missing SUMO binaries stays blocked and needs review
    when it also has findings; a status no gate knows fails, and no report at all is skipped."""
    report = {key: value for key, value in (("status", status), ("net_file", net_file)) if value is not None}
    plain = _gate_value(report)
    assert plain == (status if status in {"pass", "blocked"} else "fail")
    build = _build_gate_value(report)
    assert build == ("review_required" if status == "review_required" and (net_file or "").strip() else plain)
    assert _connection_mode_gate_value(None) == _boundary_completeness_gate_value(None) == "skipped"
    assert _connection_mode_gate_value(report) == (status if status in {"pass", "review_required", "fail"} else "fail")
    boundary = _boundary_completeness_gate_value({**report, "reasons": reasons})
    if (status is None or status == "blocked") and "sumo_binaries_missing" in reasons:
        assert boundary == ("review_required" if len(reasons) > 1 else "blocked")
    else:
        assert boundary == (status if status in {"pass", "review_required"} else "fail")
    summary = {} if tls_review is None else {"tls_reality_review_status": tls_review}
    assert _tls_gate_value(report, summary) == ("review_required" if plain == "pass" and tls_review != "pass" else plain)
    assert {plain, build, boundary} <= set(_GATE_WORDS)


@given(st.lists(st.booleans(), max_size=9))
def test_the_workflow_runs_its_stages_in_order_and_ends_at_the_first_stage_that_sets_a_result(ends):
    """f605d71d: the stages run one after another on one run state; the first stage that sets the result ends the
    run, no later stage is called, and that result is returned."""
    called = []

    def stage(index: int, sets_result: bool):
        def run(state) -> None:
            assert state.result is None and (state.bbox, state.profile) == ("1,2,3,4", "standard")
            called.append(index)
            if sets_result:
                state.result = {"status": "blocked", "stage": index}
        return run

    with mock.patch.object(cleanup, "_STAGES", tuple(stage(index, sets) for index, sets in enumerate(ends))):
        result = cleanup.run_osm_cleanup_workflow(output_dir=Path("unused"), bbox="1,2,3,4")
    first = ends.index(True) if True in ends else None
    assert called == list(range(len(ends) if first is None else first + 1))
    assert result == (None if first is None else {"status": "blocked", "stage": first})


_STAGE_NAMES = [name for name, _ in _STAGES]


@st.composite
def workflow_reports(draw):
    names = draw(st.lists(st.sampled_from([*_STAGE_NAMES, "zz_extra_gate", "another_gate"]), unique=True))
    gates = {name: draw(st.sampled_from(_GATE_WORDS)) for name in names}
    review = [{"gate": name, "reason": draw(st.sampled_from(["", "named_reason"]))}
              for name in names if draw(st.integers(0, 3)) == 0]
    report = {"status": draw(st.sampled_from(["pass", "review_required", "fail", "blocked"])), "gate_status": gates,
              "review_required_gates": review, "claim_status": "diagnostic-demo",
              "warnings": [f"warning {index}" for index in range(draw(st.integers(0, 25)))]}
    for name in ("netedit", "sumo_gui"):
        if draw(st.booleans()):
            report[f"{name}_status"] = "skipped"
    if draw(st.booleans()):
        report["tls_aggregation_status"] = "variant_created_for_review"
    return report, draw(st.booleans()), draw(st.booleans())


@settings(max_examples=50)
@given(workflow_reports())
def test_the_project_record_lists_every_gate_once_in_stage_order_with_one_of_four_status_words(case):
    """86c22acb: the record holds one row per gate of the run, known stages in workflow order and others after them,
    each with pass, review_required, blocked or not_applicable; the first incomplete stage is the first row that is
    neither pass nor not_applicable, the next action names it, the handoff repeats both and lists only networks
    and inputs that exist, with their hashes, and no input file is changed."""
    report, with_source, with_network = case
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source, network = root / "source.osm.xml", root / "run" / "osm.net.xml"
        source.write_text("<osm/>", encoding="utf-8")
        network.parent.mkdir()
        if with_network:
            network.write_text("<net/>", encoding="utf-8")
        report = {**report, "net_file": str(network),
                  "build": {"source_osm_file": str(source if with_source else root / "missing.osm.xml")}}
        summary = write_osm_workflow_record(report, output_dir=root / "run")
        manifest = json.loads(Path(summary["workflow_record_file"]).read_text(encoding="utf-8"))
        handoff = json.loads(Path(summary["network_handoff_file"]).read_text(encoding="utf-8"))
        assert source.read_text(encoding="utf-8") == "<osm/>"
        assert handoff["workflow"]["sha256"] == file_sha256(Path(summary["workflow_record_file"]))
        assert handoff["networks"] == ({"passenger": {"path": str(network.resolve()), "sha256": file_sha256(network),
                                                      "bytes": 6}} if with_network else {})
        assert [row["role"] for row in manifest["inputs"]] == (["source_osm"] if with_source else [])
        assert all(row["sha256"] == file_sha256(source) for row in manifest["inputs"])
    gates = report["gate_status"]
    stages = manifest["stages"]
    known = [name for name in _STAGE_NAMES if name in gates]
    assert [row["stage"] for row in stages] == [*known, *sorted(set(gates) - set(_STAGE_NAMES))]
    assert {row["status"] for row in stages} <= _RECORD_WORDS
    assert sum(manifest["stage_counts"].values()) == len(stages) and set(manifest["stage_counts"]) == _RECORD_WORDS
    reviewed = {row["gate"] for row in report["review_required_gates"]}
    for row in stages:
        if row["stage"] in reviewed:
            assert row["status"] == "review_required"
        elif gates[row["stage"]] == "pass":
            assert row["status"] == "pass"
        elif gates[row["stage"]] in {"skipped", "not_applicable"}:
            assert row["status"] == "not_applicable"
        elif gates[row["stage"]] in {"fail", "blocked", "not_started", "partial"} and row["status"] == "blocked":
            assert row["reason"] == gates[row["stage"]]
        assert row["status"] == "pass" or row.get("reason") or row["stage"] in reviewed
    incomplete = [row for row in stages if row["status"] not in {"pass", "not_applicable"}]
    first = incomplete[0] if incomplete else None
    assert manifest["first_incomplete_stage"] == handoff["first_incomplete_stage"] == summary["first_incomplete_stage"] == (
        first["stage"] if first else None)
    action = manifest["next_action"]
    assert action == handoff["next_action"] == summary["next_action"]
    if first is None:
        assert action == "hand_the_network_on"
    else:
        assert action.startswith(("return_to_" if first["status"] == "blocked" else "review_") + first["stage"] + ":")
    assert manifest["status"] == handoff["construction_decision"] == report["status"]
    assert len(manifest["warnings"]) == min(len(report["warnings"]), 20) and handoff["calibration_status"] == "not_run"
