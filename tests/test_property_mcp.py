"""Properties of the MCP tool contracts: the result envelope, the two profiles, the audits and the CLI agreement.

Each test states the general rule behind one fixed bug; the docstring names the commit or the regression test.
"""

from __future__ import annotations

import contextlib
import importlib.util
import inspect
import io
import json
import re
from pathlib import Path
from typing import Annotated

import anyio
import pytest
from hypothesis import assume, given, settings, strategies as st
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field

from astra_sumo import cli, server
from astra_sumo import mcp_contract_tools as contracts

DEFAULT_TOOL_NAMES = [
    "astra.preflight", "astra.config.inspect", "astra.run.compare", "astra.place.resolve", "astra.network.audit",
    "astra.network.compare", "astra.network.import_matsim", "astra.demand.audit", "astra.review.create",
]
NETEDIT_TOOL_NAMES = ["astra.netedit.open", "astra.netedit.observe", "astra.netedit.act", "astra.netedit.close"]
STEP_STATUSES = ["pass", "review_required", "blocked", "fail", "warn", "not_applicable", None]
RESULT_STATUSES = ["pass", "review_required", "blocked", "not_applicable", "measured", "no_effect", "fail"]
BOOTSTRAP = Path(__file__).resolve().parents[1] / "plugins" / "astra-sumo" / "scripts" / "bootstrap_mcp.py"

json_scalars = (st.none() | st.booleans() | st.integers(-10**9, 10**9)
                | st.floats(allow_nan=False, allow_infinity=False) | st.text(max_size=12))
json_values = st.recursive(
    json_scalars, lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=6), inner, max_size=3),
    max_leaves=8)
plain_token = st.text("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/", min_size=1, max_size=12)
optional_text = st.none() | st.text(max_size=12)
artifact_items = st.fixed_dictionaries(
    {}, optional={"role": optional_text, "path": optional_text, "sha256": optional_text, "media_type": optional_text,
                  "extra": json_values})
identifiers = st.from_regex(r"[a-z][a-z0-9_]{0,10}", fullmatch=True).filter(
    lambda name: name.isidentifier() and name not in {"self", "cls", "ctx"} and not __import__("keyword").iskeyword(name))


def _tools(profile: str | None = None) -> list:
    return anyio.run(server.create_server(profile).list_tools)


# The tools read their stage functions when they are called, so one server per profile serves every example.
SERVERS = {profile: server.create_server(profile) for profile in server.SUPPORTED_MCP_PROFILES}
PUBLISHED = {profile: anyio.run(SERVERS[profile].list_tools) for profile in SERVERS}


def _call(mcp_server: FastMCP, name: str, arguments: dict) -> dict:
    async def run() -> object:
        return await mcp_server.call_tool(name, arguments)
    return anyio.run(run)[1]


def _cli_json(argv: list[str]) -> tuple[int, dict]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = cli.main(argv)
    return code, json.loads(out.getvalue())


@pytest.mark.xfail(strict=True, reason=(
    "a report with artifacts=None: _result raises TypeError ('NoneType' object is not "
    'iterable)'
))
@given(raw=st.dictionaries(st.text(max_size=6), json_values, max_size=4),
       raw_status=st.none() | st.sampled_from(RESULT_STATUSES) | json_values,
       findings=st.none() | json_values, artifacts=st.none() | json_scalars | st.lists(artifact_items | json_scalars, max_size=4),
       status=st.none() | st.sampled_from(RESULT_STATUSES), summary=st.text(max_size=20),
       next_actions=st.none() | st.lists(st.text(max_size=8), max_size=3))
