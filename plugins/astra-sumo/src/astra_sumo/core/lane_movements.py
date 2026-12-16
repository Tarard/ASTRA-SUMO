"""Lane-to-road connections of junction approaches, restated from an observed movement table.

OSM gives a road its number of lanes and sometimes ``turn:lanes``; which lane leads into which road at a junction
is mostly netconvert's guess. Some cities publish it: every lane at a stop line with the movements it serves. A
movement table has one row per movement of one car lane: ``intersection`` and ``lane`` (ids of the source), the
point of the lane at its stop line (``lon``, ``lat``) with the heading of travel there (``heading_deg``), and the
point and heading at which the movement leaves the junction (``exit_lon``, ``exit_lat``, ``exit_heading_deg``).

Observed lanes are bound to the approach edge that ends nearest to them with that heading. Only an approach whose
edge has exactly as many car lanes as were observed is touched: its lanes are the observed lanes in their order
across the road, each connected to the edges its movements leave on. Movements of several lanes into one edge take
that edge's lanes in the same order, from the left for a left turn and from the right otherwise. Where the stated
connections are whole (every car lane leads somewhere, no two lanes share a target lane) and lead other lanes into
other edges than the network does, the car connections of the edge are replaced. An approach with another number
of lanes is listed and left as it is: widening edges to the observed number without the geometry of the added
lanes made a Hamburg network worse (passed share of a day's counts 91.2 % to 90.5 %, collisions doubled).

The input network is never changed: netconvert writes a candidate from it and the connection patch, and the report
lists every connection that differs outside the restated approaches.
"""
from __future__ import annotations

import csv
import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any

from .artifact_io import write_json_atomic
from .candidate_contracts import file_sha256

STOP_LINE_M = 30.0
HEADING_DEG = 30.0
EXIT_M = 60.0
EXIT_HEADING_DEG = 45.0
REQUIRED = ("intersection", "lane", "lon", "lat", "heading_deg", "exit_lon", "exit_lat", "exit_heading_deg")

Connection = tuple[int, str, int]


def _heading(first: tuple[float, float], second: tuple[float, float]) -> float:
    return math.degrees(math.atan2(second[0] - first[0], second[1] - first[1])) % 360.0


def _apart(first: float, second: float) -> float:
    return abs((first - second + 180.0) % 360.0 - 180.0)


def read_movements(path: Path) -> list[dict[str, Any]]:
    """Rows of a movement table; a row without the exit of its movement still names its lane."""
    rows = []
    with Path(path).open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [name for name in REQUIRED if name not in (reader.fieldnames or ())]
        if missing:
            raise ValueError("movement table lacks the columns " + ", ".join(missing))
        for row in reader:
            item: dict[str, Any] = {"intersection": row["intersection"], "lane": row["lane"], "lon": float(row["lon"]),
                                    "lat": float(row["lat"]), "heading_deg": float(row["heading_deg"])}
            if row["exit_lon"] and row["exit_lat"] and row["exit_heading_deg"]:
                item.update(exit_lon=float(row["exit_lon"]), exit_lat=float(row["exit_lat"]),
                            exit_heading_deg=float(row["exit_heading_deg"]))
            if row.get("signal_group"):
                item["signal_group"] = row["signal_group"]
            rows.append(item)
    return rows


def _car_connections(edge: Any) -> list[Connection]:
    return sorted({(connection.getFromLane().getIndex(), other.getID(), connection.getToLane().getIndex())
                   for other, connections in edge.getOutgoing().items() if other.allows("passenger")
                   for connection in connections if connection.getFromLane().allows("passenger")})


def lanes_across(edge: Any, lanes: set[tuple[str, str]], place: dict[tuple[str, str], tuple[float, float]]) -> list[tuple[str, str]]:
    """Observed lanes of an approach edge from the right edge of the road to the left, as SUMO numbers lanes."""
    end, before = edge.getShape()[-1][:2], edge.getShape()[-2][:2]
    heading = math.radians(_heading(before, end))
    right = (math.cos(heading), -math.sin(heading))
    return sorted(lanes, key=lambda key: -((place[key][0] - end[0]) * right[0] + (place[key][1] - end[1]) * right[1]))


def exit_edge(net: Any, edge: Any, row: dict[str, Any]) -> Any | None:
    """The car edge on which a movement leaves the junction of ``edge``: the nearest start with its heading."""
    point = net.convertLonLat2XY(row["exit_lon"], row["exit_lat"])
    best = None
    for other in edge.getToNode().getOutgoing():
        if not other.allows("passenger") or len(other.getShape()) < 2:
            continue
        start = other.getShape()[0][:2]
        distance = math.dist(start, point)
        if distance <= EXIT_M and _apart(_heading(start, other.getShape()[1][:2]), row["exit_heading_deg"]) <= EXIT_HEADING_DEG and (
                best is None or distance < best[0]):
            best = (distance, other)
    return None if best is None else best[1]


