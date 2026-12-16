"""Signal programs from observed signal-group states, lane by lane.

Some cities publish what every signal group showed, second by second. Together with a movement table that names the
signal group of every lane movement (``lane_movements``), such states become SUMO programs without any phase of
the built network: the program of a junction is one state line per interval between two switches of any of its
groups, for the whole observed window, as recorded.

A junction takes part only when every signal-controlled car connection of it finds its signal group: its approach
edges have the observed number of car lanes, each connection matches a movement of its lane, the group has
states, no two links that block each other in the junction as built are ever green together, and no two
straight-on streams that cross are green together for more than two seconds (the check is this module's own, against
the junction's foes: SUMO loads such a program without a warning). A connection whose lane has movements of one group only takes that group. The other junctions keep the
programs they have. Green becomes ``G`` where the link need not yield to another link that is green at the same
time, else ``g``, from the right-of-way of the junction as built. Links no car uses stay red.

With ``by_movement`` an approach whose lane count differs from the observed one still takes part when its
connections find their group by the road they lead into: every connection into an exit road takes the one group the
observed lanes of that approach have for that exit. Which lane holds which movement is then the network's, so a
turn with a phase of its own on some lanes only is left out (two groups for one exit), and the report marks the
junction ``by_movement``.

A state table has one row per switch: ``intersection``, ``signal_group``, ``time_s`` (seconds from the start of the
window, the clock of the count table) and ``state`` (``r`` red, ``u`` red-amber, ``G`` green, ``y`` amber,
``o`` flashing amber, ``O`` dark: a signal that rests dark and stops traffic on demand; dark counts as green in
the shares of the report). Nothing is invented: before the first row of a group and after its last one the
junction is not replayed for that time but holds the first or last state, and the report says how long.
"""
from __future__ import annotations

import bisect
import csv
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any

from .artifact_io import write_json_atomic
from .candidate_contracts import file_sha256
from .lane_movements import bind_lanes, exit_edge, lanes_across, read_movements

STATES = frozenset("ruGyoO")
STATE_FIELDS = ["intersection", "signal_group", "time_s", "state"]
PROGRAM_ID = "observed"
CROSSING_GREEN_S = 2.0
Group = tuple[str, str]


def read_states(path: Path) -> dict[Group, list[tuple[float, str]]]:
    """Switches per signal group in time order; a row that repeats the state before it is dropped."""
    groups: dict[Group, list[tuple[float, str]]] = defaultdict(list)
    with Path(path).open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [name for name in STATE_FIELDS if name not in (reader.fieldnames or ())]
        if missing:
            raise ValueError("state table lacks the columns " + ", ".join(missing))
        for row in reader:
            if row["state"] not in STATES:
                raise ValueError(f"state {row['state']!r} is none of r, u, G, y, o, O")
            groups[(row["intersection"], row["signal_group"])].append((float(row["time_s"]), row["state"]))
    result = {}
    for key, events in groups.items():
        events.sort(key=lambda event: event[0])
        kept = [events[0]]
        for event in events[1:]:
            if event[1] != kept[-1][1]:
                kept.append(event)
        result[key] = kept
    return result


