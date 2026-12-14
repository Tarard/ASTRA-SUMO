"""Properties of the ``astra`` command line: exit codes, the JSON document, request files and the NetEdit entry.

Each test states the general rule behind one fixed bug; the docstring names the commit or the regression test.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import assume, given, strategies as st

from astra_sumo import cli
from astra_sumo import mcp_contract_tools as contracts
from astra_sumo.core.osm_workflow.stages import _cleanup_outcome, _tls_gate_value

SUCCESS_WORDS = {"pass", "ok", "success", "complete", "ready", "measured", "no_effect"}
STATUS_WORDS = sorted(SUCCESS_WORDS | {
    "review_required", "not_applicable", "blocked", "fail", "failed", "error", "invalid", "timeout", "warn",
    "review_ready", "topology_ready", "classified", "cleanup_failed", "fetch_error", "blocked_pending_review",
    "unknown", "",
})
status_text = st.sampled_from(STATUS_WORDS) | st.text(max_size=24)
json_scalars = (st.none() | st.booleans() | st.integers(-10**12, 10**12)
                | st.floats(allow_nan=False, allow_infinity=False) | st.text(max_size=20))
json_values = st.recursive(
    json_scalars, lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=8), inner, max_size=4),
    max_leaves=12)
# A command-line token that argparse cannot take for an option.
plain_token = st.text("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/", min_size=1, max_size=16)
sha256_token = st.text("0123456789abcdefABCDEF", min_size=64, max_size=64)


def _run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


@given(status=st.none() | json_values, padding=st.sampled_from(["", " ", "\t", " \n"]),
       extra=st.dictionaries(st.text(min_size=1, max_size=6).filter(lambda key: key != "status"), json_values, max_size=3))
def test_exit_code_is_total_reads_only_the_status_and_fails_closed(status, padding, extra) -> None:
    """tests/test_cli_workflow_regressions.py::test_cli_maps_domain_statuses_to_exit_codes: every status value
    maps to 0, 1 or 3 without raising, the other keys do not matter, and 0 needs a known success word."""
    code = cli._exit_code({"status": status})
    assert code in {0, 1, 3}
    assert cli._exit_code({**extra, "status": status}) == code
    if not isinstance(status, str) or not status.strip():
        assert code == 3
        return
    assert cli._exit_code({"status": f"{padding}{status}{padding}"}) == code
    assert cli._exit_code(contracts.AstraToolResult(status=status, summary="s")) == code
    assert (code == 0) == (status.strip().lower() in SUCCESS_WORDS)


@given(word=st.sampled_from(STATUS_WORDS).filter(bool), upper=st.booleans(), tail=st.text("abcdefghij_-", max_size=12),
       suffix=st.sampled_from(["_error", "-error", "_failed", "-failed"]))
def test_exit_code_ignores_case_and_every_blocked_or_failed_spelling_is_three(word, upper, tail, suffix) -> None:
    """tests/test_cli_workflow_regressions.py::test_cli_maps_domain_statuses_to_exit_codes: a status is read
    without its case; anything that starts with ``blocked`` or ends in an error or failed suffix exits 3; the
    AGENTS.md status words keep their codes."""
    assert cli._exit_code({"status": word.upper() if upper else word}) == cli._exit_code({"status": word})
    assert cli._exit_code({"status": "blocked" + tail}) == 3
    assert cli._exit_code({"status": tail + suffix}) == 3
    assert [cli._exit_code({"status": name}) for name in ("measured", "no_effect", "pass")] == [0, 0, 0]
    assert [cli._exit_code({"status": name}) for name in ("review_required", "not_applicable", "blocked")] == [1, 1, 3]


@given(status=status_text, summary=st.text(max_size=40), actions=st.lists(st.text(max_size=20), max_size=3))
def test_preflight_exit_code_json_and_text_follow_the_result_wherever_json_flag_stands(status, summary, actions) -> None:
    """tests/test_mcp_cli_contract_regressions.py::test_cli_warn_status_returns_one and
    ::test_global_json_flag_applies_to_preflight: the exit code is the code of the result's status, ``--json``
    before or after the subcommand prints the same document carrying that status, and the text form is
    ``status: summary`` with one ``next:`` line per action."""
    result = contracts.AstraToolResult(status=status, summary=summary, next_actions=actions)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "astra_preflight", lambda: result)
        after = _run(["preflight", "--json"])
        before = _run(["--json", "preflight"])
        text = _run(["preflight"])
    assert after == before
    assert after[0] == text[0] == cli._exit_code(result)
    payload = json.loads(after[1])
    assert (payload["status"], payload["summary"], payload["next_actions"]) == (status, summary, actions)
    assert text[1] == "".join([f"{status}: {summary}\n", *(f"next: {action}\n" for action in actions)])


@given(key=st.sampled_from(sorted(cli._REQUEST_COMMANDS, key=str)), status=status_text,
       request=st.dictionaries(st.text(min_size=1, max_size=10), json_values, max_size=5),
       indent=st.sampled_from([None, 2]), json_flag=st.booleans())
def test_a_request_command_passes_the_request_unchanged_and_leaves_the_file_alone(
        key, status, request, indent, json_flag) -> None:
    """15d72e2a: every request-file command calls its stage with exactly the keys and values of the JSON
    object, never writes the request file, and exits with the code of the stage's status."""
    module_name, function_name, _help = cli._REQUEST_COMMANDS[key]
    received: list[dict[str, object]] = []

    def stage(**kwargs: object) -> dict[str, object]:
        received.append(kwargs)
        return {"status": status, "echo": kwargs}

    with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as patch:
        patch.setattr(importlib.import_module(module_name), function_name, stage)
        request_file = Path(folder) / "request.json"
        request_file.write_text(json.dumps(request, indent=indent, ensure_ascii=False), encoding="utf-8")
        before = request_file.read_bytes()
        argv = [key[0], *([key[1]] if key[1] else []), str(request_file), *(["--json"] if json_flag else [])]
        code, out, _err = _run(argv)
        assert request_file.read_bytes() == before
        assert sorted(path.name for path in Path(folder).iterdir()) == ["request.json"]
    assert received == [request]
    assert code == cli._exit_code({"status": status})
    if json_flag:
        assert json.loads(out) == {"status": status, "echo": request}


