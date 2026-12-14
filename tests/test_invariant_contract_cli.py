"""Invariants of the command line contract: exit codes, the request-command table, JSON output, claim tiers.

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (the whole finite domain is enumerated),
TESTED (hypothesis, evidence only) or REFUTED (a counterexample exists and is pinned).
"""
from __future__ import annotations

import argparse
import ast
import importlib
import inspect
import itertools
import json
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

import astra_sumo
from astra_sumo import cli
from astra_sumo.core.claim_tiers import TIER_NAMES, evaluate_claim_tiers
from astra_sumo.core.command_results import command_result_dict
from astra_sumo.mcp_contract_tools import AstraToolResult, _result

PACKAGE = Path(astra_sumo.__file__).parent
EXPLORE_WORDS = {"measured": 0, "no_effect": 0, "blocked": 3}
RELEASE_WORDS = {"pass": 0, "review_required": 1, "blocked": 3, "not_applicable": 1}
SUCCESS_WORDS = {"pass", "ok", "success", "complete", "ready", "measured", "no_effect"}


def _literals(node: ast.AST):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, ast.IfExp):
        yield from _literals(node.body)
        yield from _literals(node.orelse)
    elif isinstance(node, ast.BoolOp):
        for value in node.values:
            yield from _literals(value)


def _status_literals() -> dict[str, str]:
    """Every string literal the package binds to a key, keyword or name ``status``, with one place it is bound."""
    found: dict[str, str] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            values: list[ast.AST] = []
            if isinstance(node, ast.Dict):
                values = [value for key, value in zip(node.keys, node.values)
                          if isinstance(key, ast.Constant) and key.value == "status"]
            elif isinstance(node, ast.Call):
                values = [keyword.value for keyword in node.keywords if keyword.arg == "status"]
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    named = isinstance(target, ast.Name) and target.id == "status"
                    keyed = (isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)
                             and target.slice.value == "status")
                    if named or keyed or (isinstance(target, ast.Attribute) and target.attr == "status"):
                        values.append(node.value)
            for value in values:
                for literal in _literals(value):
                    found.setdefault(literal, f"{path.relative_to(PACKAGE).as_posix()}:{value.lineno}")
    return found


STATUS_LITERALS = _status_literals()


# exit codes ---------------------------------------------------------------------------------------------------

def test_the_documented_status_words_map_to_their_exit_codes_in_every_spelling():
    """PROVED-EXHAUSTIVE over the seven documented status words x four casings x nine paddings x dict or result
    envelope: measured, no_effect and pass exit 0, blocked exits 3, review_required and not_applicable exit 1."""
    paddings = ["", " ", "\t", "\n", "\r\n", " ", " ", " \t ", "\x1f"]
    for word, expected in {**EXPLORE_WORDS, **RELEASE_WORDS}.items():
        for spelling in (word, word.upper(), word.title(), word.swapcase()):
            for left, right in itertools.product(paddings, repeat=2):
                status = f"{left}{spelling}{right}"
                assert cli._exit_code({"status": status}) == expected, repr(status)
                assert cli._exit_code(AstraToolResult(status=status, summary="")) == expected, repr(status)


def test_every_status_literal_of_the_package_has_an_exit_code_and_only_success_words_exit_zero():
    """PROVED-EXHAUSTIVE over every string literal the package binds to ``status`` (found by reading the source at
    test time; a status built at run time is not covered): the exit code is 0, 1 or 3; it is 0 exactly for the
    seven success words; every literal that starts with ``blocked`` or ends in ``failed`` or ``error`` exits 3."""
    assert {"pass", "review_required", "blocked", "not_applicable", "measured", "no_effect"} <= set(STATUS_LITERALS)
    for word, place in STATUS_LITERALS.items():
        code = cli._exit_code({"status": word})
        assert code in (0, 1, 3), (word, place)
        assert (code == 0) == (word in SUCCESS_WORDS), (word, place)
        if word.startswith("blocked") or word.endswith(("failed", "error")) or word in {"fail", "invalid", "timeout"}:
            assert code == 3, (word, place)