def link_groups(net: Any, movements: list[dict[str, Any]], *, by_movement: bool = False,
                ) -> tuple[dict[str, dict[int, Group]], dict[str, str], set[str]]:
    """The signal group of every controlled car link, per signal controller, and why a controller has no full set.

    Returns ``groups[controller][link index]`` for the controllers whose car links all found a group, a reason for
    every other controller that controls a car link, and the controllers that needed ``by_movement``: there an
    approach whose lane count differs from the observed one gives every connection into an exit road the one group
    its observed lanes have for that exit (or the one group the whole approach has).
    """
    bound, place, of_lane, _seen = bind_lanes(net, movements)
    groups: dict[str, dict[int, Group]] = defaultdict(dict)
    reasons: dict[str, str] = {}
    loose: set[str] = set()
    for edge in net.getEdges():
        car_lanes = [lane.getIndex() for lane in edge.getLanes() if lane.allows("passenger")]
        links = [(connection, other) for other, connections in edge.getOutgoing().items() if other.allows("passenger")
                 for connection in connections if connection.getFromLane().allows("passenger") and connection.getTLSID()]
        if not links:
            continue
        lanes = bound.get(edge.getID(), set())
        problem = ""
        if not lanes:
            problem = "an_approach_without_observed_lanes"
        elif len({intersection for intersection, _lane in lanes}) != 1:
            problem = "an_approach_with_lanes_of_several_intersections"
        counts_differ = not problem and len(lanes) != len(car_lanes)
        if counts_differ and not by_movement:
            problem = "an_approach_with_another_lane_count"
        by_lane: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        by_exit: dict[str, set[str]] = defaultdict(set)
        intersection = next(iter(lanes))[0] if lanes else ""
        if not problem:
            for position, key in enumerate(lanes_across(edge, lanes, place)):
                for row in of_lane.get(key, ()):
                    target = exit_edge(net, edge, row)
                    if row.get("signal_group"):
                        by_exit[target.getID() if target is not None else ""].add(row["signal_group"])
                        if target is not None and not counts_differ:
                            by_lane[car_lanes[position]][target.getID()].add(row["signal_group"])
        for connection, other in links:
            controller = connection.getTLSID()
            if problem:
                reasons.setdefault(controller, problem)
                continue
            if counts_differ:
                named = by_exit.get(other.getID(), set())
                if len(named) != 1:  # no movement into this edge: the approach's only group, if it has just one
                    named = {group for found in by_exit.values() for group in found}
                loose.add(controller)
            else:
                of_this_lane = by_lane.get(connection.getFromLane().getIndex(), {})
                named = of_this_lane.get(other.getID(), set())
                if len(named) != 1:  # no movement into this edge: the lane's only group, if it has just one
                    named = {group for found in of_this_lane.values() for group in found}
            if len(named) != 1:
                reasons.setdefault(controller, "a_connection_without_one_signal_group")
                continue
            groups[controller][connection.getTLLinkIndex()] = (intersection, next(iter(named)))
    return {controller: links for controller, links in groups.items() if controller not in reasons}, reasons, loose - set(reasons)


def _right_of_way(net: Any) -> tuple[dict[tuple[str, int], set[int]], dict[str, set[tuple[int, int]]]]:
    """Per controller and link index, the link indices of the same junction it must yield to; and per controller the
    pairs of straight-on links that cross each other."""
    yields: dict[tuple[str, int], set[int]] = defaultdict(set)
    crossing: dict[str, set[tuple[int, int]]] = defaultdict(set)
    for node in net.getNodes():
        responses = getattr(node, "_prohibits", {})
        links: dict[int, tuple[str, int, str]] = {}
        for edge in node.getIncoming():
            for connections in edge.getOutgoing().values():
                for connection in connections:
                    if connection.getTLSID():
                        links[connection.getJunctionIndex()] = (connection.getTLSID(), connection.getTLLinkIndex(),
                                                                connection.getDirection())
        for index, (controller, link, direction) in links.items():
            for other, bit in enumerate(reversed(responses.get(index, ""))):
                if bit == "1" and other in links and links[other][0] == controller:
                    yields[(controller, link)].add(links[other][1])
            for other, (other_controller, other_link, other_direction) in links.items():
                if index < other and controller == other_controller and direction == other_direction == "s" and node.areFoes(index, other):
                    crossing[controller].add((min(link, other_link), max(link, other_link)))
    return yields, crossing