def test_the_result_envelope_takes_any_report_and_stays_a_json_document(
        raw, raw_status, findings, artifacts, status, summary, next_actions) -> None:
    """Result envelope of every MCP tool (tests/test_mcp_cli_contract_regressions.py, 9b43adfe): any report
    becomes an envelope without raising; the status is the explicit one, else the report's, else ``unknown``;
    the report is the unchanged payload; findings and artifacts are lists whatever the report holds; the
    envelope survives a JSON round trip."""
    raw = {**raw, "findings": findings, "artifacts": artifacts}
    if raw_status is not None:
        raw["status"] = raw_status
    before = json.dumps(raw, sort_keys=True)
    result = contracts._result(raw, summary=summary, status=status, next_actions=next_actions)
    assert json.dumps(raw, sort_keys=True) == before
    assert result.status == (status or str(raw.get("status") or "unknown"))
    assert result.payload == raw and result.summary == summary and result.next_actions == (next_actions or [])
    assert result.findings == (findings if isinstance(findings, list) else [])
    wanted = [item for item in artifacts if isinstance(item, dict)] if isinstance(artifacts, list) else []
    assert [(item.role, item.path, item.sha256, item.media_type) for item in result.artifacts] == [
        (item.get("role"), item.get("path"), item.get("sha256"), item.get("media_type")) for item in wanted]
    document = result.model_dump(mode="json")
    assert json.loads(json.dumps(document)) == document
    assert cli._exit_code(result) == cli._exit_code({"status": result.status})


@settings(max_examples=30)
@given(word=st.sampled_from(["default", "netedit"]), mask=st.lists(st.booleans(), min_size=7, max_size=7),
       left=st.sampled_from(["", " ", "\t", "\n "]), right=st.sampled_from(["", " ", "\n"]),
       other=st.text(st.characters(blacklist_characters="\x00", blacklist_categories=("Cs",)), max_size=12),
       from_environment=st.booleans())
def test_a_profile_is_read_without_case_or_padding_and_anything_else_is_refused(
        word, mask, left, right, other, from_environment) -> None:
    """tests/test_mcp_cli_contract_regressions.py::test_create_server_defaults_to_reduced_tool_surface and
    tests/test_mcp_bootstrap_regressions.py::test_mcp_config_starts_default_profile_with_exactly_nine_tools:
    every spelling of a profile, given as argument or as ``ASTRA_MCP_PROFILE``, registers exactly that profile's
    unique tools (nine by default, also with no profile at all); an argument beats the environment; any other
    name raises ``ValueError`` and registers nothing."""
    spelled = left + "".join(char.upper() if up else char for char, up in zip(word, mask)) + right
    names = DEFAULT_TOOL_NAMES if word == "default" else NETEDIT_TOOL_NAMES
    with pytest.MonkeyPatch.context() as patch:
        if from_environment:
            patch.setenv("ASTRA_MCP_PROFILE", spelled)
            assert server._profile_from(None) == word
            assert [tool.name for tool in _tools()] == names
        else:
            patch.setenv("ASTRA_MCP_PROFILE", other)
            assert server._profile_from(spelled) == word
            assert [tool.name for tool in _tools(spelled)] == names
        patch.delenv("ASTRA_MCP_PROFILE")
        assert [tool.name for tool in _tools()] == DEFAULT_TOOL_NAMES and len(set(DEFAULT_TOOL_NAMES)) == 9
        if other.strip().lower() not in server.SUPPORTED_MCP_PROFILES and other:
            with pytest.raises(ValueError, match="unsupported ASTRA_MCP_PROFILE"):
                server.create_server(other)


@given(parameters=st.dictionaries(identifiers | st.sampled_from(["sumo_binary", "netconvert_binary"]),
                                  st.text(min_size=1, max_size=20), max_size=5),
       hints=st.tuples(st.booleans(), st.booleans(), st.booleans(), st.booleans()),
       title=st.text(min_size=1, max_size=12), description=st.text(min_size=1, max_size=20))
def test_registration_publishes_the_four_hints_and_every_input_description(parameters, hints, title, description) -> None:
    """tests/test_mcp_cli_contract_regressions.py::test_reduced_profiles_publish_explicit_boolean_annotations
    and ::test_reduced_profiles_describe_every_input: a tool registered with any four hints and any described
    parameters publishes exactly those booleans and one description per input, also when the executable check
    of 9f791188 wraps it."""
    def tool(**kwargs: object) -> dict[str, object]:
        return {"status": "pass", **kwargs}

    tool.__signature__ = inspect.Signature([
        inspect.Parameter(name, inspect.Parameter.POSITIONAL_OR_KEYWORD, default="netconvert" if "netconvert" in name else "sumo",
                          annotation=Annotated[str, Field(description=text)])
        for name, text in parameters.items()])
    mcp_server = FastMCP("property")
    server._register_tool(mcp_server, tool, name="property.tool", title=title, description=description,
                          read_only=hints[0], destructive=hints[1], idempotent=hints[2], open_world=hints[3])
    (published,) = anyio.run(mcp_server.list_tools)
    annotations = published.annotations
    assert (annotations.readOnlyHint, annotations.destructiveHint, annotations.idempotentHint,
            annotations.openWorldHint) == hints
    assert published.description == description and annotations.title == title
    assert {name: schema.get("description") for name, schema in published.inputSchema.get("properties", {}).items()
            } == parameters


