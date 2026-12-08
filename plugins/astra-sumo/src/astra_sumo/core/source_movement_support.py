"""Source lane-path evidence for supplementary movements after junction joins."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import heapq
import math
from collections import defaultdict, deque
from collections.abc import Sequence
from typing import Any

from .connection_mode_audit import _MOTORIZED_MODES
from .internal_ownership import resolve_internal_ownership

Pair = tuple[str, int, str, int]


def _modes(element: ET.Element) -> set[str]:
    from .osm_access import _permission_set
    return _permission_set(element.attrib) & _MOTORIZED_MODES


def _index(root: ET.Element) -> dict[str, Any]:
    edges, lanes, keys = {}, {}, {}
    counts: dict[str, int] = {}
    for edge in root.findall("edge"):
        edge_id = edge.attrib["id"]
        if edge_id in edges:
            raise ValueError("Network contains a duplicate edge id")
        edges[edge_id] = edge
        counts[edge_id] = len(edge.findall("lane"))
        for ordinal, lane in enumerate(edge.findall("lane")):
            lane_id = lane.attrib["id"]
            # Match SUMO and Connection Mode audit: lane order is authoritative.
            key = (edge_id, ordinal)
            if lane_id in lanes or key in keys:
                raise ValueError("Network contains a duplicate lane identity")
            lanes[lane_id] = (edge_id, lane, _modes(lane))
            keys[key] = lane_id
    outgoing: dict[str, list[tuple[str, ET.Element]]] = defaultdict(list)
    incoming: dict[str, set[str]] = defaultdict(set)
    movements = []
    for connection in root.findall("connection"):
        pair = _pair((connection.get("from"), connection.get("fromLane"), connection.get("to"), connection.get("toLane")))
        if (pair[0], pair[1]) not in keys or (pair[2], pair[3]) not in keys:
            raise ValueError("Connection references an unknown lane")
        source = keys[pair[:2]]
        target = keys[pair[2:]]
        via = connection.get("via", "")
        if via and via not in lanes:
            raise ValueError("Connection references an unknown internal lane")
        outgoing[source].append((via or target, connection))
        incoming[via or target].add(source)
        if not _internal(edges[pair[0]]):
            movements.append((pair, source, target, connection))
    ownership = resolve_internal_ownership(root)
    return {"edges": edges, "lanes": lanes, "keys": keys, "counts": counts, "outgoing": outgoing, "incoming": incoming, "movements": movements, "owners": ownership["lane"], "ownership": ownership}


def _internal(edge: ET.Element) -> bool:
    return edge.get("function") in {"internal", "crossing", "walkingarea"} or edge.attrib["id"].startswith(":")


def _pair(value: Sequence[Any]) -> Pair:
    if len(value) != 4 or not value[0] or not value[2]:
        raise ValueError("A movement requires two edge ids and two lane indices")
    result = (str(value[0]), int(value[1]), str(value[2]), int(value[3]))
    if result[1] < 0 or result[3] < 0:
        raise ValueError("Lane indices must be nonnegative")
    return result


def _candidate_modes(index, source, target, connection):
    modes = index["lanes"][source][2] & index["lanes"][target][2] & _modes(connection)
    path, visited = [source], set()
    current = connection.get("via") or target
    while current != target:
        if current in visited or not _internal(index["edges"][index["lanes"][current][0]]):
            return set(), []
        visited.add(current)
        path.append(current)
        modes &= index["lanes"][current][2]
        choices = index["outgoing"].get(current, [])
        if len(choices) != 1:
            return set(), []
        current, continuation = choices[0]
        if index["keys"].get((continuation.get("to"), int(continuation.get("toLane", "-1")))) != target:
            return set(), []
        modes &= _modes(continuation)
    return modes, [*path, target]


def _source_paths(index, start, target, members, modes):
    paths: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for mode in sorted(modes & index["lanes"][start][2]):
        queue = deque([(start, (start,))])
        seen = {start}
        while queue:
            current, path = queue.popleft()
            if current == target:
                paths[path].append(mode)
                break
            for nxt, connection in index["outgoing"].get(current, []):
                edge_id, _, allowed = index["lanes"][nxt]
                edge = index["edges"][edge_id]
                interior = (index["owners"].get(nxt) in members if _internal(edge) else edge.get("from") in members and edge.get("to") in members)
                if (nxt == target or interior) and nxt not in seen and mode in allowed and mode in _modes(connection):
                    seen.add(nxt)
                    queue.append((nxt, (*path, nxt)))
    return [{"lane_ids": list(path), "vehicle_classes": classes} for path, classes in sorted(paths.items())]


def _interior_lane_change(index, source, target, members, mode, *, observed=False):
    if source not in index["lanes"] or target not in index["lanes"]:
        return None
    edge_id, lane, allowed = index["lanes"][source]
    target_edge, other, target_allowed = index["lanes"][target]
    edge = index["edges"][edge_id]
    inside = (observed and index["owners"].get(source) in members and index["owners"].get(target) in members
              if _internal(edge) else edge.get("from") in members and edge.get("to") in members)
    if target_edge != edge_id or not inside or mode not in allowed & target_allowed:
        return None
    if _internal(edge):
        # SUMO 1.27.1 MSLaneChanger excludes sibling lanes and unequal lengths.
        # Admit only unique predecessors; ambiguous native choices stay review.
        predecessors = [index["incoming"].get(lane_id, set()) for lane_id in (source, target)]
        if (any(len(values) != 1 for values in predecessors) or predecessors[0] == predecessors[1]
                or float(lane.get("length", "nan")) != float(other.get("length", "nan"))):
            return None
    lane_ids = [row.get("id") for row in edge.findall("lane")]
    delta = lane_ids.index(target) - lane_ids.index(source)
    if abs(delta) != 1:
        return None
    attribute = "changeLeft" if delta == 1 else "changeRight"
    permission = lane.get(attribute)
    if permission is not None and mode not in permission.split() and "all" not in permission.split():
        return None
    shapes = [[tuple(map(float, point.split(",")[:2])) for point in row.get("shape", "").split()] for row in (lane, other)]
    if any(len(shape) < 2 for shape in shapes):
        return None
    vectors = [(shape[-1][0] - shape[0][0], shape[-1][1] - shape[0][1]) for shape in shapes]
    if any(not math.isfinite(value) for vector in vectors for value in vector) or sum(a * b for a, b in zip(*vectors)) <= 0:
        return None
    return {"from_lane": source, "to_lane": target, "edge_id": edge_id, "direction": delta,
            "edge_length_m": float(lane.get("length", "0")),
            "permission_attribute": attribute, "permission_value": permission}


def _source_lane_change_path(index, start, target, members, mode):
    """Propose a path with the fewest interior lane changes, not a run proof."""
    if start not in index["lanes"] or target not in index["lanes"] or mode not in index["lanes"][start][2]:
        return None
    queue = [(0, 0, start, [start], [])]
    visited = set()
    while queue:
        changes, steps, current, path, events = heapq.heappop(queue)
        if current in visited:
            continue
        visited.add(current)
        if current == target:
            return {"lane_ids": path, "lane_changes": events}
        choices = []
        for nxt, connection in index["outgoing"].get(current, []):
            edge_id, _, allowed = index["lanes"][nxt]
            edge = index["edges"][edge_id]
            interior = index["owners"].get(nxt) in members if _internal(edge) else edge.get("from") in members and edge.get("to") in members
            if (nxt == target or interior) and mode in allowed and mode in _modes(connection):
                choices.append((nxt, None))
        edge = index["edges"][index["lanes"][current][0]]
        for lane in edge.findall("lane"):
            event = _interior_lane_change(index, current, lane.get("id"), members, mode)
            if event:
                choices.append((lane.get("id"), event))
        for nxt, event in choices:
            if nxt not in visited:
                heapq.heappush(queue, (changes + int(event is not None), steps + 1, nxt, [*path, nxt], [*events, event] if event else events))
    return None
