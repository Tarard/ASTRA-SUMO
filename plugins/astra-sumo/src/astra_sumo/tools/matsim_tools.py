from __future__ import annotations

from typing import Any


def sumo_network_import_matsim(
    network_file: str,
    output_dir: str,
    name: str = "network",
    boundary_file: str | None = None,
    boundary_crs: str = "EPSG:4326",
    rule: str = "touch",
    exclude_modes: list[str] | str | None = None,
    network_crs: str | None = None,
    mode_map_file: str | None = None,
    internal_links: bool = False,
    roundabouts_guess: bool = False,
    netconvert_binary: str | None = None,
    timeout_seconds: float = 3600.0,
) -> dict[str, Any]:
    """Import one MATSim network_v2 file into SUMO and prove the import lossless by a roundtrip.

    The input is only read.  Every output goes to a new or empty ``output_dir``.
    """

    # Deferred so the default MCP profile starts without the road-network package.
    from astra_sumo.road_network.matsim_sumo import import_matsim_network

    return import_matsim_network(
        network_file=network_file,
        output_dir=output_dir,
        name=name,
        boundary_file=boundary_file,
        boundary_crs=boundary_crs,
        rule=rule,
        exclude_modes=exclude_modes,
        network_crs=network_crs,
        mode_map_file=mode_map_file,
        internal_links=internal_links,
        roundabouts_guess=roundabouts_guess,
        netconvert_binary=netconvert_binary,
        timeout_seconds=timeout_seconds,
    )