@given(profile=st.sampled_from(["default", "netedit"]), data=st.data())
def test_a_registered_tool_that_writes_is_never_published_as_read_only(profile, data) -> None:
    """tests/test_netedit_contract_regressions.py::test_netedit_observe_annotations_report_its_write_side_effects:
    every registered tool has four boolean hints and a description per input; a tool that takes an output
    directory or works on a NetEdit session is not read-only, and a read-only tool is idempotent and not
    destructive."""
    tool = data.draw(st.sampled_from(PUBLISHED[profile]))
    annotations = tool.annotations
    hints = (annotations.readOnlyHint, annotations.destructiveHint, annotations.idempotentHint,
             annotations.openWorldHint)
    assert all(isinstance(hint, bool) for hint in hints)
    properties = tool.inputSchema.get("properties", {})
    assert all(schema.get("description") for schema in properties.values())
    if profile == "netedit" or "output_dir" in properties:
        assert annotations.readOnlyHint is False
    if annotations.readOnlyHint:
        assert annotations.idempotentHint and not annotations.destructiveHint


def _severity(status: object) -> int:
    return {"pass": 0, "blocked": 2, "fail": 3}.get(str(status or "unknown"), 1)


step_reports = st.fixed_dictionaries(
    {"status": st.sampled_from(STEP_STATUSES), "claim_status": st.sampled_from(["construction-check", "blocked", "c"])},
    optional={"findings": st.none() | st.lists(json_scalars, max_size=2),
              "artifacts": st.none() | st.lists(artifact_items, max_size=2)})


@pytest.mark.xfail(strict=True, reason=(
    'a topology report with artifacts=None: the network audit raises TypeError instead of '
    'returning a result'
))
@given(profile=st.sampled_from(["quick", "standard", None]), topology=step_reports, connection=step_reports,
       overlap=step_reports, groups=st.none() | st.lists(st.fixed_dictionaries({"group_id": st.text(max_size=5)}), max_size=2),
       files=st.fixed_dictionaries({}, optional={"groups_file": plain_token, "summary_file": plain_token}),
       net_file=plain_token, output_dir=plain_token, prefix=plain_token)
