from pathlib import Path
import sys
from types import SimpleNamespace

from astra_sumo.core.environment import collect_environment_report


def test_collect_environment_report_uses_runner_and_reports_tools(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_which(name: str) -> str | None:
        if name in {"sumo", "netconvert", "netgenerate", "duarouter"}:
            return f"C:/SUMO/bin/{name}.exe"
        return None

    def fake_runner(command: list[str], timeout_seconds: float = 10.0):
        calls.append(command)
        return {
            "command": command,
            "status": "pass",
            "returncode": 0,
            "stdout": f"{command[0]} version 1.20.0",
            "stderr": "",
            "error": "",
        }

    def fake_package_finder(name: str) -> object | None:
        if name in {"traci", "sumolib"}:
            return object()
        return None

    report = collect_environment_report(
        which_func=fake_which,
        version_runner=fake_runner,
        package_finder=fake_package_finder,
    )

    assert report.status == "pass"
    assert report.sumo_binary == "C:/SUMO/bin/sumo.exe"
    assert report.netconvert_binary == "C:/SUMO/bin/netconvert.exe"
    assert report.netgenerate_binary == "C:/SUMO/bin/netgenerate.exe"
    assert report.duarouter_binary == "C:/SUMO/bin/duarouter.exe"
    assert ["C:/SUMO/bin/sumo.exe", "--version"] in calls


def test_collect_environment_report_blocks_when_sumo_missing() -> None:
    report = collect_environment_report(which_func=lambda name: None)

    assert report.status == "blocked"
    assert "sumo binary not found" in report.warnings


def test_environment_reports_actual_python_lookup_paths_without_a_new_gate():
    origins = {"sumolib": "C:/external-SUMO/tools/sumolib/__init__.py",
               "traci": "C:/project/.venv/Lib/site-packages/traci/__init__.py"}
    report = collect_environment_report(which_func=lambda name: f"C:/project/native/{name}.exe",
        version_runner=lambda *args: {"status": "pass", "returncode": 0},
        package_finder=lambda name: SimpleNamespace(origin=origins[name]))
    assert report.python_executable == sys.executable
    assert report.python_module_origins == origins
    assert report.to_dict()["python_module_origins"] == origins
    assert report.status == "pass" and not report.warnings


def test_collect_environment_report_blocks_when_python_packages_missing() -> None:
    def fake_which(name: str) -> str | None:
        if name in {"sumo", "netconvert", "netgenerate", "duarouter"}:
            return f"C:/SUMO/bin/{name}.exe"
        return None

    def fake_runner(command: list[str], timeout_seconds: float = 10.0):
        return {
            "command": command,
            "status": "pass",
            "returncode": 0,
            "stdout": f"{command[0]} version 1.20.0",
            "stderr": "",
            "error": "",
        }

    report = collect_environment_report(
        which_func=fake_which,
        version_runner=fake_runner,
        package_finder=lambda name: None,
    )

    assert report.status == "blocked"
    assert report.traci_available is False
    assert report.sumolib_available is False
    assert "traci Python package not importable" in report.warnings
    assert "sumolib Python package not importable" in report.warnings


def test_preflight_names_the_sumo_a_command_runs_not_another_one_on_the_path(monkeypatch) -> None:
    from astra_sumo.core import environment

    # The locked package ships the programs; another SUMO is first on PATH.
    monkeypatch.setattr(environment, "resolve_sumo_program", lambda name: f"/venv/site-packages/sumo/bin/{name}")
    monkeypatch.setattr(environment.shutil, "which", lambda name: f"/usr/bin/{name}")
    asked: list[str] = []

    def version(command, timeout_seconds=10.0):
        asked.append(command[0])
        return {"status": "pass", "returncode": 0}

    report = collect_environment_report(version_runner=version, package_finder=lambda name: object())

    assert report.sumo_binary == "/venv/site-packages/sumo/bin/sumo"
    assert report.netconvert_binary == "/venv/site-packages/sumo/bin/netconvert"
    assert asked and all(path.startswith("/venv/") for path in asked)
    # Without the package a bare name stays a bare name, and PATH decides, as it does for a run.
    monkeypatch.setattr(environment, "resolve_sumo_program", lambda name: name)
    assert collect_environment_report(version_runner=version, package_finder=lambda name: object()).sumo_binary == "/usr/bin/sumo"
