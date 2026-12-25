from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib
from types import ModuleType
from typing import Any

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "astra-sumo"
BOOTSTRAP = PLUGIN / "scripts" / "bootstrap_mcp.py"
RUNNER = PLUGIN / "scripts" / "run_astra_sumo.py"
RUNNER_LOCK = Path(f"{RUNNER}.lock")
REQUIREMENTS = RUNNER.with_suffix(".requirements.txt")


def _load_bootstrap() -> ModuleType:
    spec = importlib.util.spec_from_file_location("torii_mcp_bootstrap_regression", BOOTSTRAP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _mcp_server_config(plugin: Path = PLUGIN) -> dict[str, Any]:
    config = json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))
    return config["mcpServers"]["astra-sumo"]


def _script_metadata(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    start = text.index("# /// script\n") + len("# /// script\n")
    end = text.index("# ///\n", start)
    return tomllib.loads("\n".join(line[2:] for line in text[start:end].splitlines()))


async def _list_tools(plugin: Path) -> list[str]:
    server_config = _mcp_server_config(plugin)
    environment = os.environ.copy()
    environment.pop("ASTRA_MCP_PROFILE", None)
    parameters = StdioServerParameters(
        command=server_config["command"],
        args=server_config.get("args", []),
        cwd=plugin,
        env=environment,
    )
    with anyio.fail_after(90):
        async with stdio_client(parameters) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.list_tools()
                return [tool.name for tool in result.tools]


def test_runner_dependencies_match_the_root_project() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert _script_metadata(RUNNER)["dependencies"] == project["project"]["dependencies"]


def test_bootstrap_resolves_plugin_local_runner_and_lock() -> None:
    bootstrap = _load_bootstrap()

    assert bootstrap.PLUGIN_ROOT == PLUGIN
    assert bootstrap.RUNNER == RUNNER
    assert bootstrap.REQUIREMENTS == REQUIREMENTS
    assert bootstrap.REQUIREMENTS.is_file()


def test_mcp_config_does_not_launch_with_bare_python() -> None:
    server_config = _mcp_server_config()
    configured_executable = Path(server_config["command"]).stem.casefold()

    assert configured_executable != "python"


def test_mcp_config_installs_only_the_locked_versions() -> None:
    args = _mcp_server_config()["args"]
    assert (PLUGIN / args[args.index("--with-requirements") + 1]).resolve() == REQUIREMENTS

    lock = tomllib.loads(RUNNER_LOCK.read_text(encoding="utf-8"))["package"]
    listed = re.findall(r"^([A-Za-z0-9._-]+)==([^\s;]+)", REQUIREMENTS.read_text(encoding="utf-8"), flags=re.MULTILINE)
    assert sorted(listed) == sorted((package["name"], package["version"]) for package in lock)
    entries = re.split(r"\n(?=\S)", REQUIREMENTS.read_text(encoding="utf-8").strip())
    assert len(entries) == len(listed) and all("--hash=sha256:" in entry for entry in entries)
    for requirement in _script_metadata(RUNNER)["dependencies"]:
        name = re.split(r"[\[<>=!~; ]", requirement, maxsplit=1)[0].casefold().replace("_", "-")
        assert name in {package for package, _ in listed}, requirement


def test_bootstrap_starts_the_plugin_as_the_mcp_config_does() -> None:
    command = _load_bootstrap()._plugin_start_command()
    assert command is not None
    config = _mcp_server_config()["args"]
    assert command[1:] == [str((PLUGIN / arg).resolve()) if arg.startswith("./") else arg for arg in config]


def test_mcp_config_starts_default_profile_with_exactly_nine_tools() -> None:
    tool_names = anyio.run(_list_tools, PLUGIN)

    assert len(tool_names) == 9
    assert len(set(tool_names)) == 9


def _script_environment(runner: Path) -> Path | None:
    """The environment that uv keeps for this script. uv makes one for each path a script has and never removes it."""
    found = subprocess.run(["uv", "python", "find", "--script", str(runner)], capture_output=True, text=True, check=False)
    kept_in = Path(subprocess.run(["uv", "cache", "dir"], capture_output=True, text=True, check=True).stdout.strip()).resolve()
    python = Path(found.stdout.strip())
    environment = python.parent.parent
    # Only an environment in uv's own cache that carries this script's name, never an interpreter of the machine.
    if found.returncode == 0 and environment.name.startswith(f"{runner.stem.replace('_', '-')}-") and environment.parent.parent.resolve() == kept_in:
        return environment
    return None


def test_cached_plugin_copy_starts_without_repository_parents(tmp_path: Path) -> None:
    cached_plugin = tmp_path / "cache" / "marketplace" / "astra-sumo" / "local"
    shutil.copytree(PLUGIN, cached_plugin, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    assert not (cached_plugin / ".." / "..").resolve().joinpath("pyproject.toml").exists()

    tool_names = anyio.run(_list_tools, cached_plugin)

    assert len(tool_names) == 9
    assert len(set(tool_names)) == 9
    assert _script_environment(cached_plugin / "scripts" / RUNNER.name) is None  # a new folder leaves none behind