@given(key=st.sampled_from(sorted(cli._REQUEST_COMMANDS, key=str)),
       payload=json_values.filter(lambda value: not isinstance(value, dict)) | st.just("{not json"))
def test_a_request_that_is_not_a_json_object_exits_three_before_the_stage_runs(key, payload) -> None:
    """15d72e2a: a request file holding anything but one JSON object is an error result (exit 3, no traceback);
    the stage is not called."""
    module_name, function_name, _help = cli._REQUEST_COMMANDS[key]
    calls: list[object] = []
    with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as patch:
        patch.setattr(importlib.import_module(module_name), function_name, lambda **kwargs: calls.append(kwargs))
        request_file = Path(folder) / "request.json"
        request_file.write_text(payload if payload == "{not json" else json.dumps(payload), encoding="utf-8")
        code, out, err = _run([key[0], *([key[1]] if key[1] else []), str(request_file), "--json"])
    assert code == 3 and not calls
    assert json.loads(out)["status"] == "error"
    assert "Traceback" not in out + err


@given(prefix=st.none() | plain_token, vehicle_count=st.none() | st.integers(0, 10**6), seed=st.none() | st.integers(0, 2**31),
       initial_end=st.none() | st.integers(0, 10**6), max_end=st.none() | st.integers(0, 10**6),
       timeout=st.none() | st.floats(0.001, 1e6), net=plain_token, out_dir=plain_token, status=status_text)
def test_network_routeability_passes_every_option_it_parsed_and_the_defaults_otherwise(
        prefix, vehicle_count, seed, initial_end, max_end, timeout, net, out_dir, status) -> None:
    """tests/test_cli_workflow_regressions.py::test_cli_network_routeability_runs_the_long_check: the command
    runs the routeability audit with exactly the given values, the documented default for each omitted option,
    and returns the code of its status."""
    calls: list[dict[str, object]] = []
    argv = ["network", "routeability", net, out_dir, "--json"]
    expected = {"net_file": net, "output_dir": out_dir, "prefix": "routeability_audit", "vehicle_count": 100,
                "seed": 42, "initial_end": 300, "max_end": 2400, "timeout_seconds": 240.0}
    for option, name, value in (("--prefix", "prefix", prefix), ("--vehicle-count", "vehicle_count", vehicle_count),
                                ("--seed", "seed", seed), ("--initial-end", "initial_end", initial_end),
                                ("--max-end", "max_end", max_end), ("--timeout-seconds", "timeout_seconds", timeout)):
        if value is not None:
            argv += [option, repr(value) if isinstance(value, float) else str(value)]
            expected[name] = value
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "sumo_network_routeability_audit", lambda **kwargs: calls.append(kwargs) or {"status": status})
        code, out, _err = _run(argv)
    assert calls == [expected]
    assert code == cli._exit_code({"status": status}) and json.loads(out) == {"status": status}


