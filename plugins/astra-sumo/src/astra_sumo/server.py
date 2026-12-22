from __future__ import annotations

import functools
import inspect
import os
from typing import Any

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .core.privacy_filter import ENVIRONMENT_VARIABLE, filtered_error, from_environment
from .core.sumo_commands import with_checked_programs

from .mcp_contract_tools import (
    astra_config_inspect,
    astra_demand_audit,
    astra_netedit_act,
    astra_netedit_close,
    astra_netedit_observe,
    astra_netedit_open,
    astra_network_audit,
    astra_network_compare_mcp,
    astra_network_import_matsim,
    astra_place_resolve,
    astra_preflight,
    astra_review_create,
    astra_run_compare,
)


DEFAULT_MCP_PROFILE = "default"
SUPPORTED_MCP_PROFILES = ("default", "netedit")


def _profile_from(value: str | None) -> str:
    profile = (
        value
        or os.environ.get("ASTRA_MCP_PROFILE")
        or DEFAULT_MCP_PROFILE
    ).strip().lower()
    if profile not in SUPPORTED_MCP_PROFILES:
        raise ValueError(
            f"unsupported ASTRA_MCP_PROFILE {profile!r}; "
            f"expected one of {', '.join(SUPPORTED_MCP_PROFILES)}"
        )
    return profile


def _with_privacy_filter(function: Any, name: str) -> Any:
    """The tool behind the same filter as the command line; the tool itself unless ASTRA_PRIVACY_DIR is set."""
    if not os.environ.get(ENVIRONMENT_VARIABLE, "").strip():
        return function

    @functools.wraps(function)
    def filtered(*args: Any, **kwargs: Any) -> Any:
        privacy = None
        try:
            privacy = from_environment()
            arguments = inspect.signature(function).bind(*args, **kwargs).arguments
            result = privacy.mask_result(function(**{key: privacy.reveal(value) for key, value in arguments.items()}))
            privacy.log_sent(name, result.model_dump_json())
            return result
        except Exception as exc:  # noqa: BLE001 - the host shows the message to the model.
            raise ValueError(filtered_error(privacy, name, exc)) from None

    return filtered


def _register_tool(
    server: FastMCP,
    function: Any,
    *,
    name: str,
    title: str,
    description: str,
    read_only: bool,
    destructive: bool,
    idempotent: bool,
    open_world: bool,
) -> None:
    server.add_tool(
        _with_privacy_filter(with_checked_programs(function), name),
        name=name,
        title=title,
        description=description,
        annotations=ToolAnnotations(
            title=title,
            readOnlyHint=read_only,
            destructiveHint=destructive,
            idempotentHint=idempotent,
            openWorldHint=open_world,
        ),
    )


def _register_default_tools(server: FastMCP) -> None:
    """Register the reduced 11-tool MCP surface under stable contract names."""

    _register_tool(
        server,
        astra_preflight,
        name="astra.preflight",
        title="Check ASTRA environment",
        description="Check Python, SUMO, and the ASTRA environment before network, demand, or replay work.",
        read_only=True,
        destructive=False,
        idempotent=True,
        open_world=False,
    )
    _register_tool(
        server,
        astra_config_inspect,
        name="astra.config.inspect",
        title="Inspect a SUMO config pair",
        description="Inspect a baseline and variant .sumocfg pair for missing inputs and shared outputs before comparing two runs.",
        read_only=True,
        destructive=False,
        idempotent=True,
        open_world=False,
    )
    _register_tool(
        server,
        astra_run_compare,
        name="astra.run.compare",
        title="Compare two SUMO runs",
        description="Compare baseline and variant SUMO summary/tripinfo outputs and return comparison gates.",
        read_only=True,
        destructive=False,
        idempotent=True,
        open_world=False,
    )
    _register_tool(
        server,
        astra_place_resolve,
        name="astra.place.resolve",
        title="Resolve an OSM place",
        description="Resolve a place name to a candidate OSM area and bbox. The OSM endpoint is fixed by ASTRA.",
        read_only=True,
        destructive=False,
        idempotent=True,
        open_world=True,
    )
    _register_tool(
        server,
        astra_network_audit,
        name="astra.network.audit",
        title="Audit one SUMO network",
        description="Audit one local SUMO network with a quick topology check or the standard topology, Connection Mode, and overlap checks. Writes only separate audit artifacts and never runs SUMO.",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=False,
    )
    _register_tool(
        server,
        astra_network_compare_mcp,
        name="astra.network.compare",
        title="Compare source and candidate networks",
        description="Compare a source and candidate SUMO network with a differential audit. Writes only separate review artifacts.",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=False,
    )
    _register_tool(
        server,
        astra_network_import_matsim,
        name="astra.network.import_matsim",
        title="Import a MATSim network",
        description=(
            "Import a MATSim network_v2 file, optionally cut to a GeoJSON boundary and without listed modes, into a "
            "SUMO net. Every MATSim value is kept as a matsim:* param or in a JSON sidecar, and a rebuild of the "
            "MATSim file from the SUMO net is compared with the source. Writes only into a new or empty directory. "
            "Status is measured, no_effect, or blocked. Signal timing, priorities, and junction shapes come from "
            "netconvert, not MATSim."
        ),
        read_only=False,
        destructive=False,
        idempotent=False,
        open_world=False,
    )
    _register_tool(
        server,
        astra_demand_audit,
        name="astra.demand.audit",
        title="Audit detector counts",
        description="Compare expected detector counts against SUMO E1 detector output and report detector-fit metrics.",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=False,
    )
    _register_tool(
        server,
        astra_review_create,
        name="astra.review.create",
        title="Create a network review page",
        description="Create a human-review HTML page for a SUMO network and available audit artifacts without overwriting source files.",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=False,
    )


def _register_netedit_tools(server: FastMCP) -> None:
    _register_tool(
        server,
        astra_netedit_open,
        name="astra.netedit.open",
        title="Open a NetEdit review session",
        description="Open the single hash-bound NetEdit diagnostic session. Requires immutable source/candidate/output paths and the source SHA-256.",
        read_only=False,
        destructive=False,
        idempotent=False,
        open_world=False,
    )
    _register_tool(
        server,
        astra_netedit_observe,
        name="astra.netedit.observe",
        title="Observe a NetEdit review session",
        description="Capture the current viewport and read persisted XML state from the active NetEdit session. Each call writes a new screenshot and session report.",
        read_only=False,
        destructive=False,
        idempotent=False,
        open_world=False,
    )
    _register_tool(
        server,
        astra_netedit_act,
        name="astra.netedit.act",
        title="Act in a NetEdit review session",
        description="Execute exactly one whitelisted NetEdit mouse or shortcut action. Pass the screenshot SHA-256 from the latest observe.",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=False,
    )
    _register_tool(
        server,
        astra_netedit_close,
        name="astra.netedit.close",
        title="Close a NetEdit review session",
        description="Finalize or abort the active NetEdit session. Finalize requires the latest screenshot SHA and runs the closing audits. Abort closes without saving. The source network is never modified.",
        read_only=False,
        destructive=True,
        idempotent=False,
        open_world=False,
    )


def create_server(profile: str | None = None) -> FastMCP:
    server = FastMCP("ASTRA")
    if _profile_from(profile) == "netedit":
        _register_netedit_tools(server)
    else:
        _register_default_tools(server)
    return server


async def _run_stdio() -> None:
    await create_server().run_stdio_async()


def main() -> None:
    anyio.run(_run_stdio)


if __name__ == "__main__":
    main()