def test_a_network_audit_is_as_bad_as_its_worst_step_and_never_runs_routeability(
        profile, topology, connection, overlap, groups, files, net_file, output_dir, prefix) -> None:
    """tests/test_mcp_cli_contract_regressions.py::test_network_audit_preserves_failed_substep_status,
    ::test_network_audit_uses_claim_from_the_highest_severity_step,
    ::test_network_audit_surfaces_actionable_overlap_groups and
    ::test_default_network_audit_does_not_run_routeability: the merged status is the most severe step status
    (fail, blocked, anything else that is not pass, pass); overlap groups of a passing overlap step are findings
    that need review; the claim comes from a step with the merged status; every finding and artifact is kept;
    quick runs topology only and no profile runs routeability."""
    overlap = {**overlap, **files}
    if groups is not None:
        overlap["overlapping_junction_groups"] = groups
    reports = {"topology": topology, "connection_mode": connection, "overlapping_junction": overlap}
    originals = json.dumps(reports, sort_keys=True)
    calls: list[tuple[str, dict]] = []

    def step(name: str):
        return lambda **kwargs: calls.append((name, kwargs)) or reports[name]

    with pytest.MonkeyPatch.context() as patch:
        for name in reports:
            patch.setattr(contracts, f"sumo_network_{name}_audit", step(name), raising=False)
        patch.setattr(contracts, "sumo_network_routeability_audit", step("routeability"), raising=False)
        arguments = {} if profile is None else {"profile": profile}
        result = contracts.astra_network_audit(net_file, output_dir, prefix=prefix, **arguments)
    assert json.dumps(reports, sort_keys=True) == originals
    suffix = {"topology": "topology", "connection_mode": "connection", "overlapping_junction": "overlap"}
    ran = ["topology"] if profile == "quick" else list(reports)
    assert calls == [(name, {"net_file": net_file, "output_dir": output_dir, "prefix": f"{prefix}_{suffix[name]}"})
                     for name in ran]
    if profile == "quick":
        assert result.status == str(topology["status"] or "unknown") and result.payload == topology
        return
    overlap_status = "review_required" if overlap["status"] == "pass" and groups else overlap["status"]
    statuses = [topology["status"], connection["status"], overlap_status]
    worst = max(statuses, key=_severity)
    assert _severity(result.status) == _severity(worst)
    assert result.status == {0: "pass", 1: "review_required", 2: "blocked", 3: "fail"}[_severity(worst)]
    claims = [report["claim_status"] for report, status in zip((topology, connection, overlap), statuses)
              if status == result.status]
    if claims:
        assert result.claim_status == claims[0]
    listed = [finding for report in (topology, connection) for finding in report.get("findings") or []]
    overlap_findings = groups if overlap["status"] == "pass" and groups else overlap.get("findings") or []
    assert result.findings == listed + list(overlap_findings)
    paths = [item.get("path") for report in (topology, connection, overlap) for item in report.get("artifacts") or []]
    assert [item.path for item in result.artifacts] == paths + [overlap[key] for key in ("groups_file", "summary_file")
                                                                 if key in overlap]


@given(profile=st.text(max_size=12), net_file=plain_token, output_dir=plain_token)
def test_a_network_audit_profile_other_than_quick_or_standard_is_refused_before_any_check(
        profile, net_file, output_dir) -> None:
    """tests/test_mcp_cli_contract_regressions.py::test_network_audit_rejects_removed_profile_before_running_checks
    and ::test_network_audit_schema_explains_its_bounded_profiles: any profile but ``quick`` or ``standard`` is
    refused by the function, by the MCP schema and by the CLI before a single audit step runs."""
    assume(profile not in {"quick", "standard"})
    calls: list[object] = []
    with pytest.MonkeyPatch.context() as patch:
        for name in ("topology", "connection_mode", "overlapping_junction"):
            patch.setattr(contracts, f"sumo_network_{name}_audit", lambda **kwargs: calls.append(kwargs) or {})
        with pytest.raises(ValueError, match="quick or standard"):
            contracts.astra_network_audit(net_file, output_dir, profile=profile)
        with pytest.raises(ToolError):
            _call(SERVERS["default"], "astra.network.audit",
                  {"net_file": net_file, "output_dir": output_dir, "profile": profile})
        if not profile.startswith("-"):
            with pytest.raises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                cli.main(["network", "audit", net_file, output_dir, "--profile", profile])
    assert calls == []


@given(profile=st.text(max_size=12), source=plain_token, candidate=plain_token, output_dir=plain_token,
       prefix=st.none() | plain_token, raw=st.fixed_dictionaries({"status": st.sampled_from(RESULT_STATUSES)}))
def test_a_network_compare_runs_only_the_standard_profile_and_mcp_offers_no_other(
        profile, source, candidate, output_dir, prefix, raw) -> None:
    """tests/test_mcp_cli_contract_regressions.py::test_network_compare_schema_does_not_advertise_unimplemented_promotion,
    ::test_network_compare_accepts_the_legacy_standard_profile and
    ::test_network_compare_rejects_the_removed_promotion_profile: any profile but ``standard`` raises before the
    comparison runs; the MCP tool has no profile input and is the standard comparison of the same arguments."""
    calls: list[dict] = []
    arguments = {"source_net_file": source, "candidate_net_file": candidate, "output_dir": output_dir}
    if prefix is not None:
        arguments["prefix"] = prefix
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(contracts, "sumo_network_connection_mode_regression_audit",
                      lambda **kwargs: calls.append(kwargs) or dict(raw))
        if profile != "standard":
            with pytest.raises(ValueError, match="must be standard"):
                contracts.astra_network_compare(source, candidate, output_dir, profile=profile)
            assert calls == []
        legacy = contracts.astra_network_compare(profile="standard", **arguments)
        published = next(tool for tool in PUBLISHED["default"] if tool.name == "astra.network.compare")
        assert "profile" not in published.inputSchema["properties"]
        through_mcp = _call(SERVERS["default"], "astra.network.compare", arguments)
    assert legacy.status == raw["status"] and through_mcp == legacy.model_dump(mode="json")
    assert calls == [{**arguments, "prefix": prefix or "network_compare"}] * 2