def _stated_connections(net: Any, edge: Any, lanes: set[tuple[str, str]], place: dict[tuple[str, str], tuple[float, float]],
                        movements: dict[tuple[str, str], list[dict[str, Any]]]) -> list[Connection]:
    """(from lane, to edge, to lane) for the car lanes of an edge from the movements of its observed lanes.

    Empty when the movements are not whole on this network: a lane without an exit edge, or two lanes that would
    share a target lane.
    """
    heading = math.radians(_heading(edge.getShape()[-2][:2], edge.getShape()[-1][:2]))
    ordered = lanes_across(edge, lanes, place)
    car_lanes = [lane.getIndex() for lane in edge.getLanes() if lane.allows("passenger")]
    into: dict[str, list[int]] = defaultdict(list)
    for position, key in enumerate(ordered):
        for row in movements.get(key, ()):
            target = exit_edge(net, edge, row)
            if target is not None and position not in into[target.getID()]:
                into[target.getID()].append(position)
    rows: list[Connection] = []
    for target_id, positions in sorted(into.items()):
        target = net.getEdge(target_id)
        target_lanes = [lane.getIndex() for lane in target.getLanes() if lane.allows("passenger")]
        if not target_lanes:
            continue
        turn = (_heading(target.getShape()[0][:2], target.getShape()[1][:2]) - math.degrees(heading) + 180.0) % 360.0 - 180.0
        positions = sorted(positions)
        if turn < -45.0:  # a left turn fills the target from its left lane
            usable = target_lanes[-len(positions):] if len(positions) <= len(target_lanes) else target_lanes
            chosen = dict(zip(reversed(positions), reversed(usable)))
            for position in positions:
                chosen.setdefault(position, target_lanes[0])
        else:
            chosen = {position: target_lanes[min(number, len(target_lanes) - 1)] for number, position in enumerate(positions)}
        rows += [(car_lanes[position], target_id, chosen[position]) for position in positions]
    if {row[0] for row in rows} != set(car_lanes) or len({(row[1], row[2]) for row in rows}) != len(rows):
        return []
    return sorted(rows)


def bind_lanes(net: Any, movements: list[dict[str, Any]]) -> tuple[dict[str, set[tuple[str, str]]], dict[tuple[str, str], tuple[float, float]],
                                                               dict[tuple[str, str], list[dict[str, Any]]], dict[tuple[str, str], str | None]]:
    """Observed lanes by the approach edge that ends nearest to them with their heading.

    Returns the lanes of each edge, the place of each lane in network coordinates, the movements of each lane and
    the edge of each lane (``None`` when no approach edge ends within reach).
    """
    approaches = [edge for edge in net.getEdges() if edge.allows("passenger") and len(edge.getShape()) >= 2 and (
        edge.getToNode().getType().startswith("traffic_light") or len(edge.getToNode().getIncoming()) > 1)]
    ends = [(edge, edge.getShape()[-1][:2], _heading(edge.getShape()[-2][:2], edge.getShape()[-1][:2]))
            for edge in approaches]
    bound: dict[str, set[tuple[str, str]]] = defaultdict(set)
    seen: dict[tuple[str, str], str | None] = {}
    of_lane: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    place: dict[tuple[str, str], tuple[float, float]] = {}
    for row in movements:
        key = (row["intersection"], row["lane"])
        point = net.convertLonLat2XY(row["lon"], row["lat"])
        place[key] = point
        if "exit_lon" in row:
            of_lane[key].append(row)
        if key in seen:
            continue
        best = None
        for edge, end, heading in ends:
            distance = math.dist(end, point)
            if distance <= STOP_LINE_M and _apart(heading, row["heading_deg"]) <= HEADING_DEG and (
                    best is None or distance < best[0]):
                best = (distance, edge.getID())
        seen[key] = None if best is None else best[1]
        if best is not None:
            bound[best[1]].add(key)
    return bound, place, of_lane, seen