@st.composite
def _multi_step_netedit_argv(draw) -> list[str]:
    command = draw(st.sampled_from(["open", "observe", "act", "close"]))
    if command == "open":
        argv = [draw(plain_token), draw(plain_token), draw(plain_token), draw(sha256_token)]
        if draw(st.booleans()):
            argv += ["--target-source-junction-ids", *draw(st.lists(plain_token, max_size=3))]
    elif command == "observe":
        argv = [draw(plain_token)]
        if draw(st.booleans()):
            argv += ["--object-type", draw(st.sampled_from(["junction", "edge", "lane", "connection", "tlLogic"])),
                     "--object-id", draw(plain_token)]
    elif command == "act":
        argv = [draw(plain_token), draw(plain_token), draw(sha256_token)]
        if draw(st.booleans()):
            argv += ["--x", str(draw(st.integers(0, 4000))), "--y", str(draw(st.integers(0, 4000)))]
    else:
        argv = [draw(plain_token), "--mode", draw(st.sampled_from(["finalize", "abort"]))]
        if draw(st.booleans()):
            argv += ["--expected-screenshot-sha256", draw(sha256_token)]
        if draw(st.booleans()):
            argv += ["--reason", draw(plain_token)]
    return ["netedit", command, *argv, *(["--json"] if draw(st.booleans()) else [])]


@given(argv=_multi_step_netedit_argv())
def test_a_multi_step_netedit_command_never_reaches_a_session_from_the_cli(argv) -> None:
    """tests/test_netedit_contract_regressions.py::test_cli_cannot_finalize_a_session_from_another_process,
    ::test_cli_cannot_abort_a_session_from_another_process and
    tests/test_runtime_entry_regressions.py::test_separate_cli_open_is_rejected_before_launch: open, observe,
    act and close exit 3 with a blocked result for every argument list and call no NetEdit function."""
    calls: list[object] = []

    def touched(*args: object, **kwargs: object) -> contracts.AstraToolResult:
        calls.append((args, kwargs))
        return contracts.AstraToolResult(status="pass", summary="reached")

    with pytest.MonkeyPatch.context() as patch:
        for name in ("astra_netedit_open", "astra_netedit_observe", "astra_netedit_close"):
            patch.setattr(cli, name, touched)
        patch.setattr(contracts, "sumo_netedit_session", touched)
        code, out, _err = _run(argv)
    assert code == 3 and not calls
    if "--json" in argv:
        payload = json.loads(out)
        assert payload["status"] == "blocked" and "persistent" in payload["error"].lower()


@given(opened=status_text, observed=status_text | st.just("raise"), closed=status_text, session_id=plain_token)
def test_a_one_shot_netedit_review_closes_what_it_opened_and_passes_only_if_every_step_passed(
        opened, observed, closed, session_id) -> None:
    """tests/test_runtime_entry_regressions.py::test_one_shot_netedit_review_closes_in_the_same_process: once
    the review copy is open it is observed once and aborted once in the same process, also when observing fails
    or raises; nothing is opened twice; the exit code is 0 only when open, observe and close all passed."""
    calls: list[tuple[str, object]] = []

    def fake_open(*args: object, **kwargs: object) -> contracts.AstraToolResult:
        calls.append(("open", None))
        return contracts.AstraToolResult(status=opened, summary="o", payload={"session_id": session_id})

    def fake_observe(session: str, **kwargs: object) -> contracts.AstraToolResult:
        calls.append(("observe", session))
        if observed == "raise":
            raise RuntimeError("capture failed")
        return contracts.AstraToolResult(status=observed, summary="v")

    def fake_close(session: str, **kwargs: object) -> contracts.AstraToolResult:
        calls.append(("close", (session, kwargs.get("mode"))))
        return contracts.AstraToolResult(status=closed, summary="c")

    missing = Path(tempfile.gettempdir()) / "astra-property-netedit-review-never-created" / session_id
    assume(not missing.exists())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "astra_netedit_open", fake_open)
        patch.setattr(cli, "astra_netedit_observe", fake_observe)
        patch.setattr(cli, "astra_netedit_close", fake_close)
        code, out, _err = _run(["netedit", "review", "source.net.xml", str(missing), "0" * 64, "--json"])
    if opened != "pass":
        assert calls == [("open", None)]
        assert code == cli._exit_code({"status": opened})
        return
    assert calls == [("open", None), ("observe", session_id), ("close", (session_id, "abort"))]
    # The first step that is not "pass" is reported as it is, so a success synonym there ("ok", "complete": no
    # NetEdit tool returns one) would decide the exit code alone. For the statuses the tools return, the review
    # exits 0 exactly when every step passed.
    every_step_passed = observed == "pass" and closed == "pass"
    if every_step_passed:
        assert code == 0
    tool_statuses = {"pass", "fail", "blocked", "error", "cleanup_failed", "review_required", "not_run"}
    if closed in tool_statuses and observed in tool_statuses | {"raise"}:
        assert (code == 0) == every_step_passed
    if observed == "raise":
        assert code == 3 and json.loads(out)["status"] == "error"
    else:
        first_open_item = closed if closed != "pass" else observed
        assert json.loads(out)["status"] == first_open_item and code == cli._exit_code({"status": first_open_item})