def _tool_cases() -> dict[str, tuple[list[str], st.SearchStrategy, object]]:
    option = st.none() | plain_token

    def positional(*names):
        return lambda a: [a[name] for name in names]

    def options(a, **flags):
        return [token for name, flag in flags.items() if a.get(name) is not None for token in (flag, str(a[name]))]

    return {
        "astra.config.inspect": (["sumo_config_pair_preflight"],
            st.fixed_dictionaries({"baseline_config": plain_token, "variant_config": plain_token}),
            lambda a: ["config", "inspect", a["baseline_config"], a["variant_config"]]),
        "astra.run.compare": (["sumo_compare_outputs"],
            st.fixed_dictionaries({}, optional={name: plain_token for name in (
                "baseline_summary", "baseline_tripinfo", "variant_summary", "variant_tripinfo")}),
            lambda a: ["run", "compare", *options(a, **{name: "--" + name.replace("_", "-") for name in a})]),
        "astra.place.resolve": (["sumo_osm_resolve_place"],
            st.fixed_dictionaries({"place_name": plain_token}, optional={"limit": st.integers(1, 50)}),
            lambda a: ["place", "resolve", a["place_name"], *options(a, limit="--limit")]),
        "astra.network.audit": (["sumo_network_topology_audit", "sumo_network_connection_mode_audit",
                                 "sumo_network_overlapping_junction_audit"],
            st.fixed_dictionaries({"net_file": plain_token, "output_dir": plain_token},
                                  optional={"profile": st.sampled_from(["quick", "standard"]), "prefix": plain_token}),
            lambda a: ["network", "audit", a["net_file"], a["output_dir"], *options(a, profile="--profile", prefix="--prefix")]),
        "astra.network.compare": (["sumo_network_connection_mode_regression_audit"],
            st.fixed_dictionaries({"source_net_file": plain_token, "candidate_net_file": plain_token,
                                   "output_dir": plain_token}, optional={"prefix": plain_token}),
            lambda a: ["network", "compare", *positional("source_net_file", "candidate_net_file", "output_dir")(a),
                       *options(a, prefix="--prefix")]),
        "astra.network.import_matsim": (["sumo_network_import_matsim"],
            st.fixed_dictionaries({"network_file": plain_token, "output_dir": plain_token}, optional={
                "name": plain_token, "boundary_file": plain_token, "boundary_crs": plain_token,
                "rule": st.sampled_from(["touch", "inside"]), "network_crs": plain_token, "mode_map_file": plain_token,
                "exclude_modes": st.lists(st.text("abcdefgh", min_size=1, max_size=4), min_size=1, max_size=3),
                "internal_links": st.booleans(), "roundabouts_guess": st.booleans()}),
            lambda a: ["network", "import-matsim", a["network_file"], a["output_dir"],
                       *options(a, name="--name", boundary_file="--boundary", boundary_crs="--boundary-crs", rule="--rule",
                                network_crs="--network-crs", mode_map_file="--mode-map"),
                       *(["--exclude-modes", ",".join(a["exclude_modes"])] if "exclude_modes" in a else []),
                       *(["--internal-links"] if a.get("internal_links") else []),
                       *(["--roundabouts-guess"] if a.get("roundabouts_guess") else [])]),
        "astra.demand.audit": (["sumo_detector_count_audit"],
            st.fixed_dictionaries({"expected_counts_csv": plain_token, "detector_output_xml": plain_token,
                                   "output_dir": plain_token}, optional={"prefix": plain_token}),
            lambda a: ["demand", "audit", *positional("expected_counts_csv", "detector_output_xml", "output_dir")(a),
                       *options(a, prefix="--prefix")]),
        "astra.review.create": (["sumo_network_review_html"],
            st.fixed_dictionaries({"output_dir": plain_token}, optional={name: option.filter(bool) for name in (
                "net_file", "title", "claim_status", "raw_net_file", "connected_core_file", "tls_review_file",
                "topology_audit_report_file", "junction_aggregation_report_file", "routeability_audit_report_file")}),
            lambda a: ["review", "create", a["output_dir"],
                       *options(a, **{name: "--" + name.replace("_", "-") for name in a if name != "output_dir"})]),
    }