def test_the_status_vocabulary_of_the_package_is_not_the_documented_one():
    """REFUTED: "status words are measured, no_effect, blocked, pass, review_required and not_applicable" does not
    hold for the package as a whole. The source binds other literals to ``status`` (``fail`` most often), most of
    them in nested records, some in results a command returns. This test pins the words that decide an exit code,
    so a new failure spelling that would exit 1 instead of 3 is noticed. (Subsets, not equalities: code that is
    being removed holds some of the literals.)"""
    documented = set(EXPLORE_WORDS) | set(RELEASE_WORDS)
    other = set(STATUS_LITERALS) - documented
    assert {"fail", "error", "warn", "partial", "unknown"} <= other
    failing = {word for word in other if cli._exit_code({"status": word}) == 3}
    assert {"fail", "error", "timeout"} <= failing <= {
        "fail", "failed", "error", "invalid", "timeout", "blocked_validation", "cleanup_failed",
        "configuration-write-failed", "stale-output-cleanup-failed"}
    assert {word for word in other if cli._exit_code({"status": word}) == 0} <= {"ok", "complete", "ready", "success"}


def test_a_status_that_is_not_a_word_exits_three():
    """PROVED-EXHAUSTIVE over the kinds of value a JSON result can hold under ``status``: no key, null, a number,
    a boolean, a list, an object, an empty or blank string all exit 3."""
    for status in (None, 0, 1, 3.5, True, False, [], ["pass"], {}, {"status": "pass"}, "", " ", "\n\t"):
        assert cli._exit_code({"status": status}) == 3, repr(status)
    assert cli._exit_code({}) == 3


@given(status=st.text(max_size=12))
def test_any_status_text_has_one_of_three_exit_codes_and_case_and_padding_do_not_matter(status):
    """TESTED: any text exits 0, 1 or 3; 0 only for a success word after ``strip().lower()``; padding with
    whitespace changes nothing; the result envelope and the dict agree."""
    code = cli._exit_code({"status": status})
    assert code in (0, 1, 3)
    assert (code == 0) == (status.strip().lower() in SUCCESS_WORDS)
    assert cli._exit_code({"status": f"  {status}\n"}) == code
    assert cli._exit_code(AstraToolResult(status=status, summary="s")) == code
    if status.strip().lower().startswith("blocked") or not status.strip():
        assert code == 3


def test_a_success_word_can_be_spelled_with_a_letter_that_is_not_ascii():
    """REFUTED assumption: only the ASCII spellings of the success words exit 0. ``str.lower`` folds the Kelvin
    sign to ``k``, so the status ``oK`` exits 0. No code writes such a status."""
    assert cli._exit_code({"status": "oK"}) == 0
    assert cli._exit_code({"status": "K"}) == 1


def test_a_result_without_a_status_is_unknown_and_never_a_success():
    """PROVED-EXHAUSTIVE over the falsy values a raw report can hold under ``status``: the envelope says
    ``unknown``, which exits 1; an explicit status wins over the raw one."""
    for raw in ({}, {"status": None}, {"status": ""}, {"status": 0}, {"status": False}, {"status": []}):
        result = _result(raw, summary="s")
        assert result.status == "unknown" and cli._exit_code(result) == 1
        assert _result(raw, summary="s", status="blocked").status == "blocked"
    assert _result({"status": "pass"}, summary="s").status == "pass"


# request commands and dispatch --------------------------------------------------------------------------------

