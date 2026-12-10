from pathlib import Path
from typing import Any

from astra_sumo.core import sumo_commands
from astra_sumo.core.sumo_commands import (
    build_sumo_config_command,
)


def test_build_sumo_config_command() -> None:
    command = build_sumo_config_command(Path("scenario.sumocfg"), sumo_binary="sumo")

    assert command == ["sumo", "-c", "scenario.sumocfg"]


def _pass_result(command: list[str], cwd: Path | None) -> dict[str, Any]:
    return {
        "command": command,
        "cwd": str(cwd) if cwd else None,
        "status": "pass",
        "returncode": 0,
        "stdout": "",
        "stderr": "",
        "error": "",
    }


def test_run_sumo_config_uses_cwd_local_config_name(monkeypatch) -> None:
    calls: list[tuple[list[str], Path | None, float]] = []

    class FakeResult:
        status = "pass"

        def __init__(self, command: list[str], cwd: Path | None) -> None:
            self.command = command
            self.cwd = cwd

        def to_dict(self) -> dict[str, Any]:
            return _pass_result(self.command, self.cwd)

    def fake_run_command(
        command: list[str],
        *,
        cwd: Path | None = None,
        timeout_seconds: float = 60.0,
    ) -> FakeResult:
        calls.append((command, cwd, timeout_seconds))
        return FakeResult(command, cwd)

    monkeypatch.setattr(sumo_commands, "run_command", fake_run_command)

    report = sumo_commands.run_sumo_config(
        config_path=Path("scenario") / "smoke.sumocfg",
        sumo_binary="sumo",
        timeout_seconds=7.0,
    )

    assert calls == [(["sumo", "-c", "smoke.sumocfg"], Path("scenario"), 7.0)]
    assert report["status"] == "pass"
    assert report["claim_status"] == "diagnostic-demo"