def compare_with_movements(net_file: Path, movements: list[dict[str, Any]]) -> dict[str, Any]:
    """Bind the observed lanes to approach edges and say, per approach, how the network differs from them."""
    import sumolib

    net = sumolib.net.readNet(str(net_file), withInternal=False)
    bound, place, of_lane, seen = bind_lanes(net, movements)
    rows: list[dict[str, Any]] = []
    restate: dict[str, dict[str, list[Connection]]] = {}
    for edge_id, lanes in sorted(bound.items()):
        edge = net.getEdge(edge_id)
        car = sum(1 for lane in edge.getLanes() if lane.allows("passenger"))
        intersections = sorted({intersection for intersection, _lane in lanes})
        row = {"edge_id": edge_id, "junction": edge.getToNode().getID(), "intersection": ",".join(intersections),
               "car_lanes": car, "observed_lanes": len(lanes)}
        if len(intersections) != 1:
            row["state"] = "lanes_of_several_intersections"  # the binding is not safe
        elif car != len(lanes):
            row["state"] = "fewer_lanes_than_observed" if car < len(lanes) else "more_lanes_than_observed"
        else:
            stated, have = _stated_connections(net, edge, lanes, place, of_lane), _car_connections(edge)
            if not stated:
                row["state"] = "movements_not_whole_on_the_network"
            elif {(lane, target) for lane, target, _ in stated} == {(lane, target) for lane, target, _ in have}:
                row["state"] = "as_observed"
            else:
                row["state"] = "restated"
                row["removed"] = [list(item) for item in have if item not in stated]
                row["added"] = [list(item) for item in stated if item not in have]
                restate[edge_id] = {"have": have, "stated": stated}
        rows.append(row)
    states: dict[str, int] = defaultdict(int)
    for row in rows:
        states[row["state"]] += 1
    return {"observed_lanes": len(seen), "observed_lanes_without_an_approach_edge": sum(1 for edge in seen.values() if edge is None),
            "approaches": rows, "approach_states": dict(sorted(states.items())), "restate": restate}


def _all_connections(net_file: Path) -> dict[str, set[tuple[str, str, str]]]:
    """Every connection between ordinary edges of a network: from edge to its (from lane, to edge, to lane)."""
    result: dict[str, set[tuple[str, str, str]]] = defaultdict(set)
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "connection" and not element.get("from", "").startswith(":"):
            result[element.get("from", "")].add((element.get("fromLane", ""), element.get("to", ""), element.get("toLane", "")))
        elif element.tag in {"edge", "junction", "tlLogic"}:
            element.clear()
    return result


def _lanes(net_file: Path) -> dict[str, int]:
    lanes: dict[str, int] = {}
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "edge":
            if not element.get("id", "").startswith(":") and element.get("function") != "internal":
                lanes[element.get("id", "")] = len(element.findall("lane"))
            element.clear()
    return lanes


def controllers_without_a_state_for_every_link(net_file: Path) -> list[str]:
    """Signal controllers whose program is shorter than the link indices of their connections.

    netconvert keeps the programs of a network it reads; a connection it adds at such a junction gets a link index
    the kept program has no state for, and SUMO refuses the network.
    """
    links: dict[str, int] = {}
    states: dict[str, int] = {}
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "connection" and element.get("tl"):
            links[element.get("tl", "")] = max(links.get(element.get("tl", ""), -1), int(element.get("linkIndex", "0")))
        elif element.tag == "tlLogic":
            shortest = min((len(phase.get("state", "")) for phase in element.findall("phase")), default=0)
            states[element.get("id", "")] = min(states.get(element.get("id", ""), shortest), shortest)
            element.clear()
        elif element.tag in {"edge", "junction"}:
            element.clear()
    return sorted(controller for controller, highest in links.items() if states.get(controller, 0) <= highest)