TOOL_CASES = _tool_cases()
tool_reports = st.fixed_dictionaries(
    {"status": st.sampled_from(RESULT_STATUSES)},
    optional={"claim_status": st.text(max_size=8), "findings": st.lists(json_scalars, max_size=2),
              "artifacts": st.lists(artifact_items, max_size=2), "reasons": st.lists(st.text(max_size=6), max_size=2),
              "convert": st.dictionaries(st.sampled_from(["links", "connections_written"]), st.integers(0, 99)),
              "detail": json_values})


@given(name=st.sampled_from(sorted(TOOL_CASES)), raw=tool_reports, data=st.data())
def test_the_cli_and_the_mcp_tool_give_one_answer_to_one_request(name, raw, data) -> None:
    """Shared surface of c8e7e0cf, 15d72e2a and tests/test_mcp_cli_contract_regressions.py: for every default
    tool with a CLI command, the same request reaches the same stage with the same arguments through both, both
    return the same JSON document, its status is the stage's status word, and the exit code is that word's code."""
    stages, arguments_strategy, argv_of = TOOL_CASES[name]
    arguments = data.draw(arguments_strategy)
    calls: list[tuple[str, dict]] = []

    def stage(stage_name: str):
        return lambda **kwargs: calls.append((stage_name, kwargs)) or dict(raw)

    with pytest.MonkeyPatch.context() as patch:
        for stage_name in stages:
            patch.setattr(contracts, stage_name, stage(stage_name))
        through_mcp = _call(SERVERS["default"], name, arguments)
        mcp_calls, calls = calls, []
        code, through_cli = _cli_json([*argv_of(arguments), "--json"])
    assert calls == mcp_calls and calls
    assert through_cli == through_mcp
    if len(stages) == 1:
        assert through_mcp["status"] == raw["status"] and through_mcp["payload"] == raw
        assert all(calls[0][1][key] == value for key, value in arguments.items())
    assert code == cli._exit_code({"status": through_mcp["status"]})
    assert isinstance(through_mcp["summary"], str) and through_mcp["summary"]


@given(status=st.sampled_from(["measured", "no_effect", "blocked"]) | st.text(max_size=8),
       reasons=st.none() | st.lists(st.text("abcdefgh_", min_size=1, max_size=10), max_size=3),
       convert=st.none() | st.fixed_dictionaries({"links": st.integers(0, 10**6), "connections_written": st.integers(0, 10**6)}))
def test_a_matsim_import_summary_claims_a_match_only_when_it_was_measured(status, reasons, convert) -> None:
    """c8e7e0cf (MCP tool of the lossless import): the tool keeps the importer's status; only ``measured`` says
    the rebuilt network matches the source, ``no_effect`` says nothing was converted, and every other status is
    a blocked summary that names each reason."""
    raw = {"status": status, "reasons": reasons, "convert": convert}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(contracts, "sumo_network_import_matsim", lambda **_: dict(raw))
        result = contracts.astra_network_import_matsim("network.xml", "out")
    assert result.status == (status or "unknown") and result.payload == raw
    assert ("matches the source" in result.summary) == (status == "measured")
    assert ("nothing was converted" in result.summary) == (status == "no_effect")
    if status not in {"measured", "no_effect"}:
        assert "blocked" in result.summary and all(reason in result.summary for reason in reasons or ["unknown"])
    elif status == "measured":
        assert str((convert or {}).get("links")) in result.summary


