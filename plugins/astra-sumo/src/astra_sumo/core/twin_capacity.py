"""Whether the signals of a network can pass the flows its detectors counted.

Checked before any demand is fitted, because no demand can put more vehicles through a signal than its green lets
pass: capacity first, then route choice. For every counted edge the next signalised edge downstream is found (the
edge itself, or the straightest continuation up to a few edges on), and the highest counted hourly flow is set
against lanes x saturation flow x green share. A fixed-time program gives one green share. An actuated program can
stretch a green to ``maxDur`` while the other greens shrink to ``minDur``, so it gives a range: the share as
written and the largest it can reach.

A ratio above 1 at the largest share means the counted flow cannot pass that approach in the simulation, whatever
the routes are. The signal times are netconvert's, not observed ones; a real junction that carries the flow has a
different program or more lanes than the network.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

# Vehicles one lane discharges per hour of green.
SATURATION_FLOW_PER_LANE_H = 1800.0
MAX_EDGES_DOWNSTREAM = 6


def _programs(net_file: Path) -> dict[str, list[dict[str, Any]]]:
    programs: dict[str, list[dict[str, Any]]] = {}
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "tlLogic":
            programs.setdefault(element.get("id", ""), [
                {"state": phase.get("state", ""), "duration": float(phase.get("duration", "0")),
                 "min": float(phase.get("minDur", phase.get("duration", "0"))),
                 "max": float(phase.get("maxDur", phase.get("duration", "0")))}
                for phase in element.findall("phase")])
            element.clear()
        elif element.tag in {"edge", "junction"}:
            element.clear()
    return programs


def green_shares(phases: list[dict[str, Any]], links: set[int]) -> tuple[float, float]:
    """The green share of a set of links as the program is written, and the largest an actuated program allows."""
    def green(phase: dict[str, Any]) -> bool:
        return any(index < len(phase["state"]) and phase["state"][index] in "Gg" for index in links)

    cycle = sum(phase["duration"] for phase in phases)
    written = sum(phase["duration"] for phase in phases if green(phase)) / cycle if cycle > 0 else 0.0
    own = sum(phase["max"] for phase in phases if green(phase))
    others = sum(phase["min"] for phase in phases if not green(phase))
    return written, (own / (own + others) if own + others > 0 else 0.0)


def signal_capacity_check(net: Any, net_file: Path, peak_flow_per_hour: dict[str, float],
                          edge_of_detector: dict[str, str]) -> dict[str, Any]:
    """Counted peak flow against signal capacity for each detector; ``net`` is the sumolib network of ``net_file``."""
    programs = _programs(net_file)
    lanes_at: dict[str, dict[str, set[int]]] = {}
    controller_of: dict[str, str] = {}
    for edge in net.getEdges(withInternal=False):
        for lane in edge.getLanes():
            if not lane.allows("passenger"):
                continue
            for connection in lane.getOutgoing():
                if connection.getTLSID():
                    lanes_at.setdefault(edge.getID(), {}).setdefault(lane.getID(), set()).add(connection.getTLLinkIndex())
                    controller_of[edge.getID()] = connection.getTLSID()
    rows = []
    for detector_id, edge_id in sorted(edge_of_detector.items()):
        flow = peak_flow_per_hour.get(detector_id)
        if not flow:
            continue
        edge, steps = net.getEdge(edge_id), 0
        while edge.getID() not in lanes_at and steps < MAX_EDGES_DOWNSTREAM:
            following = [other for other in edge.getOutgoing() if other.allows("passenger")]
            if not following:
                break
            # The continuation with the most lanes, then the fastest: the road the counted traffic mostly stays on.
            edge = max(following, key=lambda other: (other.getLaneNumber(), other.getSpeed(), other.getID()))
            steps += 1
        if edge.getID() not in lanes_at:
            continue
        phases = programs.get(controller_of[edge.getID()], [])
        shares = [green_shares(phases, links) for links in lanes_at[edge.getID()].values()]
        written = sum(SATURATION_FLOW_PER_LANE_H * share for share, _largest in shares)
        largest = sum(SATURATION_FLOW_PER_LANE_H * share for _share, share in shares)
        rows.append({"detector_id": detector_id, "detector_edge": edge_id, "signal_edge": edge.getID(),
                     "controller": controller_of[edge.getID()], "signalised_lanes": len(shares),
                     "counted_peak_per_hour": round(flow), "capacity_as_written_per_hour": round(written),
                     "capacity_at_most_per_hour": round(largest),
                     "ratio_as_written": round(flow / written, 2) if written else None,
                     "ratio_at_most": round(flow / largest, 2) if largest else None})
    def ratio(row: dict[str, Any], key: str) -> float:
        # No ratio: the approach never gets green. A ratio that rounds to 0.0 is a small flow, not a missing one.
        return 99.0 if row[key] is None else row[key]

    rows.sort(key=lambda row: -ratio(row, "ratio_at_most"))
    return {"status": "measured" if rows else "no_effect", "saturation_flow_per_lane_h": SATURATION_FLOW_PER_LANE_H,
            "detectors_checked": len(rows),
            "above_capacity_as_written": sum(ratio(row, "ratio_as_written") > 1.0 for row in rows),
            "above_capacity_at_most": sum(ratio(row, "ratio_at_most") > 1.0 for row in rows),
            "approaches": rows}