def _leaves(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    groups = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
    if not groups:
        return {path}
    return {leaf for group in groups for name, child in group.choices.items() for leaf in _leaves(child, (*path, name))}


def _dispatched() -> set[tuple[str, ...]]:
    """The commands ``_dispatch`` compares ``args.command`` (and ``args.<command>_command``) with."""
    found: set[tuple[str, ...]] = set()
    tree = ast.parse(inspect.getsource(cli._dispatch))
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        compared: dict[str, str] = {}
        for test in ast.walk(node.test):
            if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Attribute)
                    and isinstance(test.ops[0], ast.Eq) and isinstance(test.comparators[0], ast.Constant)):
                compared[test.left.attr] = test.comparators[0].value
        if "command" in compared:
            sub = compared.get(f"{compared['command']}_command")
            found.add((compared["command"],) if sub is None else (compared["command"], sub))
    return found


def test_every_command_the_parser_accepts_is_dispatched():
    """PROVED-EXHAUSTIVE over the leaves of the argument parser: each is a request command, has its own branch in
    ``_dispatch`` or is a ``netedit`` command (one branch for all), so none falls through to the help text."""
    leaves = _leaves(cli._build_parser())
    request = {(command,) if sub is None else (command, sub) for command, sub in cli._REQUEST_COMMANDS}
    branches = _dispatched()
    assert request <= leaves
    for leaf in leaves - request:
        assert leaf in branches or leaf[0] == "netedit", leaf
    assert not (branches - leaves - {("netedit",)}), "a dispatch branch no parser command reaches"
    assert not (request & branches), "a request command shadowed by its own branch"


def test_every_request_command_parses_resolves_and_names_a_function_with_keyword_arguments():
    """PROVED-EXHAUSTIVE over ``_REQUEST_COMMANDS``: the parser accepts the command with a request file,
    ``_request_command`` resolves it to its own entry, the function exists, and it takes keyword arguments (the
    keys of the request object)."""
    parser = cli._build_parser()
    seen = set()
    for (command, sub), (module, function, description) in cli._REQUEST_COMMANDS.items():
        argv = [command, "request.json"] if sub is None else [command, sub, "request.json"]
        for extra in ([], ["--json"]):
            args = parser.parse_args(argv + extra)
            assert cli._request_command(args) == (module, function)
            assert args.request_file == "request.json" and bool(getattr(args, "json", False)) == bool(extra)
        target = getattr(importlib.import_module(module), function)
        kinds = {parameter.kind for parameter in inspect.signature(target).parameters.values()}
        assert callable(target) and inspect.Parameter.POSITIONAL_ONLY not in kinds
        assert description.strip() and (module, function) not in seen
        seen.add((module, function))


def test_no_other_command_resolves_to_a_request_function():
    """PROVED-EXHAUSTIVE over the parser leaves that take no further required argument than those given here:
    only the keys of ``_REQUEST_COMMANDS`` resolve; ``run compare`` beside ``run config`` does not."""
    parser = cli._build_parser()
    assert cli._request_command(parser.parse_args(["run", "compare"])) is None
    assert cli._request_command(parser.parse_args(["preflight"])) is None
    assert cli._request_command(parser.parse_args(["review", "render", "request.json", "out"])) is None
    assert cli._request_command(parser.parse_args(["run", "config", "r.json"])) is not None


@pytest.mark.parametrize("payload", ["[]", "1", '"text"', "null", "true"])
def test_a_request_that_is_not_an_object_is_refused(tmp_path, payload):
    """PROVED-EXHAUSTIVE over the JSON value kinds other than an object: ``_load_request`` raises."""
    path = tmp_path / "r.json"
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(ValueError):
        cli._load_request(str(path))


def test_a_failing_command_prints_one_json_error_and_exits_three(tmp_path, capsys):
    """TESTED on the three ways a request can fail before its function runs (no file, not JSON, not an object):
    ``main`` returns 3 and, with ``--json``, prints exactly one JSON object with status ``error``."""
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    array = tmp_path / "array.json"
    array.write_text("[]", encoding="utf-8")
    for request in (tmp_path / "missing.json", bad, array):
        assert cli.main(["build", str(request), "--json"]) == 3
        printed = json.loads(capsys.readouterr().out)
        assert printed["status"] == "error" and printed["error"]
        assert cli.main(["build", str(request)]) == 3
        captured = capsys.readouterr()
        assert captured.out == "" and captured.err.startswith("error: ")