def restate_connections(*, net_file: Path, movements_csv: Path, output_dir: Path,
                        timeout_seconds: float = 900.0) -> dict[str, Any]:
    """Write ``network.net.xml`` with the observed connections and ``lane-movements.json`` with what changed.

    ``no_effect`` when no approach differs from its movements (no network is written); ``blocked`` when no observed
    lane binds to the network, or netconvert fails, or the candidate does not hold the stated connections.
    """
    from .command_runner import run_command

    net_file, movements_csv, output_dir = Path(net_file).resolve(strict=True), Path(movements_csv).resolve(strict=True), Path(output_dir).resolve()
    candidate, patch, report_file = output_dir / "network.net.xml", output_dir / "lane-movements.con.xml", output_dir / "lane-movements.json"
    if any(path.exists() for path in (candidate, patch, report_file)):
        raise ValueError("output_dir already holds a lane-movement result")
    if output_dir in {net_file.parent, movements_csv.parent}:
        raise ValueError("write to a directory other than that of the inputs")
    compared = compare_with_movements(net_file, read_movements(movements_csv))
    restate = compared.pop("restate")
    report: dict[str, Any] = {"schema": "astra.lane-movements/v1", "net_file": str(net_file), "net_sha256": file_sha256(net_file),
                              "movements_csv": str(movements_csv), "movements_sha256": file_sha256(movements_csv),
                              "bind_within_m": STOP_LINE_M, "bind_heading_within_deg": HEADING_DEG, **compared,
                              "restated_approaches": len(restate), "report_file": str(report_file)}
    output_dir.mkdir(parents=True, exist_ok=True)

    def finish(status: str, **more: Any) -> dict[str, Any]:
        report.update(status=status, **more)
        write_json_atomic(report_file, report)
        return {key: value for key, value in report.items() if key != "approaches"}

    if not compared["approaches"]:
        return finish("blocked", reason="no_observed_lane_binds_to_an_approach_edge")
    if not restate:
        return finish("no_effect", reason="every_comparable_approach_has_the_observed_connections")
    lines = []
    for edge_id, both in sorted(restate.items()):
        lines += [f'    <delete from="{edge_id}" to="{target}" fromLane="{lane}" toLane="{to_lane}"/>'
                  for lane, target, to_lane in both["have"]]
        lines += [f'    <connection from="{edge_id}" to="{target}" fromLane="{lane}" toLane="{to_lane}"/>'
                  for lane, target, to_lane in both["stated"]]
    patch.write_text("<connections>\n" + "\n".join(lines) + "\n</connections>\n", encoding="utf-8")
    result = run_command(["netconvert", "--sumo-net-file", str(net_file), "--connection-files", str(patch),
                          "--output-file", str(candidate)], cwd=output_dir, timeout_seconds=timeout_seconds)
    if result.status != "pass" or not candidate.is_file():
        return finish("blocked", reason="netconvert_could_not_apply_the_connections", patch_file=str(patch),
                      error=(result.stderr or result.error)[-800:])
    # A restated approach at a signal can have more connections than before. The program netconvert kept for that
    # junction then lacks a state for the new link and SUMO refuses the network, so every program is planned again
    # (netconvert can only do that for all of them); a network whose programs still fit keeps them.
    short = controllers_without_a_state_for_every_link(candidate)
    signals: dict[str, Any] = {"planned_again": bool(short), "controllers_whose_program_lacked_a_state": short}
    if short:
        first = output_dir / "network.kept-programs.net.xml"
        candidate.replace(first)
        again = run_command(["netconvert", "--sumo-net-file", str(first), "--tls.rebuild", "true",
                             "--output-file", str(candidate)], cwd=output_dir, timeout_seconds=timeout_seconds)
        if again.status != "pass" or not candidate.is_file():
            return finish("blocked", reason="netconvert_could_not_plan_the_signal_programs_again", patch_file=str(patch),
                          signal_programs=signals, error=(again.stderr or again.error)[-800:])
        first.unlink()
        left = controllers_without_a_state_for_every_link(candidate)
        if left:
            return finish("blocked", reason="signal_programs_do_not_cover_their_links", patch_file=str(patch),
                          signal_programs={**signals, "still_lacking": left})
    before, after = _all_connections(net_file), _all_connections(candidate)
    import sumolib

    built = sumolib.net.readNet(str(candidate), withInternal=False)
    not_applied = sorted(
        edge_id for edge_id, both in restate.items()
        if not built.hasEdge(edge_id) or {(lane, target) for lane, target, _ in _car_connections(built.getEdge(edge_id))}
        != {(lane, target) for lane, target, _ in both["stated"]})
    outside = [{"edge_id": edge_id, "removed": sorted(map(list, before.get(edge_id, set()) - after.get(edge_id, set()))),
                "added": sorted(map(list, after.get(edge_id, set()) - before.get(edge_id, set())))}
               for edge_id in sorted(set(before) | set(after))
               if edge_id not in restate and before.get(edge_id, set()) != after.get(edge_id, set())]
    lanes_before, lanes_after = _lanes(net_file), _lanes(candidate)
    lane_changes = sorted(edge_id for edge_id in set(lanes_before) | set(lanes_after)
                          if lanes_before.get(edge_id) != lanes_after.get(edge_id))
    more = {"candidate_net_file": str(candidate), "candidate_sha256": file_sha256(candidate), "patch_file": str(patch),
            "signal_programs": signals,
            "connections_changed_outside_the_restated_approaches": outside,
            "edges_with_another_lane_count_or_missing": lane_changes,
            "restated_approaches_without_their_stated_connections": not_applied}
    if not_applied:
        return finish("blocked", reason="candidate_lacks_stated_connections", **more)
    return finish("measured", **more)