@given(session_id=plain_token)
def test_a_one_shot_netedit_review_refuses_an_existing_output_directory(tmp_path, session_id) -> None:
    """AGENTS.md rule 1 at the NetEdit entry (tests/test_runtime_entry_regressions.py): a review whose output
    directory exists is refused before NetEdit is opened, so nothing in it can be overwritten."""
    calls: list[object] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "astra_netedit_open", lambda *args, **kwargs: calls.append(args))
        code, out, _err = _run(["netedit", "review", f"{session_id}.net.xml", str(tmp_path), "0" * 64, "--json"])
    assert code == 3 and not calls and json.loads(out)["status"] == "error"
    assert list(tmp_path.iterdir()) == []


@given(result=st.dictionaries(st.text(max_size=8), json_values, max_size=5), status=status_text)
def test_a_json_result_is_one_sorted_indented_document_and_the_exit_code_needs_no_stdout(result, status) -> None:
    """9b43adfe and fc92fd97: the streamed JSON output is byte for byte ``json.dumps(result, ensure_ascii=False,
    indent=2, sort_keys=True)`` plus a newline, and without a stdout the command still returns the exit code of
    the result's status."""
    result = {**result, "status": status}
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli._emit(result, json_output=True)
    assert out.getvalue() == json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert code == cli._exit_code(result)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "stdout", None)
        assert cli._emit(result, json_output=True) == code


any_text = st.text(st.characters(exclude_categories=()), max_size=12)


@given(result=st.dictionaries(any_text, any_text | st.lists(any_text, max_size=3), max_size=4),
       encoding=st.sampled_from(["ascii", "cp1252", "latin-1", "utf-8", "utf-16"]),
       errors=st.sampled_from(["strict", "replace", "backslashreplace"]))
def test_a_json_result_stdout_cannot_encode_prints_nothing_instead_of_a_part(result, encoding, errors) -> None:
    """4b2b01b7: on any stdout encoding the JSON result is written whole, exactly as that stdout encodes the
    document, or the encoding error is raised and not one byte was written."""
    result = {**result, "status": "pass"}
    document = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        expected: bytes | None = document.encode(encoding, errors)
    except UnicodeEncodeError:
        expected = None
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding=encoding, errors=errors, newline="")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "stdout", stdout)
        if expected is None:
            with pytest.raises(UnicodeEncodeError):
                cli._emit(result, json_output=True)
        else:
            assert cli._emit(result, json_output=True) == 0
    stdout.flush()
    assert raw.getvalue() == (expected or b"")


@given(result=st.dictionaries(st.text(max_size=8), json_values, max_size=4), key=st.text(max_size=8),
       depth=st.integers(0, 3))
def test_a_result_that_cannot_be_serialized_prints_nothing(result, key, depth) -> None:
    """9b43adfe: a result holding a value JSON cannot carry raises ``TypeError`` and leaves stdout empty, however
    deep the value sits and however much valid JSON comes before it."""
    bad: object = object()
    for _ in range(depth):
        bad = [bad]
    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(TypeError):
        cli._emit({**result, key: bad}, json_output=True)
    assert out.getvalue() == ""


@given(structure_ok=st.booleans(), tls_status=st.sampled_from(["pass", "blocked", "fail", "review_required", "error", ""]),
       review_status=st.none() | st.sampled_from(["pass", "review_required", "blocked", "fail", "pending"]),
       review_gates=st.lists(st.sampled_from(["topology_audit", "routeability_audit", "network_build"]), max_size=3))
def test_a_cleanup_with_only_reviews_open_needs_review_and_never_passes_or_fails(
        structure_ok, tls_status, review_status, review_gates) -> None:
    """d7d1fd61: a structurally sound cleanup whose only open items are reviews (the traffic-light map review or
    a review gate) is ``review_required`` (exit 1), not ``fail`` (exit 3) and never ``pass``; a structural
    failure or a failing base TLS audit still fails."""
    summary = {} if review_status is None else {"tls_reality_review_status": review_status}
    tls_gate = _tls_gate_value({"status": tls_status}, summary)
    status, claim = _cleanup_outcome(structure_ok, tls_gate, review_gates)
    assert status in {"pass", "review_required", "fail"}
    assert (tls_gate == "pass") == (tls_status == "pass" and review_status == "pass")
    if not structure_ok or tls_status != "pass":
        assert (status, claim, cli._exit_code({"status": status})) == ("fail", "construction-invalid", 3)
    elif review_status != "pass" or review_gates:
        assert (status, claim, cli._exit_code({"status": status})) == ("review_required", "diagnostic-demo", 1)
    else:
        assert (status, claim, cli._exit_code({"status": status})) == ("pass", "diagnostic-demo", 0)
