"""Whether the signals of a network can pass the flows its detectors counted.

Checked before any demand is fitted, because no demand can put more vehicles through a signal than its green lets
pass: capacity first, then route choice. For every counted edge the next signalised edge downstream is found (the
edge itself, or the straightest continuation up to a few edges on), and the highest counted hourly flow is set
against lanes x saturation flow x green share. A fixed-time program gives one green share. An actuated program can
stretch a green to ``maxDur`` while the other greens shrink to ``minDur``, so it gives a range: the share as
written and the largest it can reach.

A ratio above 1 at the largest share means the counted flow cannot pass that approach in the simulation, whatever
the routes are. The signal times are netconvert's, not observed ones; a real junction that carries the flow has a
different program or more lanes than the network.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

# Vehicles one lane discharges per hour of green.
SATURATION_FLOW_PER_LANE_H = 1800.0
MAX_EDGES_DOWNSTREAM = 6
# An edge at least this long lets a vehicle change lane; on a chain of shorter edges it keeps the lane it has.
LANE_CHANGE_M = 50.0
ROUTE_REACH_M = 800.0


def _programs(net_file: Path) -> dict[str, list[dict[str, Any]]]:
    programs: dict[str, list[dict[str, Any]]] = {}
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "tlLogic":
            programs.setdefault(element.get("id", ""), [
                {"state": phase.get("state", ""), "duration": float(phase.get("duration", "0")),
                 "min": float(phase.get("minDur", phase.get("duration", "0"))),
                 "max": float(phase.get("maxDur", phase.get("duration", "0")))}
                for phase in element.findall("phase")])
            element.clear()
        elif element.tag in {"edge", "junction"}:
            element.clear()
    return programs


def green_shares(phases: list[dict[str, Any]], links: set[int]) -> tuple[float, float]:
    """The green share of a set of links as the program is written, and the largest an actuated program allows."""
    def green(phase: dict[str, Any]) -> bool:
        state = phase["state"]
        state_len = len(state)
        return any(0 <= index < state_len and state[index] in "Gg" for index in links)

    cycle = sum(phase["duration"] for phase in phases)
    written = sum(phase["duration"] for phase in phases if green(phase)) / cycle if cycle > 0 else 0.0
    own = sum(phase["max"] for phase in phases if green(phase))
    others = sum(phase["min"] for phase in phases if not green(phase))
    return written, (own / (own + others) if own + others > 0 else 0.0)


def signal_capacity_check(net: Any, net_file: Path, peak_flow_per_hour: dict[str, float],
                          edge_of_detector: dict[str, str]) -> dict[str, Any]:
    """Counted peak flow against signal capacity for each detector; ``net`` is the sumolib network of ``net_file``."""
    programs = _programs(net_file)
    lanes_at: dict[str, dict[str, set[int]]] = {}
    controller_of: dict[str, str] = {}
    for edge in net.getEdges(withInternal=False):
        for lane in edge.getLanes():
            if not lane.allows("passenger"):
                continue
            for connection in lane.getOutgoing():
                if connection.getTLSID():
                    lanes_at.setdefault(edge.getID(), {}).setdefault(lane.getID(), set()).add(connection.getTLLinkIndex())
                    controller_of[edge.getID()] = connection.getTLSID()
    rows = []
    for detector_id, edge_id in sorted(edge_of_detector.items()):
        flow = peak_flow_per_hour.get(detector_id)
        if not flow:
            continue
        edge, steps = net.getEdge(edge_id), 0
        while edge.getID() not in lanes_at and steps < MAX_EDGES_DOWNSTREAM:
            following = [other for other in edge.getOutgoing() if other.allows("passenger")]
            if not following:
                break
            # The continuation with the most lanes, then the fastest: the road the counted traffic mostly stays on.
            edge = max(following, key=lambda other: (other.getLaneNumber(), other.getSpeed(), other.getID()))
            steps += 1
        if edge.getID() not in lanes_at:
            continue
        phases = programs.get(controller_of[edge.getID()], [])
        shares = [green_shares(phases, links) for links in lanes_at[edge.getID()].values()]
        written = sum(SATURATION_FLOW_PER_LANE_H * share for share, _largest in shares)
        largest = sum(SATURATION_FLOW_PER_LANE_H * share for _share, share in shares)
        rows.append({"detector_id": detector_id, "detector_edge": edge_id, "signal_edge": edge.getID(),
                     "controller": controller_of[edge.getID()], "signalised_lanes": len(shares),
                     "counted_peak_per_hour": round(flow), "capacity_as_written_per_hour": round(written),
                     "capacity_at_most_per_hour": round(largest),
                     "ratio_as_written": round(flow / written, 2) if written else None,
                     "ratio_at_most": round(flow / largest, 2) if largest else None})
    def ratio(row: dict[str, Any], key: str) -> float:
        # No ratio: the approach never gets green. A ratio that rounds to 0.0 is a small flow, not a missing one.
        return 99.0 if row[key] is None else row[key]

    rows.sort(key=lambda row: -ratio(row, "ratio_at_most"))
    return {"status": "measured" if rows else "no_effect", "saturation_flow_per_lane_h": SATURATION_FLOW_PER_LANE_H,
            "detectors_checked": len(rows),
            "above_capacity_as_written": sum(ratio(row, "ratio_as_written") > 1.0 for row in rows),
            "above_capacity_at_most": sum(ratio(row, "ratio_at_most") > 1.0 for row in rows),
            "approaches": rows}


def _car_lanes(edge: Any) -> list[int]:
    return [lane.getIndex() for lane in edge.getLanes() if lane.allows("passenger")]


def _chain_through_lanes(chain: list[Any]) -> tuple[int, Any]:
    """Compute the exact bottleneck lane count along ``chain`` via forward + backward reachability.

    A lane on ``chain[i]`` is live only if it is reachable from ``chain[0]`` without a lane change
    AND can reach ``chain[-1]`` without a lane change.  Returns ``(fewest_live_lanes, bottleneck_edge)``
    where ``bottleneck_edge`` is the edge whose outgoing junction introduces the drop.
    """
    fwd: list[set[int]] = [set(_car_lanes(chain[0]))]
    hop_links: list[list[tuple[int, int]]] = []
    for edge, following in zip(chain, chain[1:]):
        pairs = [
            (c.getFromLane().getIndex(), c.getToLane().getIndex())
            for c in edge.getOutgoing().get(following, ())
            if c.getFromLane().getIndex() in fwd[-1] and c.getToLane().allows("passenger")
        ]
        hop_links.append(pairs)
        fwd.append({to_idx for _, to_idx in pairs})

    live: list[set[int]] = [set() for _ in chain]
    live[-1] = set(fwd[-1])
    for idx in range(len(chain) - 2, -1, -1):
        target_live = live[idx + 1]
        live[idx] = {from_idx for from_idx, to_idx in hop_links[idx] if to_idx in target_live}

    fewest = min(len(lanes) for lanes in live)
    after = chain[0]
    for idx in range(len(hop_links)):
        if len(fwd[idx + 1]) == fewest:
            after = chain[idx]
            break
    else:
        for idx, pairs in enumerate(hop_links):
            continuing = {from_idx for from_idx, _ in pairs}
            if fwd[idx] - continuing:
                after = chain[idx]
                break
    return fewest, after


def lane_continuity(net: Any, driven: list[tuple[str, ...]], counted_edges: set[str], *,
                    peak_flow_per_hour: dict[str, float] | None = None, reach_m: float = ROUTE_REACH_M,
                    change_m: float = LANE_CHANGE_M) -> dict[str, Any]:
    """Where fewer lanes carry through a chain of short edges than the road has, on the way on from a counted edge.

    A vehicle picks the lane that leads on along its route as far back as it can see, and on edges too short to
    change lane it stays there. Where the connections of a chain of short edges let only one lane through, a road
    of several lanes passes one lane's flow and its queue reaches back to the counted edge, whatever the signals
    do. Nothing in a signal-capacity check shows it.

    For every counted edge the road most of its fitted vehicles take is followed for ``reach_m``. The path is cut
    into chains: from an edge of at least ``change_m`` (or the counted edge) over the shorter edges after it to the
    next long one. A chain is reported when fewer of its first edge's car lanes reach its last edge without a lane
    change than its narrowest edge has car lanes. The node named is the one after which the fewest lanes go on.

    This is a fact about the network, not a verdict: vehicles do change lane on short edges while traffic is light,
    and on one Hamburg network most reported chains passed their flow. It names where to look when a station passes
    less than its count and no signal on its way is short of green: the long chains with much flow per lane that
    carries through first. On that network one such chain, 240 m of short edges with one lane through where the road
    has two, held a station at 53 % and two more behind it; one connection added there took 39 stations from 97.1 %
    to 99.0 %.
    """
    totals: Counter[str] = Counter()
    share: dict[str, Counter[str]] = {edge_id: Counter() for edge_id in counted_edges}
    for edges in driven:
        for index, edge_id in enumerate(edges):
            if edge_id in share:
                totals[edge_id] += 1
                counts = share[edge_id]
                for step in set(edges[index:]):
                    counts[step] += 1
    rows: list[dict[str, Any]] = []
    checked = 0
    for edge_id in sorted(counted_edges):
        total = totals[edge_id]
        if not total or not net.hasEdge(edge_id):
            continue
        checked += 1
        edge_share = share[edge_id]
        path, length = [net.getEdge(edge_id)], 0.0
        while length < reach_m:
            following = [other for other in path[-1].getOutgoing() if edge_share[other.getID()] and other not in path]
            if not following:
                break
            path.append(max(following, key=lambda other: (edge_share[other.getID()], other.getID())))
            length += path[-1].getLength()
        start = 0
        while start < len(path) - 1:
            end = start + 1
            while end < len(path) - 1 and path[end].getLength() < change_m:
                end += 1
            chain = path[start:end + 1]
            fewest, after = _chain_through_lanes(chain)
            road = min(len(_car_lanes(edge)) for edge in chain)
            if fewest < road and len(chain) > 2:
                part = edge_share[chain[-1].getID()] / total
                flow = (peak_flow_per_hour or {}).get(edge_id)
                rows.append({"counted_edge": edge_id, "share_of_its_vehicles": round(part, 2),
                             "counted_peak_per_hour_per_lane_through": None if flow is None else round(flow * part / max(fewest, 1)),
                             "from_edge": chain[0].getID(), "to_edge": chain[-1].getID(),
                             "chain_m": round(sum(edge.getLength() for edge in chain[1:-1]), 1), "edges_in_chain": len(chain),
                             "lanes_of_the_narrowest_edge": road, "lanes_that_carry_through": fewest,
                             "fewest_after_edge": after.getID(), "at_junction": after.getToNode().getID()})
            start = end
    rows.sort(key=lambda row: (-row["chain_m"], row["counted_edge"]))
    return {"status": "measured" if checked else "no_effect", "counted_edges_checked": checked, "reach_m": reach_m,
            "lane_change_needs_m": change_m, "chains_with_fewer_lanes_through": len(rows),
            "junctions": sorted({row["at_junction"] for row in rows}), "chains": rows}
