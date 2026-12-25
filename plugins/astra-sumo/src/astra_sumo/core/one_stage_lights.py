"""Lights with one green stage for cars run their planned cycle (an option of the build, off by default).

At a light on a road without a crossing street every car stream has green at the same time, and the red is there for
people who walk across. netconvert plans 82 s of green for it but writes an actuated stage of 5 to 50 s. SUMO ends that
stage at the first gap of 3 s and serves the red each time, wanted or not: on an empty road the cars are stopped 277
times an hour. netconvert has a form that rests in green until a walker comes (``next="0 1"``), but it needs a crossing
in the network. A network for cars has none, so a light that rests there never stops a car.

With the option such a light keeps the seconds of its own plan as a fixed program. Two kinds stay as built. In a network
with crossings, a light that rests until a walker comes. And a light whose plan gives the cars less green than the built
light can give them: its other stages belonged to streams that the network no longer has, and the built light ends them
early, so fixed seconds would take green from the cars.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

from .artifact_io import copy_file_atomic, write_json_atomic
from .candidate_contracts import file_sha256


def _car_links(net_file: Path) -> tuple[dict[str, set[int]], set[str]]:
    """The link numbers of the car streams of each signal, and the signals that control a pedestrian crossing."""
    from .osm_access import _permission_set
    from .split_junctions import _elements

    cars: set[str] = set()
    crossings: set[str] = set()
    links: dict[str, set[int]] = {}
    with_crossing: set[str] = set()
    for element in _elements(Path(net_file)):
        if element.tag == "edge":
            if element.get("function") == "crossing":
                crossings.add(element.get("id", ""))
            elif not element.get("function"):
                cars.update(lane.get("id", "") for lane in element.findall("lane") if "passenger" in _permission_set(lane.attrib))
        elif element.tag == "connection" and element.get("tl"):
            signal = element.get("tl", "")
            own = "passenger" in _permission_set(element.attrib) if {"allow", "disallow"} & element.attrib.keys() else True
            start, end = (f"{element.get(edge)}_{element.get(lane)}" for edge, lane in (("from", "fromLane"), ("to", "toLane")))
            if own and start in cars and end in cars:
                links.setdefault(signal, set()).add(int(element.get("linkIndex", "-1")))
            elif element.get("to") in crossings:
                with_crossing.add(signal)
    return links, with_crossing


def _has_one_car_stage(program: ET.Element, links: set[int]) -> bool:
    """Whether the car streams all have green together or none has, and both happens."""
    green = []
    for phase in program.findall("phase"):
        state = phase.get("state", "")
        green.append({state[link] in "Gg" for link in links if link < len(state)})
    return all(len(colours) == 1 for colours in green) and {True} in green and {False} in green


def _green_shares(phases: list[ET.Element], link: int) -> tuple[float, float]:
    """The green share of the cars in the plan, and the largest share the built program can give them."""
    planned = {True: 0.0, False: 0.0}
    longest_green = shortest_rest = 0.0
    for phase in phases:
        seconds, green = float(phase.get("duration", "0")), phase.get("state", "")[link] in "Gg"
        planned[green] += seconds
        if green:
            longest_green += float(phase.get("maxDur", seconds))
        else:
            shortest_rest += float(phase.get("minDur", seconds))
    return (planned[True] / max(planned[True] + planned[False], 1e-9),
            longest_green / max(longest_green + shortest_rest, 1e-9))


def keep_planned_cycles(net_file: Path, output_dir: Path, *, network_for_cars: bool) -> dict[str, Any]:
    """Write a net in which the lights with one car stage run their planned seconds, and a report that names them.

    ``network_for_cars`` says that nobody walks in the network: then a light that rests in green until a walker comes gets
    its planned cycle too. Only the ``tlLogic`` elements of these lights change; the net given is not touched.
    """
    from .xml_stream import rewrite_indented

    source, output = Path(net_file).resolve(strict=True), Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    links, with_crossing = _car_links(source)
    rows: list[dict[str, Any]] = []
    target = output / f"{source.name.removesuffix('.net.xml')}_planned_cycles.net.xml"

    def edit(_index: int, element: ET.Element) -> ET.Element:
        signal = element.get("id", "")
        if element.tag != "tlLogic" or element.get("type") != "actuated" or not links.get(signal):
            return element
        if not _has_one_car_stage(element, links[signal]):
            return element
        phases = element.findall("phase")
        rests = any("next" in phase.attrib for phase in phases)
        planned, most = _green_shares(phases, min(links[signal]))
        reason = ("rests_until_a_walker_comes" if rests and signal in with_crossing and not network_for_cars
                  else "plan_gives_the_cars_less_green_than_the_built_light_can" if planned < most else "")
        seconds = [float(phase.get("duration", "0")) for phase in phases]
        row = {"signal": signal, "rested_in_green": rests, "changed": not reason, "cycle_s": sum(seconds),
               "green_s": sum(length for length, phase in zip(seconds, phases) if phase.get("state", "")[min(links[signal])] in "Gg")}
        rows.append(row | ({"reason": reason} if reason else {}))
        if not reason:
            element.set("type", "static")
            for phase in phases:
                for key in ("minDur", "maxDur", "next"):
                    phase.attrib.pop(key, None)
        return element

    copy_file_atomic(source, target)
    rewrite_indented(target, edit)
    changed = [row for row in rows if row["changed"]]
    if not changed:
        target.unlink()
    report = {
        "status": "measured" if changed else "no_effect", "net_file": str(target if changed else source),
        "net_file_sha256": file_sha256(target if changed else source), "input": {"path": str(source), "sha256": file_sha256(source)},
        "changed_count": len(changed), "lights": rows,
        "left_resting_count": sum(row.get("reason") == "rests_until_a_walker_comes" for row in rows),
        "left_with_little_green_count": sum(row.get("reason", "").startswith("plan_gives") for row in rows),
        "claim_boundary": "The light stops the cars as often as netconvert's plan says. That is no record of a real light, "
                          "and it is not shown to let more cars arrive."}
    report["report_file"] = str(output / "one_stage_lights.json")
    write_json_atomic(output / "one_stage_lights.json", report)
    return report