session_ids = st.text(min_size=1, max_size=12)
sha256_text = st.text("0123456789abcdefABCDEF", min_size=64, max_size=64)
session_reports = st.fixed_dictionaries(
    {}, optional={"status": st.sampled_from(["pass", "blocked", "fail", "review_required"]),
                  "operation_status": st.sampled_from(["pass", "blocked", "fail"]),
                  "session_state": st.sampled_from(["finalized", "active", "aborted"]), "reason": st.text(max_size=10)})


@given(session_id=session_ids, mode=st.sampled_from(["finalize", "abort"]), sha=st.none() | st.just("") | sha256_text,
       reason=st.none() | st.text(max_size=12), raw=session_reports)
def test_a_netedit_close_sends_what_its_mode_needs_and_claims_closing_only_when_it_passed(
        session_id, mode, sha, reason, raw) -> None:
    """tests/test_netedit_contract_regressions.py::test_netedit_close_finalize_passes_expected_screenshot_sha256,
    ::test_netedit_close_abort_does_not_require_screenshot_sha256,
    ::test_netedit_close_abort_uses_the_mcp_default_reason,
    ::test_netedit_close_does_not_claim_success_when_finalize_is_blocked,
    ::test_netedit_close_does_not_claim_success_when_finalize_audits_fail and
    tests/test_cli_workflow_regressions.py::test_persistent_session_abort_preserves_the_core_default_reason:
    finalize without a screenshot hash raises before the session is touched and otherwise sends exactly that
    hash; abort sends a reason (``caller_aborted`` when none is given) and no hash; the result keeps the session
    status and says "closed" only when the status and the operation status both passed."""
    calls: list[dict] = []
    arguments = {"mode": mode}
    if sha is not None:
        arguments["expected_screenshot_sha256"] = sha
    if reason is not None:
        arguments["reason"] = reason
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(contracts, "sumo_netedit_session", lambda **kwargs: calls.append(kwargs) or dict(raw))
        if mode == "finalize" and not sha:
            with pytest.raises(ValueError, match="required when mode='finalize'"):
                contracts.astra_netedit_close(session_id, **arguments)
            assert calls == []
            return
        result = contracts.astra_netedit_close(session_id, **arguments)
    expected = {"operation": mode, "session_id": session_id}
    expected.update({"expected_screenshot_sha256": sha} if mode == "finalize" else {"reason": reason or "caller_aborted"})
    assert calls == [expected]
    assert result.status == raw.get("status", "unknown") and result.payload == raw
    passed = raw.get("status") == "pass" and raw.get("operation_status", "pass") == "pass"
    assert ("and closed the NetEdit review session" in result.summary) == passed
    if not passed:
        assert f"NetEdit {mode} was {raw.get('status', 'not completed')}" in result.summary and result.next_actions


@given(session_id=st.text(max_size=8), mode=st.none() | st.sampled_from(["finalize", "abort"]) | st.text(max_size=8),
       sha=st.none() | sha256_text | st.text(max_size=70), reason=st.none() | st.text(max_size=8))
def test_the_netedit_close_schema_lets_through_only_what_the_session_may_receive(session_id, mode, sha, reason) -> None:
    """tests/test_mcp_cli_contract_regressions.py::test_netedit_close_schema_requires_mode_and_describes_conditional_hash:
    through MCP the session is reached only with a non-empty session id, a mode of finalize or abort and, when a
    hash is given, 64 hexadecimal digits; finalize always carries its hash and abort a reason; everything else
    is a tool error."""
    arguments = {"session_id": session_id}
    for key, value in (("mode", mode), ("expected_screenshot_sha256", sha), ("reason", reason)):
        if value is not None:
            arguments[key] = value
    calls: list[dict] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(contracts, "sumo_netedit_session", lambda **kwargs: calls.append(kwargs) or {"status": "pass"})
        try:
            _call(SERVERS["netedit"], "astra.netedit.close", arguments)
        except ToolError:
            assert calls == []
            valid_hash = sha is None or re.fullmatch(r"[0-9a-fA-F]{64}", sha, flags=re.ASCII) is not None
            assert not (session_id and mode == "abort" and valid_hash)
            assert not (session_id and mode == "finalize" and sha is not None and valid_hash)
            return
    (call,) = calls
    assert session_id and call["session_id"] == session_id and call["operation"] == mode and mode in {"finalize", "abort"}
    assert sha is None or re.fullmatch(r"[0-9a-fA-F]{64}", sha, flags=re.ASCII)
    if mode == "finalize":
        assert call["expected_screenshot_sha256"] == sha and "reason" not in call
    else:
        assert call["reason"] == (reason or "caller_aborted") and "expected_screenshot_sha256" not in call


