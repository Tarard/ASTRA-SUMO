from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from astra_sumo.core.command_results import command_result_dict
from astra_sumo.core.command_runner import CommandResult


def test_a_command_result_is_copied_with_every_field() -> None:
    result = CommandResult(command=["sumo"], cwd=None, status="fail", returncode=3, stderr="boom")

    report = command_result_dict(result)

    assert report == result.to_dict()
    assert report is not result.to_dict()


def test_a_mapping_is_copied_and_a_missing_status_follows_the_returncode() -> None:
    source = {"returncode": 0, "stdout": "ok"}

    assert command_result_dict(source) == {"returncode": 0, "stdout": "ok", "status": "pass"}
    assert "status" not in source
    assert command_result_dict({"returncode": 1})["status"] == "fail"
    assert command_result_dict({"status": "blocked", "returncode": 0})["status"] == "blocked"
    assert command_result_dict({"note": "no exit code"}) == {"note": "no exit code"}


def test_an_unknown_object_fails_by_default_and_names_its_type() -> None:
    report = command_result_dict(object())

    assert report["status"] == "fail" and report["returncode"] is None
    assert "object" in report["error"]


def test_an_unknown_object_raises_when_the_caller_asks_for_it() -> None:
    with pytest.raises(TypeError, match="unsupported command result: object"):
        command_result_dict(object(), unknown="raise")


def test_attributes_of_a_finished_process_become_the_report() -> None:
    finished = subprocess.CompletedProcess(["sumo"], 0, stdout="done", stderr="")

    assert command_result_dict(finished, unknown="attributes") == {
        "status": "pass", "returncode": 0, "stdout": "done", "stderr": "", "error": ""}
    assert command_result_dict(SimpleNamespace(), unknown="attributes")["status"] == "fail"
    assert command_result_dict(SimpleNamespace(status="timeout", returncode=None), unknown="attributes")["status"] == "timeout"
