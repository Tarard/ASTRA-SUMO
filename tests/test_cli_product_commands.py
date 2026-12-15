from __future__ import annotations

import importlib
import json

import pytest

from astra_sumo import cli


@pytest.mark.parametrize("argv", [
    ["build"],
    ["source", "hamburg"],
    ["source", "paris"],
    ["source", "zurich"],
    ["calibrate", "map-detectors"],
    ["calibrate", "route-support"],
    ["calibrate", "count-constraints"],
    ["calibrate", "fit"],
    ["twin", "build"],
    ["twin", "replay"],
    ["run", "config"],
])
def test_a_request_file_command_calls_its_stage_with_the_request(monkeypatch, tmp_path, capsys, argv) -> None:
    key = (argv[0], argv[1] if len(argv) > 1 else None)
    module_name, function_name, _description = cli._REQUEST_COMMANDS[key]
    received: dict[str, object] = {}

    def stage(**kwargs: object) -> dict[str, object]:
        received.update(kwargs)
        return {"status": "pass"}

    monkeypatch.setattr(importlib.import_module(module_name), function_name, stage)
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"output_dir": str(tmp_path / "out"), "marker": 7}), encoding="utf-8")

    exit_code = cli.main([*argv, str(request), "--json"])

    assert exit_code == 0
    assert received == {"output_dir": str(tmp_path / "out"), "marker": 7}
    assert json.loads(capsys.readouterr().out)["status"] == "pass"


def test_every_request_file_command_names_a_function_that_exists() -> None:
    for module_name, function_name, _description in cli._REQUEST_COMMANDS.values():
        assert callable(getattr(importlib.import_module(module_name), function_name))
