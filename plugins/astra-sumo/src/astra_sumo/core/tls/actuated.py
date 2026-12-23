"""Settings of actuated programs that netconvert 1.27.1 cannot write itself."""
from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

from ..xml_stream import rewrite_indented

# An actuated program counts a loop only when every way on of its lane has the full green. A lane that goes straight on and
# also turns with give-way green has none, and its green can end after 5 s with a queue before it: 498 of 1,491 lane greens on a
# Hamburg network of December 2026. With this parameter SUMO uses every loop and ignores a car that has stood on one for so many
# seconds, 30 as its manual suggests (Simulation/Traffic_Lights, Detectors). There, teleports by 08:00 fell from 932 to 564 (one seed).
JAM_THRESHOLD_S = 30.0


def set_jam_threshold(net_file: Path, seconds: float = JAM_THRESHOLD_S) -> int:
    """Give every actuated program of a built network a ``jam-threshold``, in place. A program that has one keeps it."""
    changed = 0

    def edit(_: int, element: ET.Element) -> ET.Element:
        nonlocal changed
        if element.tag == "tlLogic" and element.get("type") == "actuated" and not any(
                child.tag == "param" and child.get("key") == "jam-threshold" for child in element):
            ET.SubElement(element, "param", key="jam-threshold", value=f"{seconds:g}")
            changed += 1
        return element

    rewrite_indented(net_file, edit)
    return changed


# The longest cycle an actuated program may reach when every approach is full: a usual upper limit for city signals, chosen
# before the test. netconvert lets each green run up to 50 s, whatever its plan, so a program with five greens could take
# 326 s, and a short left-turn green that also holds through lanes stayed open for them. It delays a stall and does not cure it:
# teleports on that network by 07:30 24 instead of 56, by 08:00 279 instead of 269 (means of three seeds).
LONGEST_CYCLE_S = 120.0


def limit_cycles(net_file: Path, longest_s: float = LONGEST_CYCLE_S) -> int:
    """Lower the maximum greens of actuated programs, in place, so that no cycle is longer than ``longest_s``.

    The maxima share the time in proportion to the planned greens; none is raised, and none falls below its plan or its
    minimum. A program with one green, or with an order of its own (``next``), stays as it is."""
    changed = 0

    def edit(_: int, element: ET.Element) -> ET.Element:
        nonlocal changed
        if element.tag != "tlLogic" or element.get("type") != "actuated":
            return element
        phases = element.findall("phase")
        greens = [phase for phase in phases if float(phase.get("maxDur", "0")) > float(phase.get("minDur", "0"))]
        fixed = sum(float(phase.get("duration", "0")) for phase in phases if phase not in greens)
        planned = sum(float(phase.get("duration", "0")) for phase in greens)
        if (len(greens) < 2 or any("next" in phase.attrib for phase in phases)
                or fixed + sum(float(phase.get("maxDur", "0")) for phase in greens) <= longest_s):
            return element
        share = max(1.0, (longest_s - fixed) / planned)
        for phase in greens:
            limit = max(float(phase.get("duration", "0")) * share, float(phase.get("minDur", "0")))
            phase.set("maxDur", f"{min(float(phase.get('maxDur', '0')), float(int(limit))):g}")
        changed += 1
        return element

    rewrite_indented(net_file, edit)
    return changed
