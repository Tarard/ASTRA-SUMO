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

A ratio as written above ``AUDIT_TRIGGER_RATIO`` is no error by itself: near capacity a wrong counter, a lost lane or
an assumed green decide whether the place holds. ``places_to_audit`` names these places for a look before the run.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from .car_turns import car_connections, car_may_turn

# Vehicles one lane discharges per hour of green.
SATURATION_FLOW_PER_LANE_H = 1800.0
# Counted flow over the room of the next signal from which a place is looked at before the run. Usual practice calls an
# approach near its capacity from here on.
AUDIT_TRIGGER_RATIO = 0.85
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
        for connection in car_connections(edge):
            # A light that is open in every stage (the crossings of a junction in a network for cars) limits nobody: the
            # next one on the way does.
            if connection.getTLSID() and green_shares(programs.get(connection.getTLSID(), []), {connection.getTLLinkIndex()})[0] < 1.0:
                lane_id = connection.getFromLane().getID()
                lanes_at.setdefault(edge.getID(), {}).setdefault(lane_id, set()).add(connection.getTLLinkIndex())
                controller_of[edge.getID()] = connection.getTLSID()
    rows = []
    for detector_id, edge_id in sorted(edge_of_detector.items()):
        flow = peak_flow_per_hour.get(detector_id)
        if not flow:
            continue
        edge, steps = net.getEdge(edge_id), 0
        while edge.getID() not in lanes_at and steps < MAX_EDGES_DOWNSTREAM:
            following = {connection.getTo() for connection in car_connections(edge)}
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
            "audit_trigger_ratio": AUDIT_TRIGGER_RATIO,
            "places_to_audit": [{key: row[key] for key in ("detector_id", "detector_edge", "signal_edge", "controller", "ratio_as_written")}
                                for row in sorted(rows, key=lambda row: -ratio(row, "ratio_as_written"))
                                if ratio(row, "ratio_as_written") > AUDIT_TRIGGER_RATIO],
            "approaches": rows}


def _car_lanes(edge: Any) -> list[int]:
    return [lane.getIndex() for lane in edge.getLanes() if lane.allows("passenger")]


def _reached(edge: Any, lanes: set[int], following: Any) -> set[int]:
    """The car lanes of ``following`` that connections from ``lanes`` of ``edge`` lead into."""
    return {connection.getToLane().getIndex() for connection in edge.getOutgoing().get(following, ())
            if connection.getFromLane().getIndex() in lanes and car_may_turn(connection)}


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
    onward: dict[str, Counter[str]] = {edge_id: Counter() for edge_id in counted_edges}
    share: dict[str, Counter[str]] = {edge_id: Counter() for edge_id in counted_edges}
    for edges in driven:
        for index, edge_id in enumerate(edges):
            if edge_id in onward:
                onward[edge_id][edges[index:]] += 1  # type: ignore[index]
    rows: list[dict[str, Any]] = []
    checked = 0
    for edge_id in sorted(counted_edges):
        routes = onward[edge_id]
        total = sum(routes.values())
        if not total or not net.hasEdge(edge_id):
            continue
        checked += 1
        counts = share[edge_id]
        for route, vehicles in routes.items():
            for step in set(route):  # a route that comes back over an edge counts its vehicles there once
                counts[step] += vehicles
        path, length = [net.getEdge(edge_id)], 0.0
        while length < reach_m:
            following = [other for other in path[-1].getOutgoing() if share[edge_id][other.getID()] and other not in path]
            if not following:
                break
            path.append(max(following, key=lambda other: (share[edge_id][other.getID()], other.getID())))
            length += path[-1].getLength()
        start = 0
        while start < len(path) - 1:
            end = start + 1
            while end < len(path) - 1 and path[end].getLength() < change_m:
                end += 1
            chain = path[start:end + 1]
            lanes, fewest, after = set(_car_lanes(chain[0])), None, None
            for edge, following in zip(chain, chain[1:]):
                lanes = _reached(edge, lanes, following)
                if fewest is None or len(lanes) < fewest:
                    fewest, after = len(lanes), edge
            road = min(len(_car_lanes(edge)) for edge in chain)
            if fewest is not None and fewest < road and len(chain) > 2:
                part = share[edge_id][chain[-1].getID()] / total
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
