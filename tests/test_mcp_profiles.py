from __future__ import annotations

import subprocess
import sys

import anyio
import pytest

from astra_sumo.server import (
    DEFAULT_MCP_PROFILE,
    SUPPORTED_MCP_PROFILES,
    create_server,
)


async def _list_tools(profile: str | None = None) -> list[object]:
    return await create_server(profile).list_tools()


def test_reduced_profile_is_the_safe_default() -> None:
    assert DEFAULT_MCP_PROFILE == "default"
    assert SUPPORTED_MCP_PROFILES == ("legacy", "default", "netedit")


@pytest.mark.parametrize("profile", ["default", "netedit"])
def test_reduced_profiles_do_not_load_the_legacy_bundle(profile: str) -> None:
    deferred_modules = {
        "astra_sumo.legacy_tools",
        "astra_sumo.road_network.matsim_sumo",
        "astra_sumo.tools.digital_twin_tools",
        "astra_sumo.tools.road_network_tools",
        "astra_sumo.tools.run_tools",
        "astra_sumo.tools.workflow_tools",
    }
    script = (
        "import sys; "
        "from astra_sumo.server import create_server; "
        f"create_server({profile!r}); "
        f"deferred={deferred_modules!r}; "
        "assert deferred.isdisjoint(sys.modules), deferred.intersection(sys.modules)"
    )

    subprocess.run([sys.executable, "-c", script], check=True)


def test_default_profile_exposes_eleven_short_tools() -> None:
    tools = anyio.run(_list_tools, "default")

    assert [tool.name for tool in tools] == [
        "astra.preflight",
        "astra.config.inspect",
        "astra.run.compare",
        "astra.place.resolve",
        "astra.intersection.classify",
        "astra.signal.classify",
        "astra.network.audit",
        "astra.network.compare",
        "astra.network.import_matsim",
        "astra.demand.audit",
        "astra.review.create",
    ]
    assert all(tool.title for tool in tools)
    assert all(tool.description for tool in tools)


def test_netedit_profile_exposes_four_observation_loop_tools() -> None:
    tools = anyio.run(_list_tools, "netedit")

    assert [tool.name for tool in tools] == [
        "astra.netedit.open",
        "astra.netedit.observe",
        "astra.netedit.act",
        "astra.netedit.close",
    ]
    assert all(tool.annotations is not None for tool in tools)
    assert (
        next(tool for tool in tools if tool.name == "astra.netedit.observe")
        .annotations.readOnlyHint
        is False
    )
    assert next(tool for tool in tools if tool.name == "astra.netedit.act").annotations.destructiveHint is True


def test_default_tools_do_not_expose_dangerous_execution_controls() -> None:
    tools = anyio.run(_list_tools, "default")
    dangerous = {"sumo_binary", "netconvert_binary", "nominatim_url", "overpass_url"}

    for tool in tools:
        properties = set(tool.inputSchema.get("properties", {}))
        assert not (dangerous & properties), tool.name


def test_default_tools_have_output_schemas_and_annotations() -> None:
    tools = anyio.run(_list_tools, "default")

    assert all(tool.outputSchema for tool in tools)
    assert all(tool.annotations for tool in tools)
    assert all(tool.title for tool in tools)
    assert all(tool.description for tool in tools)


def test_unsupported_mcp_profile_fails_closed() -> None:
    with pytest.raises(ValueError, match="unsupported ASTRA_MCP_PROFILE"):
        create_server("unknown")


@pytest.mark.parametrize("value", ["sumo", "sumo-gui", "sumo.exe", "/opt/sumo/bin/sumo", r"C:\Sumo\bin\SUMO-GUI.exe", None])
def test_an_executable_argument_may_name_its_sumo_program(value: str | None) -> None:
    from astra_sumo.core.sumo_commands import checked_program

    assert checked_program(value, "sumo_binary") == value


@pytest.mark.parametrize("value", ["/bin/sh", "netconvert", "python", "sumo;rm", "/tmp/sumo/evil", r"C:\Windows\cmd.exe", ""])
def test_an_executable_argument_may_not_name_another_program(value: str) -> None:
    from astra_sumo.core.sumo_commands import checked_program

    with pytest.raises(ValueError, match="sumo_binary must name"):
        checked_program(value, "sumo_binary")


def test_a_legacy_tool_refuses_to_execute_a_program_that_is_not_sumo(tmp_path) -> None:
    marker = tmp_path / "ran.txt"
    script = tmp_path / "not-sumo"
    script.write_text(f"#!/bin/sh\necho ran > '{marker}'\n", encoding="utf-8")
    script.chmod(0o755)
    config = tmp_path / "scenario.sumocfg"
    config.write_text("<configuration/>", encoding="utf-8")

    async def call() -> object:
        return await create_server("legacy").call_tool(
            "sumo_run_config", {"config_path": str(config), "sumo_binary": str(script)}
        )

    with pytest.raises(Exception, match="sumo_binary must name"):
        anyio.run(call)
    assert not marker.exists()


def test_every_tool_with_an_executable_argument_is_registered_behind_the_check() -> None:
    for profile in SUPPORTED_MCP_PROFILES:
        server = create_server(profile)
        for tool in server._tool_manager.list_tools():
            arguments = set(tool.parameters.get("properties", {})) & {"sumo_binary", "netconvert_binary"}
            if arguments:
                assert hasattr(tool.fn, "__wrapped__"), (profile, tool.name)
