"""The network-layers stage of the OSM cleanup workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from ..network.network_layers import (
    VEHICLE_LAYER_CLASSES,
    derive_network_layer,
    master_network_layer,
    measure_mode_components,
    measure_plain_cycleway_tags,
    measure_tls_cycles,
)


from ._shared import _NETWORK_LAYER_ERRORS


def _workflow_network_layers_section(
    *,
    master_net_file: Path,
    layers: Sequence[str],
    multimodal_master: bool,
    multimodal_modes: Sequence[str],
    output_dir: Path,
    netconvert_binary: str,
    sumo_binary: str,
    timeout_seconds: float,
    osm_file: Path | None = None,
    signals_planned_again: bool = False,
) -> dict[str, Any]:
    """Cut the requested layers from the master and gate each of them.

    A multimodal master yields a derived vehicle layer; otherwise the master is the vehicle layer. The multimodal
    layer is the master, and its bicycle and pedestrian networks are measured without pruning. The passenger
    gates run on ``gate_net_file``, which stays the master when no vehicle layer was cut.

    With ``signals_planned_again`` the caller plans every signal program of the vehicle layer afresh. A layer whose only
    difference from the master is the timeline of a controller is then usable, and the entry says so.
    """
    entries: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    gate_net_file = master_net_file
    for layer in layers:
        try:
            if layer == "vehicle" and multimodal_master:
                report = derive_network_layer(master_net_file, output_dir / "network_layers" / layer, layer,
                                              netconvert_binary=netconvert_binary, sumo_binary=sumo_binary,
                                              timeout_seconds=timeout_seconds)
            else:
                report = master_network_layer(master_net_file, layer)
        except _NETWORK_LAYER_ERRORS as exc:
            report = {"status": "blocked", "reason": "layer_not_written", "error": f"{type(exc).__name__}: {exc}"}
        if (signals_planned_again and layer == "vehicle" and report.get("net_file")
                and (report.get("identity") or {}).get("failed_checks") == ["controlled_link_timelines_equal"]):
            report = {**report, "status": "measured", "reason": "signal_timelines_differ_until_planned_again"}
        usable = report.get("status") in {"measured", "no_effect"} and bool(report.get("net_file"))
        reason = str(report.get("reason", "") or ("" if usable else "layer_not_written"))
        entry = {
            "status": str(report.get("status", "blocked")),
            "reason": reason,
            "net_file": str(report.get("net_file", "")),
            "sha256": str(report.get("sha256", "")),
            "derived_from_sha256": str(report.get("derived_from_sha256", "")),
            "modes": list(VEHICLE_LAYER_CLASSES) if layer == "vehicle" else list(multimodal_modes),
            "edge_count": report.get("edge_count", 0),
            "removed_edge_count": report.get("removed_edge_count", 0),
            "identity": dict(report.get("identity") or {"status": "blocked", "reason": reason}),
            "manifest_file": str(report.get("manifest_file", "")),
            "gate": "pass" if usable else "blocked",
        }
        if not usable:
            entry["gate_reason"] = reason
            warnings.append(f"The {layer} network layer "
                            + ("was written but is not usable" if entry["net_file"] else "was not written")
                            + f" ({reason})"
                            + ("; the passenger gates ran on the master instead (passenger_gate_net_file)"
                               if layer == "vehicle" else "")
                            + f". Inspect network_layers.{layer}.identity.")
        elif entry["identity"].get("review_reason"):
            # The layer is usable, but netconvert changed something the identity check lists for review.
            entry.update(gate="review_required", gate_reason=str(entry["identity"]["review_reason"]))
            controllers = entry["identity"].get("replanned_crossing_controllers") or []
            warnings.append(f"The {layer} network layer needs review ({entry['gate_reason']}): netconvert re-planned "
                            f"the crossing phases of {len(controllers)} controller(s) that lost a crossing. Inspect "
                            f"network_layers.{layer}.identity.")
        if layer == "multimodal":
            try:
                components = measure_mode_components(master_net_file, multimodal_modes)
            except _NETWORK_LAYER_ERRORS as exc:
                components = {"status": "blocked", "gate": "blocked", "reason": "mode_components_not_measured",
                              "error": f"{type(exc).__name__}: {exc}"}
            entry["components"] = components
            if entry["gate"] == "pass" and components.get("gate") != "pass":
                entry.update(gate=str(components.get("gate", "blocked")), gate_reason=str(components.get("reason", "")))
            for mode, row in (components.get("modes") or {}).items():
                if row.get("gate") != "pass":
                    share = row.get("largest_component_share")
                    warnings.append(f"The {mode} network of the multimodal layer needs review ({row.get('reason')}): its "
                                    f"largest component holds {'no' if share is None else f'{share:.1%} of the'} "
                                    f"{mode} edges, below {components['threshold']:.0%}.")
            if "bicycle" in multimodal_modes and osm_file is not None and osm_file.is_file():
                try:
                    cycleways = measure_plain_cycleway_tags(osm_file, master_net_file)
                except _NETWORK_LAYER_ERRORS as exc:
                    cycleways = {"status": "blocked", "reason": "plain_cycleway_tags_not_measured",
                                 "error": f"{type(exc).__name__}: {exc}"}
                entry["plain_cycleway_tags"] = cycleways
                if cycleways.get("without_bicycle_lane_count"):
                    warnings.append(f"{cycleways['without_bicycle_lane_count']} road way(s) tagged with a plain "
                                    "cycleway=lane or track got no bike lane in the multimodal layer; inspect "
                                    "network_layers.multimodal.plain_cycleway_tags.")
        if layer == "vehicle" and usable:
            gate_net_file = Path(entry["net_file"])
        entries[layer] = entry
    try:
        tls_cycles = measure_tls_cycles(master_net_file)
    except _NETWORK_LAYER_ERRORS as exc:
        tls_cycles = {"status": "blocked", "reason": "tls_cycles_not_measured", "error": f"{type(exc).__name__}: {exc}"}
    # Every layer inherits the master's programs, so a long cycle is a review item of the run.
    if tls_cycles.get("status") != "measured":
        tls_cycles["gate"] = "blocked"
    elif tls_cycles.get("long_cycle_controllers"):
        tls_cycles.update(gate="review_required", reason="long_signal_cycles")
        warnings.append(f"{len(tls_cycles['long_cycle_controllers'])} signal program(s) of the master have a cycle above "
                        f"{tls_cycles['threshold_s']:.0f} s (up to {tls_cycles['max_cycle_s']:.0f} s); inspect "
                        "master_tls_cycles before relying on their timing.")
    else:
        tls_cycles["gate"] = "pass"
    gates = {entry["gate"] for entry in entries.values()}
    gate = "blocked" if "blocked" in gates else "review_required" if "review_required" in gates else "pass"
    # Every layer that sets the gate names its reason, in layer order.
    gate_reason = ",".join(dict.fromkeys(entry["gate_reason"] for entry in entries.values()
                                         if gate != "pass" and entry["gate"] == gate))
    # Layers under review keep their reasons when another layer blocks the gate.
    review_layers = {layer: entry["gate_reason"] for layer, entry in entries.items()
                     if entry["gate"] == "review_required"}
    return {"network_layers": entries, "gate": gate, "reason": gate_reason, "review_layers": review_layers,
            "gate_net_file": gate_net_file, "master_tls_cycles": tls_cycles, "warnings": warnings}