def _longest_common_green(first: list[tuple[float, str]], second: list[tuple[float, str]], begin: float, end: float) -> float:
    times = sorted({begin, end, *[time for events in (first, second) for time, _state in events if begin < time < end]})
    longest = run = 0.0
    for start, stop in zip(times, times[1:]):
        run = run + stop - start if _state_at(first, start) == "G" == _state_at(second, start) else 0.0
        longest = max(longest, run)
    return longest


def _state_at(events: list[tuple[float, str]], time_s: float) -> str:
    position = bisect.bisect_right(events, (time_s, "~")) - 1
    return events[max(position, 0)][1]


def _green_share(events: list[tuple[float, str]], begin: float, end: float) -> float:
    green, times = 0.0, [begin, *[time for time, _state in events if begin < time < end], end]
    for first, second in zip(times, times[1:]):
        if _state_at(events, first) in "GO":  # a dark signal stops nobody
            green += second - first
    return green / (end - begin)


def observed_programs(*, net_file: Path, movements_csv: Path, states_csv: Path, output_dir: Path, begin: float = 0.0,
                      end: float = 86400.0, by_movement: bool = False) -> dict[str, Any]:
    """Write ``observed-signals.add.xml`` with the recorded program of every junction whose car links all find
    their signal group, and ``observed-signals.json`` with what was replayed and what the built programs gave.

    The file is for ``supply.signal_program_file`` of a twin run on the same network, with
    ``supply.unserved_phases: keep``: an observed phase that is red for every car is a pedestrian phase, not a
    left-over. ``no_effect`` when no junction qualifies.
    """
    import sumolib

    net_file, output_dir = Path(net_file).resolve(strict=True), Path(output_dir).resolve()
    target, report_file = output_dir / "observed-signals.add.xml", output_dir / "observed-signals.json"
    if target.exists() or report_file.exists():
        raise ValueError("output_dir already holds observed signal programs")
    if not end > begin:
        raise ValueError("end must lie after begin")
    states = read_states(Path(states_csv))
    movements = read_movements(Path(movements_csv))
    net = sumolib.net.readNet(str(net_file), withInternal=False, withPrograms=True)
    groups, reasons, loose = link_groups(net, movements, by_movement=by_movement)
    yields, crossing = _right_of_way(net)
    root = ET.Element("additional")
    junctions: list[dict[str, Any]] = []
    for controller in sorted(groups):
        links = groups[controller]
        missing = sorted({"|".join(group) for group in links.values() if group not in states})
        if missing:
            reasons[controller] = "a_signal_group_without_states"
            continue
        tls = net.getTLS(controller)
        # As many states as the program the network has for this controller: it may control links no car uses.
        built_phases = [phase for program in tls.getPrograms().values() for phase in program.getPhases()]
        size = max(max(links) + 1, max((connection[2] for connection in tls.getConnections()), default=0) + 1,
                   max((len(phase.state) for phase in built_phases), default=0))
        used = sorted(set(links.values()))
        switches = sorted({begin, *[time for group in used for time, _state in states[group] if begin < time < end]})
        # Two links that each must yield to the other cannot both be green: then a lane found the wrong group, or
        # the junction as built is not the one the groups were made for. Such a controller keeps its program.
        mutual = [(link, other) for link in links for other in yields.get((controller, link), ()) if other in links
                  and link < other and link in yields.get((controller, other), ()) and links[link] != links[other]]
        if any(_state_at(states[links[link]], time) == "G" == _state_at(states[links[other]], time)
               for time in switches for link, other in mutual):
            reasons[controller] = "observed_greens_of_links_that_block_each_other"
            continue
        # Nor are two straight-on streams that cross ever green together for longer than the time stamps are coarse:
        # SUMO would let one of them yield and load the program without a word.
        if any(links[link] != links[other] and _longest_common_green(states[links[link]], states[links[other]], begin, end) > CROSSING_GREEN_S
               for link, other in crossing.get(controller, ()) if link in links and other in links):
            reasons[controller] = "observed_greens_of_straight_streams_that_cross"
            continue
        logic = ET.SubElement(root, "tlLogic", id=controller, type="static", programID=PROGRAM_ID, offset="0")
        phases = 0
        for first, second in zip(switches, [*switches[1:], end]):
            now = {group: _state_at(states[group], first) for group in used}
            line = ["r"] * size
            for link, group in links.items():
                state = now[group]
                if state == "G" and any(now.get(links.get(other, ("", "")), "") == "G" for other in yields.get((controller, link), ())):
                    state = "g"
                line[link] = state
            text = "".join(line)
            if phases and logic[-1].get("state") == text:
                logic[-1].set("duration", f"{float(logic[-1].get('duration', '0')) + second - first:g}")
            else:
                ET.SubElement(logic, "phase", duration=f"{second - first:g}", state=text)
                phases += 1
        built = _built_green_shares(tls)
        shares = []
        for link, group in sorted(links.items()):
            observed = _green_share(states[group], begin, end)
            shares.append({"link": link, "signal_group": "|".join(group), "observed_green_share": round(observed, 3),
                           "built_green_share": None if built.get(link) is None else round(built[link], 3)})
        known = [abs(row["observed_green_share"] - row["built_green_share"]) for row in shares if row["built_green_share"] is not None]
        first_state = min(states[group][0][0] for group in used)
        last_state = max(states[group][-1][0] for group in used)
        junctions.append({"controller": controller, "intersection": used[0][0], "car_links": len(links), "signal_groups": len(used),
                          "matched": "by_movement" if controller in loose else "by_lane",
                          "phases": phases, "first_switch_s": first_state, "last_switch_s": last_state,
                          "mean_green_share_difference_to_built": round(sum(known) / len(known), 3) if known else None,
                          "links": shares})
    counts: dict[str, int] = defaultdict(int)
    for reason in reasons.values():
        counts[reason] += 1
    report: dict[str, Any] = {
        "schema": "astra.observed-signals/v1", "net_file": str(net_file), "net_sha256": file_sha256(net_file),
        "movements_csv": str(Path(movements_csv).resolve()), "states_csv": str(Path(states_csv).resolve()),
        "begin": begin, "end": end, "controllers_replayed": len(junctions),
        "controllers_left_with_their_programs": dict(sorted(counts.items())),
        "car_links_replayed": sum(row["car_links"] for row in junctions),
        "controllers_replayed_by_movement": sum(row["matched"] == "by_movement" for row in junctions),
        "report_file": str(report_file)}
    output_dir.mkdir(parents=True, exist_ok=True)
    if not junctions:
        report.update(status="no_effect", reason="no_controller_finds_a_signal_group_for_every_car_link")
        write_json_atomic(report_file, {**report, "controllers": [], "left": reasons})
        return report
    tree = ET.ElementTree(root)
    ET.indent(tree, space="    ")
    tree.write(target, encoding="utf-8", xml_declaration=True)
    differences = sorted(row["mean_green_share_difference_to_built"] for row in junctions
                         if row["mean_green_share_difference_to_built"] is not None)
    report.update(status="measured", signal_program_file=str(target), signal_program_sha256=file_sha256(target),
                  median_green_share_difference_to_built=differences[len(differences) // 2] if differences else None)
    write_json_atomic(report_file, {**report, "controllers": junctions, "left": dict(sorted(reasons.items()))})
    return report


def _built_green_shares(tls: Any) -> dict[int, float]:
    """Green share of every link in the program the network has for a controller, as written."""
    programs = tls.getPrograms()
    if not programs:
        return {}
    phases = next(iter(programs.values())).getPhases()
    cycle = sum(phase.duration for phase in phases)
    if cycle <= 0:
        return {}
    shares: dict[int, float] = defaultdict(float)
    for phase in phases:
        for link, state in enumerate(phase.state):
            shares[link] += phase.duration / cycle if state in "GgO" else 0.0
    return dict(shares)
