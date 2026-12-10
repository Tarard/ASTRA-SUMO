"""Run-time supply settings for a detector twin: signal programs loaded as an additional file.

A network converted from OpenStreetMap carries netconvert's default fixed-time programs, which were not timed for
any demand. The twin may replace them in the run, never in the network file: SUMO activates the program of a
traffic light that is loaded last, so an additional file of ``tlLogic`` elements overrides the network's programs.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

# Bounds of an actuated green phase: short enough to serve the other approaches, long enough to clear a queue.
MIN_GREEN_S = 5.0
MAX_GREEN_S = 60.0


def _is_green(state: str) -> bool:
    return any(signal in "Gg" for signal in state) and not any(signal in "yY" for signal in state)


def actuated_programs(net_file: Path, output: Path, *, min_green_s: float = MIN_GREEN_S,
                      max_green_s: float = MAX_GREEN_S, program_id: str = "astra_actuated") -> dict[str, Any]:
    """Write an actuated copy of every fixed-time program of the network: same phase sequence and states, green
    phases extended or ended by SUMO's gap-based actuation between ``min_green_s`` and ``max_green_s``.

    Yellow and all-red phases keep their duration. Programs that are already actuated or delay-based are copied as
    they are, so every traffic light keeps exactly one program in the file.
    """
    root = ET.Element("additional")
    converted = kept = 0
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "tlLogic":
            logic = ET.SubElement(root, "tlLogic", id=element.get("id", ""), programID=program_id,
                                  offset=element.get("offset", "0"))
            if element.get("type", "static") == "static":
                logic.set("type", "actuated")
                converted += 1
            else:
                logic.set("type", element.get("type", "static"))
                kept += 1
            for phase in element.findall("phase"):
                attributes = dict(phase.attrib)
                if logic.get("type") == "actuated" and "minDur" not in attributes and _is_green(attributes["state"]):
                    duration = float(attributes["duration"])
                    attributes["minDur"] = f"{min(min_green_s, duration):g}"
                    attributes["maxDur"] = f"{max(max_green_s, duration):g}"
                ET.SubElement(logic, "phase", attributes)
            for parameter in element.findall("param"):
                ET.SubElement(logic, "param", dict(parameter.attrib))
            element.clear()
        elif element.tag in {"edge", "junction", "connection"}:
            element.clear()
    if not len(root):  # nothing to replace: the run keeps the network as it is
        return {"programs": 0, "made_actuated": 0, "copied": 0, "file": None}
    tree = ET.ElementTree(root)
    ET.indent(tree, space="    ")
    tree.write(output, encoding="utf-8", xml_declaration=True)
    return {"programs": converted + kept, "made_actuated": converted, "copied": kept, "file": str(output),
            "min_green_s": min_green_s, "max_green_s": max_green_s}


# Webster's method: saturation flow of one lane, and the cycle bounds of an urban signal.
SATURATION_PER_LANE_HOUR = 1800.0
MIN_CYCLE_S = 40.0
MAX_CYCLE_S = 120.0
MAX_FLOW_RATIO = 0.9


def turn_flows(route_file: Path, *, begin_s: float, end_s: float) -> dict[tuple[str, str], float]:
    """Vehicles per hour of each turn (edge to next edge) in the busiest hour of the window, per turn.

    Each turn takes the largest of its hourly counts, so every approach is timed for its own peak hour.
    """
    counted: dict[tuple[int, str, str], int] = {}
    for _event, element in ET.iterparse(route_file, events=("end",)):
        if element.tag == "vehicle":
            depart = float(element.get("depart", "0"))
            route = element.find("route")
            if route is not None and begin_s <= depart < end_s:
                hour = int((depart - begin_s) // 3600)
                edges = route.get("edges", "").split()
                for first, second in zip(edges, edges[1:]):
                    counted[(hour, first, second)] = counted.get((hour, first, second), 0) + 1
            element.clear()
    # A window shorter than an hour is scaled up to an hourly flow.
    scale = 3600.0 / min(max(end_s - begin_s, 1.0), 3600.0)
    flows: dict[tuple[str, str], float] = {}
    for (_hour, first, second), count in counted.items():
        flows[(first, second)] = max(flows.get((first, second), 0.0), count * scale)
    return flows


def webster_programs(net_file: Path, route_file: Path, output: Path, *, begin_s: float, end_s: float,
                     min_green_s: float = MIN_GREEN_S, program_id: str = "astra_webster") -> dict[str, Any]:
    """Fixed-time programs whose cycle and green splits follow Webster's method for the demand of a route file.

    Every program keeps its phase sequence and states. The lost time ``L`` is the time of its yellow and all-red
    phases; each green phase's flow ratio ``y`` is the largest flow of a link green in it over the saturation flow
    of one lane; the cycle is ``(1.5 L + 5) / (1 - Y)`` with ``Y`` the sum of the phase ratios (capped at 0.9,
    cycle between 40 and 120 s), and the green time is split in proportion to ``y``. A program without demand is
    copied unchanged.
    """
    import sumolib

    net = sumolib.net.readNet(str(net_file), withInternal=False)
    flows = turn_flows(route_file, begin_s=begin_s, end_s=end_s)
    root = ET.Element("additional")
    retimed = copied = 0
    oversaturated = []
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "tlLogic":
            tls_id = element.get("id", "")
            phases = [dict(phase.attrib) for phase in element.findall("phase")]
            links: dict[int, tuple[str, str]] = {}
            try:
                connections = net.getTLS(tls_id).getConnections()
            except KeyError:
                connections = []
            for incoming, outgoing, index in connections:
                links[int(index)] = (incoming.getEdge().getID(), outgoing.getEdge().getID())
            serving: dict[tuple[str, str], int] = {}
            for turn in links.values():
                serving[turn] = serving.get(turn, 0) + 1
            ratio = {index: flows.get(turn, 0.0) / serving[turn] / SATURATION_PER_LANE_HOUR
                     for index, turn in links.items()}
            green = [number for number, phase in enumerate(phases) if _is_green(phase["state"])]
            phase_ratio = {number: max((ratio.get(index, 0.0) for index, signal in enumerate(phases[number]["state"])
                                        if signal in "Gg"), default=0.0) for number in green}
            total = sum(phase_ratio.values())
            logic = ET.SubElement(root, "tlLogic", id=tls_id, programID=program_id, type="static",
                                  offset=element.get("offset", "0"))
            if total <= 0 or element.get("type", "static") != "static" or not green:
                copied += 1
                logic.set("type", element.get("type", "static"))
                for phase in phases:
                    ET.SubElement(logic, "phase", phase)
            else:
                retimed += 1
                if total > MAX_FLOW_RATIO:
                    oversaturated.append({"tls_id": tls_id, "flow_ratio": round(total, 3)})
                lost = sum(float(phase["duration"]) for number, phase in enumerate(phases) if number not in green)
                cycle = min(max((1.5 * lost + 5.0) / (1.0 - min(total, MAX_FLOW_RATIO)), MIN_CYCLE_S), MAX_CYCLE_S)
                cycle = max(cycle, lost + min_green_s * len(green))
                for number, phase in enumerate(phases):
                    attributes = {key: value for key, value in phase.items() if key not in {"minDur", "maxDur"}}
                    if number in green:
                        attributes["duration"] = f"{max(min_green_s, (cycle - lost) * phase_ratio[number] / total):.0f}"
                    ET.SubElement(logic, "phase", attributes)
            element.clear()
        elif element.tag in {"edge", "junction", "connection"}:
            element.clear()
    if not len(root):  # nothing to replace: the run keeps the network as it is
        return {"programs": 0, "retimed": 0, "copied": 0, "file": None, "flow_ratio_above_capacity": [],
                "oversaturated_programs": 0}
    tree = ET.ElementTree(root)
    ET.indent(tree, space="    ")
    tree.write(output, encoding="utf-8", xml_declaration=True)
    return {"programs": retimed + copied, "retimed": retimed, "copied": copied, "file": str(output),
            "flow_ratio_above_capacity": sorted(oversaturated, key=lambda row: -row["flow_ratio"])[:10],
            "oversaturated_programs": len(oversaturated)}
