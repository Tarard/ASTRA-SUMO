"""Bind frozen Hamburg primary-signal identities to an aerial SUMO candidate."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any



def allocate_stage_green_seconds(
    stages: Sequence[str],
    *,
    link_flows: Mapping[int, float],
    cycle_seconds: int,
    transition_seconds: Sequence[int],
    minimum_green_seconds: int = 5,
) -> list[int]:
    """Allocate one fixed cycle by each stage's largest controlled-link flow."""
    if not stages or len(stages) != len(transition_seconds):
        raise ValueError("stages and transition_seconds must be non-empty and aligned")
    available = cycle_seconds - sum(transition_seconds)
    minimum_total = minimum_green_seconds * len(stages)
    if available < minimum_total:
        raise ValueError("cycle is too short for transitions and minimum green times")
    weights = [
        max((float(link_flows.get(index, 0.0)) for index, value in enumerate(state) if value == "G"), default=0.0)
        for state in stages
    ]
    if not any(weights):
        weights = [1.0] * len(stages)
    extra = available - minimum_total
    total_weight = sum(weights)
    raw = [extra * weight / total_weight for weight in weights]
    additions = [math.floor(value) for value in raw]
    remainder = extra - sum(additions)
    order = sorted(range(len(stages)), key=lambda index: (raw[index] - additions[index], weights[index], -index), reverse=True)
    for index in order[:remainder]:
        additions[index] += 1
    return [minimum_green_seconds + value for value in additions]


def build_protected_signal_stages(
    bindings: Sequence[Mapping[str, Any]],
    *,
    conflict_pairs: set[tuple[int, int]],
    link_count: int,
) -> list[str]:
    """Build deterministic protected-only stages from exact signal groups."""
    if link_count <= 0:
        raise ValueError("link_count must be positive")
    conflicts = {tuple(sorted(pair)) for pair in conflict_pairs}
    groups: dict[str, set[int]] = {}
    for row in bindings:
        if row.get("status") != "active" or not row.get("official_signal_group"):
            continue
        index = int(row["sumo_link_index"])
        if index < 0 or index >= link_count:
            raise ValueError("signal binding link index is outside the TLS state")
        groups.setdefault(str(row["official_signal_group"]), set()).add(index)
    if not groups:
        raise ValueError("no exact official signal groups are available")
    for name, links in groups.items():
        if any(tuple(sorted((a, b))) in conflicts for a in links for b in links if a < b):
            raise ValueError(f"official signal group {name} contains conflicting links")
    stages: list[set[str]] = []
    for name in sorted(groups):
        for stage in stages:
            if all(
                tuple(sorted((a, b))) not in conflicts
                for other in stage
                for a in groups[name]
                for b in groups[other]
            ):
                stage.add(name)
                break
        else:
            stages.append({name})
    result = []
    for stage in stages:
        state = ["r"] * link_count
        for name in stage:
            for index in groups[name]:
                state[index] = "G"
        result.append("".join(state))
    return result


def _tls_link_flows(
    root: ET.Element,
    route_file: Path,
    tls_ids: Sequence[str],
) -> dict[str, dict[int, float]]:
    pairs: dict[tuple[str, str], list[tuple[str, int]]] = {}
    selected = set(tls_ids)
    for connection in root.findall("connection"):
        tls_id = connection.get("tl", "")
        if tls_id in selected and connection.get("linkIndex") is not None:
            pairs.setdefault((connection.get("from", ""), connection.get("to", "")), []).append(
                (tls_id, int(connection.get("linkIndex", "-1")))
            )
    result: dict[str, dict[int, float]] = {tls_id: {} for tls_id in tls_ids}
    for vehicle in ET.parse(Path(route_file).resolve(strict=True)).getroot().findall("vehicle"):
        route = vehicle.find("route")
        if route is None:
            continue
        edges = route.get("edges", "").split()
        for first, second in zip(edges, edges[1:]):
            matches = pairs.get((first, second), [])
            by_tls: dict[str, set[int]] = {}
            for tls_id, link_index in matches:
                by_tls.setdefault(tls_id, set()).add(link_index)
            for tls_id, links in by_tls.items():
                share = 1.0 / len(links)
                for link_index in links:
                    result[tls_id][link_index] = result[tls_id].get(link_index, 0.0) + share
    return result