# JSON output --------------------------------------------------------------------------------------------------

_JSON = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False, allow_infinity=False),
              st.text(st.characters(exclude_categories=("Cs",)), max_size=6)),
    lambda inner: st.one_of(st.lists(inner, max_size=3),
                            st.dictionaries(st.text(st.characters(exclude_categories=("Cs",)), max_size=4), inner,
                                            max_size=3)),
    max_leaves=10)


@given(result=st.dictionaries(st.text(st.characters(exclude_categories=("Cs",)), max_size=4), _JSON, max_size=4),
       status=st.sampled_from(["pass", "blocked", "review_required", "measured", "", "fail"]))
def test_json_output_is_the_sorted_dump_reads_back_equal_and_does_not_depend_on_key_order(capsys, result, status):
    """TESTED: ``_emit`` prints exactly ``json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)`` and a
    newline, the text reads back as the result, a result with its keys in another order prints the same bytes,
    and the exit code is that of the status whether or not JSON is printed."""
    result = {**result, "status": status}
    code = cli._emit(result, json_output=True)
    printed = capsys.readouterr().out
    assert printed == json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert json.loads(printed) == result
    assert cli._emit(dict(reversed(list(result.items()))), json_output=True) == code
    assert capsys.readouterr().out == printed
    assert cli._emit(result, json_output=False) == code == cli._exit_code(result)
    capsys.readouterr()


def test_a_result_that_cannot_be_serialized_prints_nothing(capsys):
    """TESTED on the value kinds JSON cannot hold (a set, a path, bytes, an object, a key that is a tuple): the
    error is raised before the first byte is printed."""
    for value in ({1, 2}, Path("x"), b"bytes", object()):
        with pytest.raises(TypeError):
            cli._print_json({"status": "pass", "a": 1, "z": value})
        assert capsys.readouterr().out == ""
    with pytest.raises(TypeError):
        cli._print_json({"status": "pass", ("a", "b"): 1})
    assert capsys.readouterr().out == ""


def test_keys_of_mixed_types_cannot_be_printed_sorted(capsys):
    """REFUTED assumption: every result ``json.dumps`` can print can be printed sorted. A dict with a text key and
    a number key serializes unsorted, but ``sort_keys=True`` cannot order them; ``_print_json`` raises and prints
    nothing. No result of the package was found to mix key types."""
    mixed = {"status": "pass", 1: "one"}
    assert json.loads(json.dumps(mixed)) == {"status": "pass", "1": "one"}
    with pytest.raises(TypeError):
        cli._print_json(mixed)
    assert capsys.readouterr().out == ""


def test_not_a_number_is_printed_as_a_token_that_is_not_json(capsys):
    """REFUTED: "JSON output is valid" does not hold for a result holding NaN or infinity. ``_print_json`` prints
    the tokens ``NaN`` and ``Infinity``, which Python reads back but a strict JSON parser rejects."""
    cli._print_json({"status": "pass", "value": float("nan"), "limit": float("inf")})
    printed = capsys.readouterr().out
    assert "NaN" in printed and "Infinity" in printed

    def refuse(token: str):
        raise ValueError(token)

    with pytest.raises(ValueError):
        json.loads(printed, parse_constant=refuse)


# command results ----------------------------------------------------------------------------------------------

class _WithToDict:
    def __init__(self, report):
        self._report = report

    def to_dict(self):
        return self._report


class _Bare:
    returncode = 0


