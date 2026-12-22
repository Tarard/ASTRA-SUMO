"""Limit concentrated demand on short approaches, keeping the observed calibrator flows.

All decisions use the new plan, including the routeSampler tails before truncation.
No signal overrides, loop positions, detector readings or prior simulation enter here.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .twin_supply import SATURATION_PER_LANE_HOUR

Movement = tuple[str, str]
PathEdges = tuple[str, ...]
LOOKAHEAD_M = 500.0
SHORT_APPROACH_M = 50.0
# A signal giving one lane half of its cycle. Aim below saturation, with a bound on diversions.
SINGLE_LANE_H = SATURATION_PER_LANE_HOUR / 2
TARGET_LOAD = 0.8
MAX_DIVERSION = 0.4
# SUMO defers insertion assuming one vehicle per three seconds. Pace low-demand origins only.
LOW_FLOW_H = 3600 / 3 / 2
MAX_INBOUND_SHARE = 0.1
SCHEDULE_SHARE = 0.85


def signal_lanes(net_file: Path) -> dict[Movement, set[str]]:
    """Distinct passenger approach lanes connected to each signalled movement."""
    allowed = set()
    links = []
    for _, node in ET.iterparse(net_file):
        if node.tag == "edge":
            for lane in node.findall("lane"):
                if ("passenger" in lane.get("allow", "passenger").split()
                        and "passenger" not in lane.get("disallow", "").split()):
                    allowed.add((node.attrib["id"], lane.attrib["index"]))
        elif node.tag == "connection" and node.get("tl") and "toLane" in node.attrib:
            links.append((node.attrib["from"], node.attrib["to"], node.attrib["fromLane"], node.attrib["toLane"]))
        if node.tag != "lane":
            node.clear()
    result = defaultdict(set)
    for a, b, i, j in links:
        if (a, i) in allowed and (b, j) in allowed:
            result[a, b].add(i)
    return dict(result)


def _paths(dist: ET.Element) -> dict[ET.Element, PathEdges]:
    return {r: tuple(r.attrib["edges"].split()) for r in dist}


def _mass(routes: Iterable[ET.Element]) -> float:
    return sum(float(r.attrib["probability"]) for r in routes)


def _scale(routes: Iterable[ET.Element], factor: float) -> None:
    for r in routes:
        r.set("probability", f'{float(r.attrib["probability"]) * factor:.12g}')


def _rates(root: ET.Element) -> dict[str, float]:
    return {c.attrib["edge"]: max((float(f.attrib["vehsPerHour"]) for f in c), default=0.)
            for c in root.findall("calibrator")}


def restore_alternatives(root: ET.Element, onward: dict[str, Counter[PathEdges]], lengths: dict[str, float],
                         signals: dict[Movement, set[str]], reversals: set[Movement], limit: int) -> list[dict[str, Any]]:
    """If the retained set forces peak traffic through one signal lane, recover fitted bypasses before screening."""
    peak = _rates(root)
    changes = []
    for dist in root.findall("routeDistribution"):
        paths = _paths(dist)
        first = next(iter(paths.values()))
        origin = first[0]
        if peak[origin] <= SINGLE_LANE_H:
            continue
        distance = 0.
        for i, (a, b) in enumerate(zip(first, first[1:])):
            distance += lengths[a]
            if distance > LOOKAHEAD_M or any(path[i:i+2] != (a, b) for path in paths.values()):
                break
            if len(signals.get((a, b), ())) == 1:
                options = []
                for path, weight in onward.get(origin, Counter()).most_common():
                    if path[-1] in peak or len(set(path)) < len(path):
                        continue
                    turns = set(zip(path, path[1:]))
                    if (a, b) in turns or turns & reversals or sum(lengths[e] for e in path) < LOOKAHEAD_M:
                        continue
                    options.append((path, weight))
                    if len(options) == limit:
                        break
                if options:
                    share = min(MAX_DIVERSION, 1 - TARGET_LOAD * SINGLE_LANE_H / peak[origin])
                    total = _mass(dist)
                    _scale(dist, 1 - share)
                    mass = sum(weight for _, weight in options)
                    for path, weight in options:
                        ET.SubElement(dist, "route", edges=" ".join(path), probability=f"{total*share*weight/mass:.12g}")
                    changes.append({"origin": origin, "movement": [a, b], "peak_h": peak[origin],
                                    "bypass_share_before_screen": share, "routes_added": len(options)})
                    break
            if b in peak:
                break
    return changes


def limit_shared_turns(root: ET.Element, lengths: dict[str, float],
                       signals: dict[Movement, set[str]]) -> list[dict[str, Any]]:
    """Split one shared lane equally between its two uses, conditional on the entire path to this fork.

    Inspect only short links between signals. A queue for the narrow movement
    can spill through the upstream signal before lanes have room to sort.
    Include vehicles which first entered at a more distant station.
    Only act on a binary fork with a single-lane turn contained in the wider movement.
    """
    counted = set(_rates(root))
    signal_exits = {b for _, b in signals}
    changes = []
    for dist in root.findall("routeDistribution"):
        forks = defaultdict(lambda: defaultdict(list))
        for route, path in _paths(dist).items():
            distance = float("inf")
            for i, (a, b) in enumerate(zip(path, path[1:])):
                if a in counted:
                    downstream = (path[i-1], a) in signals if i else a in signal_exits
                    distance = 0. if downstream else float("inf")
                distance += lengths[a]
                if distance <= SHORT_APPROACH_M:
                    forks[path[:i+1]][b].append(route)
        for prefix, turns in forks.items():
            if len(turns) != 2:
                continue
            a = prefix[-1]
            lanes = {b: signals.get((a, b), set()) for b in turns}
            small, large = sorted(turns, key=lambda b: len(lanes[b]))
            if len(lanes[small]) != 1 or not lanes[small] < lanes[large]:
                continue
            cap = 0.5 / len(lanes[large])
            x, y = _mass(turns[small]), _mass(turns[large])
            if x <= cap * (x+y):
                continue
            _scale(turns[small], cap * (x+y) / x)
            _scale(turns[large], (1-cap) * (x+y) / y)
            changes.append({"origin": prefix[0], "from": a, "narrow": small, "wide": large,
                            "share_before": x / (x+y), "share_after": cap})
    return changes


def paced_demand(calibrators: Path, output: Path) -> dict[str, Any]:
    """Schedule an early, evenly spaced base at near-isolated low-flow origins.

    SUMO counts departures on the edge in its calibrator ledger. Leave that calibrator
    active on the whole interval to supply the remainder and absorb upstream variation.
    """
    root = ET.parse(calibrators).getroot()
    peak = _rates(root)
    total = {c.attrib["edge"]: sum((float(f.attrib["end"]) - float(f.attrib["begin"]))
                                 * float(f.attrib["vehsPerHour"]) / 3600 for f in c)
             for c in root.findall("calibrator")}
    incoming: Counter[str] = Counter()
    for dist in root.findall("routeDistribution"):
        mass = _mass(dist)
        for route, path in _paths(dist).items():
            other = next((e for e in path[1:] if e in peak), None)
            if other is not None:
                incoming[other] += total[path[0]] * float(route.attrib["probability"]) / mass
    requests = []
    origins = []
    for cal in root.findall("calibrator"):
        edge = cal.attrib["edge"]
        if not 0 < peak[edge] <= LOW_FLOW_H or incoming[edge] > MAX_INBOUND_SHARE * total[edge]:
            continue
        n = len(requests)
        for f in cal:
            begin = int(f.attrib["begin"])
            duration = int(f.attrib["end"]) - begin
            count = round(duration * float(f.attrib["vehsPerHour"]) / 3600)
            for i in range(int(SCHEDULE_SHARE * count)):
                depart = begin + int((i + 0.5) * duration / count)
                requests.append((depart, edge, i, f))
        origins.append({"edge": edge, "upstream_ratio": incoming[edge]/total[edge], "scheduled": len(requests)-n})
    demand = ET.Element("routes")
    for idx, (depart, _, _, flow) in enumerate(sorted(requests, key=lambda item: item[:3])):
        attributes = {k: v for k, v in flow.attrib.items() if k in {"type", "route", "departLane",
                                                                     "departSpeed", "departPos"}}
        ET.SubElement(demand, "vehicle", id=f"paced_{idx}", depart=str(depart), **attributes)
    tree = ET.ElementTree(demand)
    ET.indent(tree, space="    ")
    tree.write(output, encoding="utf-8", xml_declaration=True)
    return {"origins": origins, "scheduled": len(requests), "file": str(output), "peak_limit_h": LOW_FLOW_H,
            "inbound_limit": MAX_INBOUND_SHARE, "schedule_share": SCHEDULE_SHARE}
