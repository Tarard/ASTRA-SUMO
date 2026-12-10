from __future__ import annotations

import functools
import inspect
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from .command_runner import run_command
from .artifact_io import write_json_atomic
from .candidate_contracts import file_sha256


class CommandRunner(Protocol):
    def __call__(
        self,
        command: list[str],
        *,
        cwd: Path | None = None,
        timeout_seconds: float = 60.0,
    ) -> Any: ...


def build_sumo_config_command(config_path: Path, *, sumo_binary: str = "sumo") -> list[str]:
    return [sumo_binary, "-c", str(config_path)]


def run_sumo_config(
    *,
    config_path: Path,
    sumo_binary: str = "sumo",
    timeout_seconds: float = 120.0,
) -> dict[str, Any]:
    result = run_command(
        build_sumo_config_command(Path(config_path.name), sumo_binary=sumo_binary),
        cwd=config_path.parent,
        timeout_seconds=timeout_seconds,
    )
    payload = result.to_dict()
    payload["claim_status"] = (
        "diagnostic-demo" if result.status == "pass" else "construction-invalid"
    )
    return payload


def run_sumo_load_audit(
    *,
    net_file: Path,
    output_dir: Path,
    sumo_binary: str = "sumo",
    timeout_seconds: float = 120.0,
    command_runner: CommandRunner = run_command,
) -> dict[str, Any]:
    """Load one immutable network in SUMO without normalizing or repairing it."""

    source = net_file.resolve()
    destination = output_dir.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    report_file = destination / "sumo-load-audit.json"
    manifest_file = destination / "sumo-load-audit.manifest.json"
    if not source.is_file():
        report = {
            "schema": "torii.sumo-load-audit/v1",
            "status": "fail",
            "source_net_file": str(source),
            "error": "network file does not exist",
            "source_network_mutation": False,
        }
    else:
        source_sha256 = file_sha256(source)
        command = [
            sumo_binary,
            "-n",
            str(source),
            "--no-step-log",
            "true",
            "--duration-log.disable",
            "true",
            "--begin",
            "0",
            "--end",
            "1",
        ]
        try:
            result = command_runner(
                command,
                cwd=destination,
                timeout_seconds=timeout_seconds,
            )
            command_report = (
                result.to_dict() if hasattr(result, "to_dict") else dict(result)
            )
        except (OSError, RuntimeError, TimeoutError, TypeError, ValueError) as exc:
            command_report = {
                "status": "fail",
                "returncode": None,
                "error": f"{type(exc).__name__}: {exc}",
            }
        source_immutable = file_sha256(source) == source_sha256
        status = (
            "pass"
            if command_report.get("status") == "pass"
            and command_report.get("returncode") == 0
            and source_immutable
            else "fail"
        )
        report = {
            "schema": "torii.sumo-load-audit/v1",
            "status": status,
            "source_net_file": str(source),
            "source_sha256": source_sha256,
            "source_network_mutation": not source_immutable,
            "command": command,
            "command_result": command_report,
        }
    write_json_atomic(report_file, report, sort_keys=True)
    artifacts = [{"path": str(report_file), "sha256": file_sha256(report_file)}]
    if source.is_file():
        artifacts.insert(0, {"path": str(source), "sha256": file_sha256(source)})
    write_json_atomic(
        manifest_file,
        {
            "schema": "torii.sumo-load-audit-manifest/v1",
            "status": report["status"],
            "source_network_mutation": report["source_network_mutation"],
            "artifacts": artifacts,
        },
        sort_keys=True,
    )
    return {
        **report,
        "report_file": str(report_file),
        "manifest_file": str(manifest_file),
    }


def discover_binaries() -> dict[str, str | None]:
    sumo_home_value = os.environ.get("SUMO_HOME", "").strip()
    sumo_home = Path(sumo_home_value).resolve() if sumo_home_value else None
    random_trips = None
    if sumo_home:
        candidate = sumo_home / "tools" / "randomTrips.py"
        if candidate.exists():
            random_trips = str(candidate)
    return {
        "netgenerate": _sumo_home_binary(sumo_home, "netgenerate") or shutil.which("netgenerate"),
        "netconvert": _sumo_home_binary(sumo_home, "netconvert") or shutil.which("netconvert"),
        "randomTrips": random_trips,
        "duarouter": _sumo_home_binary(sumo_home, "duarouter") or shutil.which("duarouter"),
        "sumo": _sumo_home_binary(sumo_home, "sumo") or shutil.which("sumo"),
    }


def _sumo_home_binary(sumo_home: Path | None, name: str) -> str | None:
    if sumo_home is None:
        return None
    for candidate in (sumo_home / "bin" / name, sumo_home / "bin" / f"{name}.exe"):
        if candidate.is_file():
            return str(candidate)
    return None


# The SUMO program each executable argument of an MCP tool may name.
_PROGRAMS_BY_ARGUMENT = {"sumo_binary": ("sumo", "sumo-gui"), "netconvert_binary": ("netconvert",)}


def checked_program(value: str | None, argument: str) -> str | None:
    """Return ``value`` if it names the SUMO program of ``argument``; raise ``ValueError`` otherwise.

    An MCP caller chooses this string and the tool executes it, so it may only be the program itself: its bare
    name or a path whose file name is that name, with or without ``.exe``.
    """
    if value is None:
        return None
    programs = _PROGRAMS_BY_ARGUMENT[argument]
    name = str(value).replace("\\", "/").rsplit("/", 1)[-1].casefold()
    if name.removesuffix(".exe") not in programs:
        raise ValueError(f"{argument} must name {' or '.join(programs)}, got {value!r}")
    return value


def with_checked_programs(function: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap an MCP tool so each executable argument it receives passes ``checked_program`` first."""
    arguments = [name for name in inspect.signature(function).parameters if name in _PROGRAMS_BY_ARGUMENT]
    if not arguments:
        return function

    @functools.wraps(function)
    def checked(*args: Any, **kwargs: Any) -> Any:
        bound = inspect.signature(function).bind_partial(*args, **kwargs)
        for name in arguments:
            if name in bound.arguments:
                checked_program(bound.arguments[name], name)
        return function(*args, **kwargs)

    return checked
