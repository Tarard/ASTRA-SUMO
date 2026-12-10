"""Measure a SUMO network for experiments A and B.

Everything here is a construction measurement (sanity check). None of it shows that a network matches the field.

- size: passenger edges, passenger lane-km, junctions, signalised junctions, traffic-light controllers
- connectivity: share of passenger edges (count and length) in the largest strongly connected component of the
  passenger edge graph (edges are nodes, passenger lane connections are arcs)
- fingerprint: SHA-256 of the canonical content (edges and lanes, connections, traffic-light programs), separately
  per part, so that two runs can be compared without caring about attribute order or float noise in shapes
- od: for one seeded set of point pairs inside the bbox (identical for every network of an area), the share of
  points within reach of a passenger edge and the share of pairs connected in the passenger graph
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any

PASSENGER = "passenger"


def _lane_allows(lane: ET.Element, vclass: str = PASSENGER) -> bool:
    allow = lane.get("allow")
    if allow is not None:
        classes = allow.split()
        return vclass in classes or "all" in classes
    disallow = lane.get("disallow")
    if disallow is not None:
        classes = disallow.split()
        return vclass not in classes and "all" not in classes
    return True


def _round(value: str | None, digits: int = 2) -> str:
    if value is None:
        return ""
    try:
        return f"{float(value):.{digits}f}"
    except ValueError:
        return value


def read_net(path: Path) -> dict[str, Any]:
    edges: dict[str, dict[str, Any]] = {}
    connections: list[tuple[str, ...]] = []
    tl_programs: dict[str, list[tuple[str, ...]]] = defaultdict(list)
    junction_types: dict[str, str] = {}
    for _, elem in ET.iterparse(path, events=("end",)):
        tag = elem.tag
        if tag == "edge":
            if elem.get("function") == "internal":
                elem.clear()
                continue
            lanes = elem.findall("lane")
            edges[elem.get("id")] = {
                "from": elem.get("from"),
                "to": elem.get("to"),
                "type": elem.get("type", ""),
                "lanes": [
                    {
                        "index": lane.get("index"),
                        "allow": lane.get("allow", ""),
                        "disallow": lane.get("disallow", ""),
                        "speed": _round(lane.get("speed")),
                        "length": float(lane.get("length", "0")),
                        "passenger": _lane_allows(lane),
                    }
                    for lane in lanes
                ],
            }
            elem.clear()
        elif tag == "connection":
            source = elem.get("from", "")
            if not source.startswith(":"):
                connections.append(
                    (
                        source,
                        elem.get("to", ""),
                        elem.get("fromLane", ""),
                        elem.get("toLane", ""),
                        elem.get("tl", ""),
                        elem.get("linkIndex", ""),
                        elem.get("dir", ""),
                        elem.get("state", ""),
                    )
                )
            elem.clear()
        elif tag == "tlLogic":
            phases = tuple(f"{p.get('duration')}:{p.get('state')}" for p in elem.findall("phase"))
            tl_programs[elem.get("id")].append((elem.get("programID", ""), elem.get("type", ""), *phases))
            elem.clear()
        elif tag == "junction":
            if not elem.get("id", "").startswith(":"):
                junction_types[elem.get("id")] = elem.get("type", "")
            elem.clear()
    return {"edges": edges, "connections": connections, "tl_programs": dict(tl_programs), "junctions": junction_types}


def _digest(items: list[str]) -> str:
    digest = hashlib.sha256()
    for item in sorted(items):
        digest.update(item.encode())
        digest.update(b"\n")
    return digest.hexdigest()


def fingerprint(net: dict[str, Any]) -> dict[str, str]:
    edge_items = []
    for edge_id, edge in net["edges"].items():
        lanes = ";".join(f"{ln['index']}|{ln['allow']}|{ln['disallow']}|{ln['speed']}" for ln in edge["lanes"])
        edge_items.append(f"{edge_id}|{edge['from']}|{edge['to']}|{edge['type']}|{lanes}")
    connection_items = ["|".join(c) for c in net["connections"]]
    tl_items = [f"{tl}|{program}" for tl, programs in net["tl_programs"].items() for program in programs]
    junction_items = [f"{j}|{t}" for j, t in net["junctions"].items()]
    parts = {
        "edges": _digest(edge_items),
        "connections": _digest(connection_items),
        "tls": _digest(tl_items),
        "junctions": _digest(junction_items),
    }
    parts["all"] = _digest([f"{k}:{v}" for k, v in parts.items()])
    return parts


def passenger_graph(net: dict[str, Any]) -> dict[str, set[str]]:
    lane_ok = {
        (edge_id, lane["index"]): lane["passenger"] for edge_id, edge in net["edges"].items() for lane in edge["lanes"]
    }
    graph: dict[str, set[str]] = {
        edge_id: set() for edge_id, edge in net["edges"].items() if any(ln["passenger"] for ln in edge["lanes"])
    }
    for source, target, from_lane, to_lane, *_ in net["connections"]:
        if source in graph and target in graph and lane_ok.get((source, from_lane)) and lane_ok.get((target, to_lane)):
            graph[source].add(target)
    return graph


def strongly_connected_components(graph: dict[str, set[str]]) -> list[list[str]]:
    """Iterative Tarjan."""
    index_of: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[list[str]] = []
    counter = 0
    for root in graph:
        if root in index_of:
            continue
        work = [(root, iter(graph[root]))]
        index_of[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index_of:
                    index_of[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(graph[child])))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index_of[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index_of[node]:
                component = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                components.append(component)
    return components


def _edge_length(edge: dict[str, Any]) -> float:
    return max((lane["length"] for lane in edge["lanes"]), default=0.0)


def od_points(bbox: str, count: int, seed: int, margin: float = 0.1) -> list[tuple[float, float, float, float]]:
    """Seeded origin-destination point pairs (lon, lat, lon, lat) inside the bbox, away from its border."""
    west, south, east, north = (float(v) for v in bbox.split(","))
    dx, dy = (east - west) * margin, (north - south) * margin
    rng = random.Random(seed)

    def point() -> tuple[float, float]:
        return rng.uniform(west + dx, east - dx), rng.uniform(south + dy, north - dy)

    return [(*point(), *point()) for _ in range(count)]


# OD points snap only to these road types, so that a network that also imports service roads or parking aisles
# is not penalised for snapping points onto them (both methods keep the netconvert ``highway.*`` edge types).
OD_EDGE_TYPES = frozenset(
    f"highway.{kind}"
    for kind in ("trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
                 "trunk_link", "primary_link", "secondary_link", "tertiary_link")
)


def snap_pairs(
    net_path: Path, net: dict[str, Any], graph: dict[str, set[str]], pairs, radius: float
) -> list[tuple[str | None, str | None]]:
    """Map each point of each pair to the nearest passenger edge of an OD road type within ``radius`` metres."""
    import sumolib  # imported here so the rest of the module runs without SUMO

    sumo_net = sumolib.net.readNet(str(net_path))
    eligible = {e for e in graph if net["edges"][e]["type"] in OD_EDGE_TYPES}
    cache: dict[tuple[float, float], str | None] = {}

    def nearest(lon: float, lat: float) -> str | None:
        key = (lon, lat)
        if key not in cache:
            x, y = sumo_net.convertLonLat2XY(lon, lat)
            candidates = [
                (distance, edge.getID())
                for edge, distance in sumo_net.getNeighboringEdges(x, y, r=radius)
                if edge.getID() in eligible
            ]
            cache[key] = min(candidates)[1] if candidates else None
        return cache[key]

    return [(nearest(lon1, lat1), nearest(lon2, lat2)) for lon1, lat1, lon2, lat2 in pairs]


def od_reachability(graph: dict[str, set[str]], snapped: list[tuple[str | None, str | None]], radius: float):
    reach_cache: dict[str, set[str]] = {}

    def reachable(origin: str) -> set[str]:
        if origin not in reach_cache:
            seen = {origin}
            frontier = [origin]
            while frontier:
                node = frontier.pop()
                for child in graph[node]:
                    if child not in seen:
                        seen.add(child)
                        frontier.append(child)
            reach_cache[origin] = seen
        return reach_cache[origin]

    mapped = [(o, d) for o, d in snapped if o is not None and d is not None and o != d]
    connected = sum(1 for o, d in mapped if d in reachable(o))
    total = len(snapped)
    return {
        "od_pairs": total,
        "od_mapped_pairs": len(mapped),
        "od_connected_pairs": connected,
        "od_mapped_share": len(mapped) / total if total else math.nan,
        "od_connected_share": connected / total if total else math.nan,
        "od_connected_share_of_mapped": connected / len(mapped) if mapped else math.nan,
        "od_snap_radius_m": radius,
    }


def measure(net_path: Path, bbox: str | None = None, od_count: int = 1000, od_seed: int = 42, radius: float = 50.0):
    net = read_net(net_path)
    graph = passenger_graph(net)
    components = strongly_connected_components(graph) if graph else []
    largest = max(components, key=len) if components else []
    lengths = {edge_id: _edge_length(net["edges"][edge_id]) for edge_id in graph}
    total_length = sum(lengths.values())
    lane_km = sum(
        lane["length"] for edge in net["edges"].values() for lane in edge["lanes"] if lane["passenger"]
    ) / 1000.0
    result: dict[str, Any] = {
        "net_file": str(net_path),
        "net_sha256": hashlib.sha256(net_path.read_bytes()).hexdigest(),
        "edges": len(net["edges"]),
        "passenger_edges": len(graph),
        "passenger_lane_km": round(lane_km, 3),
        "passenger_edge_km": round(total_length / 1000.0, 3),
        "junctions": len(net["junctions"]),
        "signalised_junctions": sum(1 for t in net["junctions"].values() if t.startswith("traffic_light")),
        "tls_controllers": len(net["tl_programs"]),
        "connections": len(net["connections"]),
        "scc_count": len(components),
        "largest_scc_edge_share": len(largest) / len(graph) if graph else math.nan,
        "largest_scc_length_share": sum(lengths[e] for e in largest) / total_length if total_length else math.nan,
        "fingerprint": fingerprint(net),
    }
    if bbox:
        snapped = snap_pairs(net_path, net, graph, od_points(bbox, od_count, od_seed), radius)
        result.update(od_reachability(graph, snapped, radius))
        result["_snapped_pairs"] = snapped
    return result


def tls_difference(path_a: Path, path_b: Path) -> dict[str, int]:
    """Traffic-light controllers and connections that differ between two networks of the same inputs."""
    a, b = read_net(path_a), read_net(path_b)
    ids_a, ids_b = set(a["tl_programs"]), set(b["tl_programs"])
    changed = sum(1 for tl in ids_a & ids_b if sorted(a["tl_programs"][tl]) != sorted(b["tl_programs"][tl]))
    conn_a, conn_b = set(a["connections"]), set(b["connections"])
    return {
        "tls_only_in_a": len(ids_a - ids_b),
        "tls_only_in_b": len(ids_b - ids_a),
        "tls_program_changed": changed,
        "connections_only_in_a": len(conn_a - conn_b),
        "connections_only_in_b": len(conn_b - conn_a),
    }


if __name__ == "__main__":
    bbox_arg = sys.argv[2] if len(sys.argv) > 2 else None
    print(json.dumps(measure(Path(sys.argv[1]), bbox_arg), indent=2))
