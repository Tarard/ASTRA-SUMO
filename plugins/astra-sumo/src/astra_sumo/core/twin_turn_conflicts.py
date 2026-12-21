"""Screen fitted turns whose internal paths cross under simultaneous protected greens.

A static route-choice prior on network programs. It does not change traffic lights,
predict the phase when a vehicle arrives, or certify junction safety.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from typing import Any

from shapely.geometry import LineString

Movement = tuple[str, str]


def _movement_support(root: ET.Element) -> Counter[Movement]:
    """Sum conditional probabilities across origins, giving each calibrator equal weight."""
    support: Counter[Movement] = Counter()
    for distribution in root.findall("routeDistribution"):
        total = sum(float(route.attrib["probability"]) for route in distribution)
        for route in distribution:
            weight = float(route.attrib["probability"]) / total
            edges = route.attrib["edges"].split()
            for pair in zip(edges, edges[1:]):
                support[pair] += weight
    return support


def _crossings(net_file: Path, support: Counter[Movement]) -> list[dict[str, Any]]:
    shapes = {}
    states = {}
    links = defaultdict(list)
    for _, node in ET.iterparse(net_file):
        if node.tag == "edge" and node.get("function") == "internal":
            for lane in node.findall("lane"):
                if lane.get("shape"):
                    shapes[lane.attrib["id"]] = lane.attrib["shape"]
        elif node.tag == "tlLogic":
            states[node.attrib["id"]] = [phase.attrib["state"] for phase in node.findall("phase")]
        elif node.tag == "connection" and node.get("tl") and node.get("via"):
            pair = node.attrib["from"], node.attrib["to"]
            if pair in support and node.get("linkIndex", "").isdigit():
                links[node.attrib["tl"]].append((pair, node.attrib["via"], int(node.attrib["linkIndex"])))
        if node.tag not in {"lane", "phase"}:
            node.clear()

    result = []
    for tl, connections in links.items():
        paths = {}
        for (a, lane, i), (b, other, j) in combinations(connections, 2):
            if a[0] == b[0] or a[1] == b[1] or lane not in shapes or other not in shapes:
                continue
            if not any(max(i, j) < len(s) and s[i] == s[j] == "G" for s in states.get(tl, ())):
                continue
            for key in (lane, other):
                if key not in paths:
                    paths[key] = LineString([tuple(map(float, xy.split(",")[:2])) for xy in shapes[key].split()])
            if paths[lane].crosses(paths[other]):
                weaker = min((a, b), key=support.get) if support[a] != support[b] else None
                result.append({"signal": tl, "lanes": [lane, other], "movements": [a, b],
                               "support": [support[a], support[b]], "avoid": weaker})
    return result


def screen_turns(root: ET.Element, net_file: Path) -> dict[str, Any]:
    """Drop the less supported side only where the origin still has another route."""
    crossings = _crossings(net_file, _movement_support(root))
    avoid = {item["avoid"] for item in crossings if item["avoid"]}
    excluded = 0
    retained = []
    for distribution in root.findall("routeDistribution"):
        reject = []
        for route in distribution:
            edges = route.attrib["edges"].split()
            if any(pair in avoid for pair in zip(edges, edges[1:])):
                reject.append(route)
        if len(reject) == len(distribution):
            retained.append(distribution.attrib["id"])
        else:
            for route in reject:
                distribution.remove(route)
            excluded += len(reject)
    return {"basis": "network_programs", "crossings": crossings, "excluded_routes": excluded,
            "distributions_without_alternative": retained}
