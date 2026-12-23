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
