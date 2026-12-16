from __future__ import annotations

import os
import platform
import shutil
import sys
from collections.abc import Callable
from importlib.util import find_spec
from typing import Any

from pydantic import BaseModel, Field

from .command_runner import resolve_sumo_program, run_command


class EnvironmentReport(BaseModel):
    status: str
    python_version: str
    platform: str
    sumo_home: str | None
    sumo_binary: str | None
    netconvert_binary: str | None = None
    netgenerate_binary: str | None
    duarouter_binary: str | None
    traci_available: bool
    sumolib_available: bool
    versions: dict[str, dict[str, Any]]
    warnings: list[str]
    claim_status: str
    python_executable: str | None = None
    python_module_origins: dict[str, str | None] = Field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return self.model_dump(mode="json")


def _default_version_runner(command: list[str], timeout_seconds: float = 10.0) -> dict[str, Any]:
    return run_command(command, timeout_seconds=timeout_seconds).to_dict()


def _program_a_command_runs(name: str) -> str | None:
    """Where a SUMO program is found the way every command finds it: in the locked ``eclipse-sumo`` package when
    that is installed, on ``PATH`` otherwise. A machine with another SUMO on ``PATH`` got that one named here
    while its runs used the packaged one."""
    resolved = resolve_sumo_program(name)
    return resolved if resolved != name else shutil.which(name)


def collect_environment_report(
    *,
    which_func: Callable[[str], str | None] = _program_a_command_runs,
    version_runner: Callable[[list[str], float], dict[str, Any]] = _default_version_runner,
    package_finder: Callable[[str], object | None] = find_spec,
) -> EnvironmentReport:
    sumo_binary = which_func("sumo")
    netconvert_binary = which_func("netconvert")
    netgenerate_binary = which_func("netgenerate")
    duarouter_binary = which_func("duarouter")

    warnings: list[str] = []
    if sumo_binary is None:
        warnings.append("sumo binary not found")
    if netconvert_binary is None:
        warnings.append("netconvert binary not found")
    if netgenerate_binary is None:
        warnings.append("netgenerate binary not found")
    if duarouter_binary is None:
        warnings.append("duarouter binary not found")

    versions: dict[str, dict[str, Any]] = {}
    for name, binary in {
        "sumo": sumo_binary,
        "netconvert": netconvert_binary,
        "netgenerate": netgenerate_binary,
        "duarouter": duarouter_binary,
    }.items():
        if binary:
            versions[name] = version_runner([binary, "--version"], 10.0)
            if versions[name].get("status") != "pass" or versions[name].get("returncode") != 0:
                warnings.append(f"{name} version command failed")

    package_specs = {name: package_finder(name) for name in ("traci", "sumolib")}
    traci_available = package_specs["traci"] is not None
    sumolib_available = package_specs["sumolib"] is not None
    if not traci_available:
        warnings.append("traci Python package not importable")
    if not sumolib_available:
        warnings.append("sumolib Python package not importable")

    status = "pass" if not warnings else "blocked"
    return EnvironmentReport(
        status=status,
        python_version=sys.version,
        python_executable=sys.executable,
        python_module_origins={name: getattr(spec, "origin", None) for name, spec in package_specs.items()},
        platform=platform.platform(),
        sumo_home=os.environ.get("SUMO_HOME"),
        sumo_binary=sumo_binary,
        netconvert_binary=netconvert_binary,
        netgenerate_binary=netgenerate_binary,
        duarouter_binary=duarouter_binary,
        traci_available=traci_available,
        sumolib_available=sumolib_available,
        versions=versions,
        warnings=warnings,
        claim_status="construction-check" if status == "pass" else "blocked",
    )