def test_a_command_report_gets_its_status_from_the_return_code_and_the_input_is_not_changed():
    """PROVED-EXHAUSTIVE over the three accepted kinds of result (``to_dict``, mapping, pydantic model) x return
    code (0, 1, -9, None, False) x status (given or not): a given status is kept, else 0 is ``pass`` and anything
    else ``fail``; the report is a new dict and the input keeps its content."""
    for returncode, status in itertools.product([0, 1, -9, None, False], [None, "blocked", "pass"]):
        report = {"returncode": returncode, "stdout": "o"}
        if status is not None:
            report["status"] = status
        expected = status if status is not None else ("pass" if returncode == 0 else "fail")
        for result in (dict(report), _WithToDict(dict(report))):
            before = dict(result) if isinstance(result, dict) else dict(result.to_dict())
            read = command_result_dict(result)
            assert read["status"] == expected and read["returncode"] == returncode
            assert (result if isinstance(result, dict) else result.to_dict()) == before
            assert read is not result
    model = AstraToolResult(status="measured", summary="s")
    assert command_result_dict(model)["status"] == "measured"


def test_an_unknown_result_fails_raises_or_is_read_from_its_attributes():
    """PROVED-EXHAUSTIVE over the three ``unknown`` policies x an object with and without attributes: ``fail``
    names the type, ``raise`` raises, ``attributes`` reads the return code."""
    for value in (object(), 7, "text", None, _Bare()):
        assert command_result_dict(value)["status"] == "fail"
        assert type(value).__name__ in command_result_dict(value)["error"]
        with pytest.raises(TypeError):
            command_result_dict(value, unknown="raise")
        read = command_result_dict(value, unknown="attributes")
        assert read["status"] == ("pass" if isinstance(value, _Bare) else "fail")


def test_a_report_without_status_and_return_code_does_not_say_whether_the_command_passed():
    """REFUTED: "a new dict that always says whether the command passed" does not hold for a mapping (or a
    ``to_dict`` report) with neither ``status`` nor ``returncode``: it comes back without a status."""
    assert "status" not in command_result_dict({})
    assert "status" not in command_result_dict(_WithToDict({"stdout": "x"}))


# claim tiers --------------------------------------------------------------------------------------------------

STRICT = ("network_build", "connectivity", "road_connectivity_parity", "connection_semantics_parity",
          "routeability_audit")
REFERENCE_ONLY = ("reference_visual_detail", "reference_join_audit", "tls_semantics_parity", "tls_reality_audit",
                  "tls_aggregation", "reference_hierarchy_audit", "reference_scope_audit", "topology_audit")
OPTIONAL = ("reference_bbox_scope", "reference_road_alignment")
_DECISIONS = {
    "none": None,
    "pending": {"locations": [{"location_id": "a", "decision": "pending", "evidence": "seen"}]},
    "approved": {"locations": [{"location_id": "a", "decision": "approved", "evidence": "seen"}]},
    "rejected": {"locations": [{"location_id": "a", "decision": "rejected_with_evidence", "evidence": "seen"}]},
    "blank_evidence": {"locations": [{"location_id": "a", "decision": "approved", "evidence": " \n"}]},
    "other_location": {"locations": [{"location_id": "b", "decision": "approved", "evidence": "seen"}]},
}


def test_claim_tiers_over_every_combination_of_passed_and_failed_gates():
    """PROVED-EXHAUSTIVE over the gate abstraction the function reads (each of the 13 fixed gates passed or not,
    each of the 2 optional gates absent, passed or not: 73 728 cases), with six kinds of review decision for one
    location wherever strict_valid passes (85 248 evaluations): strict_valid passes exactly with its five gates; reference_aligned exactly with every required
    gate, so it implies strict_valid; manual_quality_reviewed passes exactly with strict_valid and an approved or
    rejected decision with evidence, is ``pending`` exactly when strict_valid passes and the decision is not
    complete, and ``fail`` otherwise; the highest tier is ``none`` exactly when strict_valid fails."""
    fixed = STRICT + REFERENCE_ONLY
    complete = {"approved", "rejected"}
    for values in itertools.product(("pass", "review_required"), repeat=len(fixed)):
        gates = dict(zip(fixed, values))
        strict = all(gates[name] == "pass" for name in STRICT)
        for optional in itertools.product((None, "pass", "blocked"), repeat=len(OPTIONAL)):
            status = {**gates, **{name: value for name, value in zip(OPTIONAL, optional) if value is not None}}
            reference = all(value == "pass" for value in status.values())
            # The decision only matters once strict_valid passes: every kind there, one kind elsewhere.
            for kind in (_DECISIONS if strict else ("approved",)):
                tiers = evaluate_claim_tiers(gate_status=status, review_locations=[{"location_id": "a"}],
                                             review_decisions=_DECISIONS[kind])
                assert tiers["strict_valid"]["status"] == ("pass" if strict else "fail")
                assert tiers["reference_aligned"]["status"] == ("pass" if reference else "fail")
                assert not reference or strict
                manual = "fail" if not strict else "pass" if kind in complete else "pending"
                assert tiers["manual_quality_reviewed"]["status"] == manual
                highest = ("manual_quality_reviewed" if manual == "pass" else "reference_aligned" if reference
                           else "strict_valid" if strict else "none")
                assert tiers["highest_passed_tier"] == highest
                assert tiers["tier_order"] == list(TIER_NAMES)
                assert tiers["strict_valid"]["failed_gates"] == [name for name in STRICT if gates[name] != "pass"]


