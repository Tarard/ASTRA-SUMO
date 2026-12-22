"""Plan where the vehicles of a calibrator start and which way they turn first.

An opt-in step on a freshly written calibrator plan. The calibrators still get exactly the observed counts, and
no loop output or held-out count enters the plan. Three things change:

- A route that ends on a counted edge, or turns around, is left out: a vehicle that arrives on a counted edge
  leaves the lane on top of a loop near its end and SUMO's loop does not count it.
- Where at least ``DOMINANT_SHARE`` of a counted edge's fitted route weight takes one first turn, the turns get
  ``FITTED_WEIGHT`` of their fitted share and the rest by their share of connection lanes. The fitted shares come
  from fastest paths on an empty network and can send a whole counted flow into one lane group; lane counts are a
  stand-in for turn capacity, not a measurement of turns, green time or discharge.
- ``screened`` first drops the less used of two movements whose paths cross under a simultaneous green
  (``twin_turn_conflicts``).
- ``paced`` also recovers fitted bypasses of forced single-lane movements, caps the share of a short
  approach's shared turn and schedules part of the low-volume source traffic (``twin_loading``).

Inserted vehicles start with their back just before the start of the lane, so a loop at the very start of a
counted edge sees them pass.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

POLICIES = ("local", "screened", "paced")
DOMINANT_SHARE = 0.85
FITTED_WEIGHT = 0.15
LANE_WEIGHT = 1 - FITTED_WEIGHT
DEFAULT_LENGTH_M = 5.0  # SUMO's passenger car
VEHICLE_TYPE_ID = "evidence_car"
Movement = tuple[str, str]


def _network(net_file: Path) -> tuple[dict[Movement, set[str]], set[Movement], dict[str, float]]:
    lanes: dict[Movement, set[str]] = defaultdict(set)
    reversals = set()
    lengths = {}
    for _, node in ET.iterparse(net_file):
        if node.tag == "connection":
            key = node.attrib["from"], node.attrib["to"]
            lanes[key].add(node.attrib["fromLane"])
            if node.get("dir") in {"t", "T"}:
                reversals.add(key)
        elif node.tag == "edge" and node.get("from"):
            lengths[node.attrib["id"]] = min(float(lane.attrib["length"]) for lane in node.findall("lane"))
        if node.tag != "lane":
            node.clear()
    return dict(lanes), reversals, lengths


def _balance(routes: ET.Element, lanes: dict[Movement, set[str]]) -> int:
    """Mix the fitted shares of the first turn with lane shares where one turn dominates; 1 if the fork changed."""
    turns: dict[str, list[ET.Element]] = defaultdict(list)
    first = ""
    for route in routes:
        edges = route.attrib["edges"].split()
        if len(edges) > 1:
            first = edges[0]
            turns[edges[1]].append(route)
    if len(turns) < 2:
        return 0
    widths = {dest: len(lanes.get((first, dest), ())) for dest in turns}
    if not min(widths.values()):
        return 0
    masses = {dest: sum(float(route.attrib["probability"]) for route in found) for dest, found in turns.items()}
    total = sum(masses.values())
    if max(masses.values()) < DOMINANT_SHARE * total:
        return 0
    for dest, found in turns.items():
        scale = FITTED_WEIGHT + LANE_WEIGHT * widths[dest] / sum(widths.values()) * total / masses[dest]
        for route in found:
            route.set("probability", f'{float(route.attrib["probability"]) * scale:.10g}')
    return 1


def plan_passages(root: ET.Element, net_file: Path, *, policy: str | None,
                  vehicle_type: dict[str, float] | None = None,
                  onward: dict[str, Counter[tuple[str, ...]]] | None = None) -> dict[str, Any]:
    """Adjust a new calibrator tree in memory: routes and first turns by ``policy``, vehicles by ``vehicle_type``.

    ``policy`` None leaves the routes as fitted. ``vehicle_type`` holds ``length``, ``minGap`` and ``sigma`` of an
    evidence-based car (``twin_vehicle_type``); None keeps SUMO's default car. A counted edge whose every route
    would be left out keeps its routes and is named in ``fallback_distributions``.
    """
    if policy is not None and policy not in POLICIES:
        raise ValueError(f"unknown passage policy: {policy}")
    lanes, reversals, lengths = _network(net_file)
    counted = {cal.attrib["edge"] for cal in root.findall("calibrator")}
    excluded = splits = 0
    fallback = []
    screen = None
    loading = {}
    if policy is not None:
        for distribution in root.findall("routeDistribution"):
            rejected = []
            for route in distribution:
                edges = route.attrib["edges"].split()
                if edges[-1] in counted or any(pair in reversals for pair in zip(edges, edges[1:])):
                    rejected.append(route)
            if len(rejected) == len(distribution):
                fallback.append(distribution.attrib["id"])
            else:
                for route in rejected:
                    distribution.remove(route)
                excluded += len(rejected)
        if policy == "paced":
            from .twin_loading import limit_shared_turns, restore_alternatives, signal_lanes

            signals = signal_lanes(net_file)
            loading["bypasses"] = restore_alternatives(root, onward or {}, lengths, signals, reversals, limit=60)
        if policy in {"screened", "paced"}:
            from .twin_turn_conflicts import screen_turns

            screen = screen_turns(root, net_file)
            excluded += screen["excluded_routes"]
        for distribution in root.findall("routeDistribution"):
            splits += _balance(distribution, lanes)
        if policy == "paced":
            loading["shared_turns"] = limit_shared_turns(root, lengths, signals)

    if vehicle_type:
        root.insert(0, ET.Element("vType", id=VEHICLE_TYPE_ID,
                                  **{key: f"{value:g}" for key, value in sorted(vehicle_type.items())}))
    car_length = float((vehicle_type or {}).get("length", DEFAULT_LENGTH_M))
    for cal in root.findall("calibrator"):
        # The front is just short of one car length, so the back starts upstream even of a loop at the very
        # start of the lane (SUMO's default start has the back 0.1 m inside the lane).
        front = min(car_length - 0.1, max(0.0, lengths[cal.attrib["edge"]] - 0.1))
        for flow in cal.findall("flow"):
            flow.set("departPos", f"{front:g}")
            if vehicle_type:
                flow.set("type", VEHICLE_TYPE_ID)

    routes = root.findall("routeDistribution/route")
    support = {edge for route in routes for edge in route.attrib["edges"].split()} & lengths.keys()
    return {**loading, "policy": policy, "vehicle_type": dict(vehicle_type) if vehicle_type else None,
            "lane_weight": LANE_WEIGHT, "dominant_share": DOMINANT_SHARE, "turn_screen": screen,
            "excluded_routes": excluded, "balanced_splits": splits, "fallback_distributions": fallback,
            "routes_onward": len(routes), "edges_on_route": len(support), "network_edges": len(lengths),
            "edge_share_on_route": len(support) / len(lengths) if lengths else None}