@given(operation=st.sampled_from(["open", "observe", "act"]), raw=session_reports, named=st.booleans(),
       session_id=session_ids, sha=sha256_text)
def test_a_netedit_step_that_did_not_pass_never_keeps_the_success_summary(operation, raw, named, session_id, sha) -> None:
    """tests/test_runtime_entry_regressions.py::test_blocked_netedit_operation_has_a_failure_summary: open,
    observe and act keep the session's status; unless the status and the operation status both passed, the
    summary names the status instead of the success sentence and the only next action is to review the reason."""
    raw = {**raw, "operation": operation} if named else dict(raw)
    arguments = {"open": ["source.net.xml", "candidate.net.xml", "out", sha], "observe": [session_id],
                 "act": [session_id, "recompute", sha]}[operation]
    calls: list[dict] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(contracts, "sumo_netedit_session", lambda **kwargs: calls.append(kwargs) or dict(raw))
        result = getattr(contracts, f"astra_netedit_{operation}")(*arguments)
    assert [call["operation"] for call in calls] == [operation]
    assert result.status == raw.get("status", "unknown") and result.payload == raw
    passed = raw.get("status") == "pass" and raw.get("operation_status", "pass") == "pass"
    success = {"open": "Opened the hash-bound", "observe": "Observed the active", "act": "Executed one whitelisted"}
    assert result.summary.startswith(success[operation]) == passed
    if not passed:
        assert result.summary == f"NetEdit {raw.get('operation', 'operation')} was {raw.get('status', 'not completed')}."
        assert result.next_actions == ["Review the payload reason before retrying."]


def _bootstrap():
    spec = importlib.util.spec_from_file_location("astra_property_bootstrap", BOOTSTRAP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@settings(max_examples=50)
@given(uv=st.none() | st.text(min_size=1, max_size=30), runner=st.booleans(), lock=st.booleans())
def test_the_bootstrap_starts_only_the_locked_plugin_runner_or_nothing(uv, runner, lock) -> None:
    """tests/test_mcp_bootstrap_regressions.py::test_bootstrap_uses_the_plugin_local_script_lock,
    ::test_bootstrap_resolves_plugin_local_runner_and_lock and
    ::test_mcp_config_installs_only_the_locked_versions: wherever ``uv`` is found, the start command is that
    ``uv`` running the plugin's own runner script isolated and frozen, never a project; without ``uv``, the
    runner or its lock there is no command and the check exits 2."""
    bootstrap = _bootstrap()
    plugin = BOOTSTRAP.parents[1]
    assert bootstrap.PLUGIN_ROOT == plugin and bootstrap.RUNNER == plugin / "scripts" / "run_astra_sumo.py"
    assert bootstrap.RUNNER_LOCK == Path(f"{bootstrap.RUNNER}.lock") and bootstrap.RUNNER_LOCK.is_file()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bootstrap.shutil, "which", lambda name: uv if name == "uv" else None)
        if not runner:
            patch.setattr(bootstrap, "RUNNER", plugin / "scripts" / "missing_runner.py")
        if not lock:
            patch.setattr(bootstrap, "RUNNER_LOCK", plugin / "scripts" / "missing_runner.py.lock")
        command = bootstrap._plugin_start_command()
        with contextlib.redirect_stdout(io.StringIO()):
            code = bootstrap._check()
    if uv is None or not runner or not lock:
        assert command is None and code == 2
        return
    assert command == [uv, "run", "--isolated", "--frozen", "--script", str(plugin / "scripts" / "run_astra_sumo.py")]
    assert "--project" not in command and code == 0