def test_only_the_word_pass_passes_a_gate():
    """PROVED-EXHAUSTIVE over every status literal of the package and the spellings of ``pass`` that are not the
    word itself: a strict gate holding any of them fails strict_valid; a missing gate fails it too."""
    passing = dict.fromkeys(STRICT, "pass")
    assert evaluate_claim_tiers(gate_status=passing)["strict_valid"]["status"] == "pass"
    for word in [*STATUS_LITERALS, "PASS", "Pass", " pass", "pass ", "", "passed", "True", "None"]:
        if word == "pass":
            continue
        for gate in STRICT:
            tiers = evaluate_claim_tiers(gate_status={**passing, gate: word})
            assert tiers["strict_valid"] == {"status": "fail", "required_gates": list(STRICT), "failed_gates": [gate]}
            assert tiers["highest_passed_tier"] == "none"
    for gate in STRICT:
        missing = {name: "pass" for name in STRICT if name != gate}
        assert evaluate_claim_tiers(gate_status=missing)["strict_valid"]["failed_gates"] == [gate]
    assert evaluate_claim_tiers(gate_status=None)["highest_passed_tier"] == "none"


def test_the_manual_tier_passes_without_a_person_when_nothing_is_marked_for_review():
    """REFUTED: "manual_quality_reviewed means a person decided" does not hold. With the five strict gates passed
    and no review location the tier passes with zero decisions, and it is the highest tier although
    reference_aligned failed: the three tiers are not a chain. The workflow report shows this status as
    ``review_decisions_status``. Left as it is: whether an empty review is a passed review is the owner's call."""
    tiers = evaluate_claim_tiers(gate_status=dict.fromkeys(STRICT, "pass"), review_locations=[], review_decisions=None)
    assert tiers["manual_quality_reviewed"]["status"] == "pass"
    assert tiers["manual_quality_reviewed"]["decision_count"] == 0
    assert tiers["reference_aligned"]["status"] == "fail"
    assert tiers["highest_passed_tier"] == "manual_quality_reviewed"


def test_a_pending_decision_for_a_location_nobody_marked_holds_the_manual_tier_back():
    """REFUTED assumption: only decisions of marked locations count. A decision left ``pending`` for a location
    that is not (or no longer) in the review list keeps the tier ``pending``, while missing evidence is only
    asked of marked locations."""
    gates = dict.fromkeys(STRICT, "pass")
    stale = {"locations": [{"location_id": "gone", "decision": "pending"}]}
    assert evaluate_claim_tiers(gate_status=gates, review_decisions=stale)["manual_quality_reviewed"]["status"] \
        == "pending"
    unproved = {"locations": [{"location_id": "gone", "decision": "approved", "evidence": ""}]}
    assert evaluate_claim_tiers(gate_status=gates, review_decisions=unproved)["manual_quality_reviewed"]["status"] \
        == "pass"
