"""Run-time supply settings for a detector twin: signal programs loaded as an additional file.

A network converted from OpenStreetMap carries netconvert's default fixed-time programs, which were not timed for
any demand. The twin may replace them in the run, never in the network file: SUMO activates the program of a
traffic light that is loaded last, so an additional file of ``tlLogic`` elements overrides the network's programs.
"""
from __future__ import annotations

import math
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


# Arms within this angle of each other arrive side by side; arms further than 180 minus it apart face each other.
ARM_ANGLE_DEG = 45.0
_TURNS_RIGHT = frozenset({"r", "R"})


def _heading(shape: list[tuple[float, ...]]) -> float:
    (x1, y1), (x2, y2) = shape[-2][:2], shape[-1][:2]
    return math.degrees(math.atan2(x2 - x1, y2 - y1)) % 360.0


def arm_programs(net_file: Path, output: Path, *, program_id: str = "astra_arms") -> dict[str, Any]:
    """Write programs in which approaches that face each other, or arrive side by side, share a green.

    netconvert pairs single incoming edges. A road that reaches a junction as two edges (two carriageways, a
    slip lane) leaves an approach without a partner, and each such edge gets a green of its own: on the Hamburg
    twin network a junction with five incoming edges had four green groups of 15-20 s where the hand-made
    network has two of 33 s. Here two green groups of a program become one when

    - every pair of their approaches faces each other or arrives side by side (right turns do not count: a right
      turn often runs with another approach's green as well),
    - no two through movements of approaches that face each other cross, and
    - the groups have the same sequence of phases (green, extension, yellow, red), so that every yellow stays.

    In the joined group a movement that conflicts with a movement of the other group yields (``g``) when it is
    a turn, or when both are through movements of approaches side by side; the junction's right of way then
    decides, as in netconvert's own groups. A link no car may use (a crossing, a cycle path) is green in the
    joined group only where it was green in both. Only programs of a single junction are changed; the others
    keep the network's program and are not written.
    """
    import sumolib

    net = sumolib.net.readNet(str(net_file), withPrograms=True, withInternal=False)
    logics = {element.get("id", ""): element for _event, element in ET.iterparse(net_file) if element.tag == "tlLogic"}
    root = ET.Element("additional")
    changed: list[dict[str, Any]] = []
    for tls in net.getTrafficLights():
        nodes = {connection[0].getEdge().getToNode() for connection in tls.getConnections()}
        element = logics.get(tls.getID())
        if len(nodes) != 1 or element is None:
            continue
        node = next(iter(nodes))
        links: dict[int, list[Any]] = {}  # signal index -> car connections it controls
        for connection in node.getConnections():
            if (connection.getTLSID() == tls.getID() and connection.getJunctionIndex() >= 0
                    and connection.getFromLane().allows("passenger")):
                links.setdefault(connection.getTLLinkIndex(), []).append(connection)
        phases = [dict(phase.attrib) for phase in element.findall("phase")]
        if not links or any(len(phase["state"]) <= max(links) for phase in phases):
            continue
        heading = {connection.getFrom().getID(): _heading(connection.getFrom().getShape())
                   for connections in links.values() for connection in connections}

        def car_green(state: str) -> bool:
            return "y" not in state and "Y" not in state and any(state[index] in "Gg" for index in links)

        # A group: a phase that is green for cars and the phases after it up to the next such phase.
        groups: list[list[dict[str, str]]] = []
        for phase in phases:
            if car_green(phase["state"]) or not groups:
                groups.append([phase])
            else:
                groups[-1].append(phase)

        def served(state: str) -> set[Any]:
            return {connection for index, connections in links.items() if state[index] in "Gg"
                    for connection in connections}

        def apart(first: Any, second: Any) -> float:
            return abs((heading[first.getFrom().getID()] - heading[second.getFrom().getID()] + 180.0) % 360.0 - 180.0)

        def yielding(first: str, second: str) -> set[int] | None:
            """Signal indices that yield when two groups run together, or None when they may not."""
            only_first, only_second = served(first) - served(second), served(second) - served(first)
            if not only_first or not only_second:
                return None
            for one in only_first:
                for other in only_second:
                    if (one.getDirection() not in _TURNS_RIGHT and other.getDirection() not in _TURNS_RIGHT
                            and ARM_ANGLE_DEG < apart(one, other) < 180.0 - ARM_ANGLE_DEG):
                        return None
            minor: set[int] = set()
            for one in only_first:
                for other in only_second:
                    if not node.areFoes(one.getJunctionIndex(), other.getJunctionIndex()):
                        continue
                    turning = [link for link in (one, other) if link.getDirection() != "s"]
                    if turning:
                        minor.update(link.getTLLinkIndex() for link in turning)
                    elif apart(one, other) <= ARM_ANGLE_DEG:
                        minor.update((one.getTLLinkIndex(), other.getTLLinkIndex()))
                    else:
                        return None
            return minor

        def kinds(group: list[dict[str, str]]) -> list[str]:
            return ["green" if car_green(phase["state"]) else "yellow" if "y" in phase["state"] else "other"
                    for phase in group]

        def joined(first: str, second: str, minor: set[int]) -> str:
            state = []
            for index, (one, other) in enumerate(zip(first, second)):
                if index in links:
                    signal = next(value for value in "Ggyr" if value in (one, other) or value == "r")
                    state.append("g" if signal == "G" and index in minor else signal)
                else:
                    state.append(one if one == other else "y" if {one, other} <= set("Ggy") else "r")
            return "".join(state)

        merges = 0
        first = 0
        while first < len(groups):
            second = first + 1
            while second < len(groups):
                one, other = groups[first], groups[second]
                minor = (yielding(one[0]["state"], other[0]["state"])
                         if car_green(one[0]["state"]) and car_green(other[0]["state"]) and kinds(one) == kinds(other)
                         else None)
                if minor is None:
                    second += 1
                    continue
                for phase, partner in zip(one, other):
                    phase["state"] = joined(phase["state"], partner["state"], minor)
                    for key in ("duration", "minDur", "maxDur"):
                        if key in phase and key in partner:
                            phase[key] = f"{max(float(phase[key]), float(partner[key])):g}"
                del groups[second]
                merges += 1
            first += 1
        if not merges:
            continue
        logic = ET.SubElement(root, "tlLogic", id=tls.getID(), programID=program_id, type=element.get("type", "static"),
                              offset=element.get("offset", "0"))
        for group in groups:
            for phase in group:
                ET.SubElement(logic, "phase", phase)
        for parameter in element.findall("param"):
            ET.SubElement(logic, "param", dict(parameter.attrib))
        changed.append({"tls_id": tls.getID(), "green_groups_before": merges + len([g for g in groups if car_green(g[0]["state"])]),
                        "green_groups_after": len([g for g in groups if car_green(g[0]["state"])]),
                        "cycle_before_s": sum(float(phase.get("duration")) for phase in element.findall("phase")),
                        "cycle_after_s": sum(float(phase["duration"]) for group in groups for phase in group)})
    if not changed:
        return {"programs": 0, "file": None, "changed": []}
    tree = ET.ElementTree(root)
    ET.indent(tree, space="    ")
    tree.write(output, encoding="utf-8", xml_declaration=True)
    return {"programs": len(changed), "file": str(output), "changed": changed[:20]}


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
