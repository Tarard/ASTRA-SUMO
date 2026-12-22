"""Signal programs from observed signal-group states, lane by lane.

Some cities publish what every signal group showed, second by second. Together with a movement table that names the
signal group of every lane movement (``lane_movements``), such states become SUMO programs without any phase of
the built network: the program of a junction is one state line per interval between two switches of any of its
groups, for the whole observed window, as recorded.

An intersection the network builds as several signal nodes with short roads between them has stop lines only at
its outer approaches. A controlled edge between the nodes, fed only from approaches of that one intersection within
60 m, has no signal in the city: its links are open the whole time and give way by the right-of-way of the junction
as built. So every node of such an intersection runs the one recorded program.

A junction takes part only when every signal-controlled car connection of it finds its signal group: its approach
edges have the observed number of car lanes, each connection matches a movement of its lane, the group has
states, no two links that block each other in the junction as built are ever green together, and no two
straight-on streams that cross are green together for more than two seconds (the check is this module's own, against
the junction's foes: SUMO loads such a program without a warning). A connection whose lane has movements of one group only takes that group. The other junctions keep the
programs they have. Green becomes ``G`` where the link need not yield to another link that is green at the same
time, else ``g``, from the right-of-way of the junction as built. Links no car uses stay red.

A state table has one row per switch: ``intersection``, ``signal_group``, ``time_s`` (seconds from the start of the
window, the clock of the count table) and ``state`` (``r`` red, ``u`` red-amber, ``G`` green, ``y`` amber,
``o`` flashing amber, ``O`` dark: a signal that rests dark and stops traffic on demand; dark counts as green in
the shares of the report). Nothing is invented: before the first row of a group and after its last one the
junction is not replayed for that time but holds the first or last state, and the report says how long.
"""
from __future__ import annotations

import bisect
import csv
import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from .artifact_io import write_json_atomic
from .candidate_contracts import file_sha256
from .lane_movements import bind_lanes, exit_edge, lanes_across, read_movements

STATES = frozenset("ruGyoO")
STATE_FIELDS = ["intersection", "signal_group", "time_s", "state"]
PROGRAM_ID = "observed"
CROSSING_GREEN_S = 2.0
# Two streams that must not be green together and are so in at most this share of their greens: the binding is right and
# the record has a fault there. Hamburg's intersection 70 on 8 Dec 2026: 7 of 1,005 greens, five of them in one stretch
# of 14 minutes. Such seconds are replayed as amber on both.
RECORD_FAULT_SHARE = 0.01
# A group that shows no green for longer than this is not replayed there: nobody called it that day, or the record has a
# gap. A simulated vehicle would stand at it until SUMO teleports it (300 s). The built program runs in its place.
LONG_RED_S = 300.0
CLEAR_S = 3.0
Group = tuple[str, str]
# A controlled edge without a stop line of its own that is fed, within this distance, only from approaches of one
# observed intersection lies inside that intersection: the city signals it at the outer stop lines. Hamburg's
# intersection 937 is built as five signal nodes around an elevated railway; the roads between them are 3 to 10 m.
INSIDE_M = 60.0
INSIDE = "inside the intersection"


def read_states(path: Path) -> dict[Group, list[tuple[float, str]]]:
    """Switches per signal group in time order; a row that repeats the state before it is dropped."""
    groups: dict[Group, list[tuple[float, str]]] = defaultdict(list)
    valid_states = STATES
    to_float = float
    isfinite = math.isfinite
    with Path(path).open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None) or []
        missing = [name for name in STATE_FIELDS if name not in header]
        if missing:
            raise ValueError("state table lacks the columns " + ", ".join(missing))
        # Match csv.DictReader's last-column precedence when duplicate column names exist.
        col_index = {name: idx for idx, name in enumerate(header)}
        i_inter = col_index["intersection"]
        i_group = col_index["signal_group"]
        i_time = col_index["time_s"]
        i_state = col_index["state"]
        min_len = max(i_inter, i_group, i_time, i_state) + 1
        for row in reader:
            if not row:
                continue
            if len(row) < min_len:
                if i_state < len(row) and row[i_state] not in valid_states:
                    raise ValueError(f"state {row[i_state]!r} is none of r, u, G, y, o, O")
                raise ValueError(f"state table row has {len(row)} columns, expected at least {min_len}")
            state = row[i_state]
            if state not in valid_states:
                raise ValueError(f"state {state!r} is none of r, u, G, y, o, O")
            time_s = to_float(row[i_time])
            if not isfinite(time_s):
                raise ValueError(f"time_s must be finite, got {row[i_time]!r}")
            groups[(row[i_inter], row[i_group])].append((time_s, state))
    result = {}
    for key, events in groups.items():
        events.sort(key=lambda event: event[0])
        kept = [events[0]]
        last_state = events[0][1]
        for event in events[1:]:
            if event[1] != last_state:
                kept.append(event)
                last_state = event[1]
        result[key] = kept
    return result


def _inside(net: Any, edge: Any, bound: dict[str, set[tuple[str, str]]]) -> str:
    """The intersection an edge lies inside, or "": every way back from the edge meets, within ``INSIDE_M``, an
    approach bound to observed lanes of that one intersection, and no way back leaves that distance unbound."""
    found: set[str] = set()
    seen = {edge.getID()}
    stack = [(edge, 0.0)]
    while stack:
        current, behind = stack.pop()
        feeders = [other for other in current.getFromNode().getIncoming() if other.allows("passenger")]
        if not feeders:
            return ""  # the network begins here: traffic enters that no stop line released
        for other in feeders:
            if other.getID() in seen:
                continue
            seen.add(other.getID())
            lanes = bound.get(other.getID())
            if lanes:
                found.update(intersection for intersection, _lane in lanes)
            elif behind + other.getLength() > INSIDE_M:
                return ""
            else:
                stack.append((other, behind + other.getLength()))
    return next(iter(found)) if len(found) == 1 else ""


def link_groups(net: Any, movements: list[dict[str, Any]]) -> tuple[dict[str, dict[int, Group]], dict[str, str]]:
    """The signal group of every controlled car link, per signal controller, and why a controller has no full set.

    Returns ``groups[controller][link index]`` for the controllers whose car links all found a group, and a reason
    for every other controller that controls a car link. A link of an edge inside an observed intersection
    (``_inside``) takes the group ``INSIDE`` of that intersection: no signal of its own.
    """
    bound, place, of_lane, _seen = bind_lanes(net, movements)
    groups: dict[str, dict[int, Group]] = defaultdict(dict)
    reasons: dict[str, str] = {}
    for edge in net.getEdges():
        car_lanes = [lane.getIndex() for lane in edge.getLanes() if lane.allows("passenger")]
        links = [(connection, other) for other, connections in edge.getOutgoing().items() if other.allows("passenger")
                 for connection in connections if connection.getFromLane().allows("passenger") and connection.getTLSID()]
        if not links:
            continue
        lanes = bound.get(edge.getID(), set())
        problem = ""
        if not lanes:
            within = _inside(net, edge, bound)
            if within:
                for connection, _other in links:
                    if connection.getTLLinkIndex() >= 0:
                        groups[connection.getTLSID()][connection.getTLLinkIndex()] = (within, INSIDE)
                    else:
                        reasons.setdefault(connection.getTLSID(), "a_connection_without_one_signal_group")
                continue
            problem = "an_approach_without_observed_lanes"
        elif len({intersection for intersection, _lane in lanes}) != 1 or len(lanes) != len(car_lanes):
            problem = "an_approach_with_another_lane_count"
        by_lane: dict[int, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        intersection = next(iter(lanes))[0] if lanes else ""
        if not problem:
            for position, key in enumerate(lanes_across(edge, lanes, place)):
                for row in of_lane.get(key, ()):
                    target = exit_edge(net, edge, row)
                    # A movement that leaves the intersection further on than this junction (a stop line with the
                    # rest of the intersection behind it) still names the group of its lane.
                    if row.get("signal_group"):
                        by_lane[car_lanes[position]]["" if target is None else target.getID()].add(row["signal_group"])
        for connection, other in links:
            controller = connection.getTLSID()
            if problem:
                reasons.setdefault(controller, problem)
                continue
            of_this_lane = by_lane.get(connection.getFromLane().getIndex(), {})
            named = of_this_lane.get(other.getID(), set())
            if len(named) != 1:  # no movement into this edge: the lane's only group, if it has just one
                named = {group for found in of_this_lane.values() for group in found}
            if len(named) != 1:
                reasons.setdefault(controller, "a_connection_without_one_signal_group")
                continue
            link_index = connection.getTLLinkIndex()
            if link_index < 0:
                reasons.setdefault(controller, "a_connection_without_one_signal_group")
                continue
            group = (intersection, next(iter(named)))
            if groups[controller].setdefault(link_index, group) != group:
                # Two lanes on one link index would both show the signal of one of them.
                reasons.setdefault(controller, "lanes_of_two_signal_groups_on_one_signal_index")
    return {controller: links for controller, links in groups.items() if controller not in reasons}, reasons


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


def _greens(events: list[tuple[float, str]], begin: float, end: float, shown: str = "G") -> list[tuple[float, float]]:
    """The stretches between ``begin`` and ``end`` in which a group shows green (or one of the states ``shown``)."""
    found: list[tuple[float, float]] = []
    for (time, state), following in zip(events, [*(time for time, _state in events[1:]), end]):
        first, last = max(time, begin), min(following, end)
        if state in shown and last > first:
            if found and found[-1][1] == first:
                found[-1] = (found[-1][0], last)
            else:
                found.append((first, last))
    return found


def _common_greens(first: list[tuple[float, float]], second: list[tuple[float, float]], longer_than: float) -> list[tuple[float, float]]:
    """The stretches longer than ``longer_than`` in which both show green."""
    found, i, j = [], 0, 0
    while i < len(first) and j < len(second):
        start, stop = max(first[i][0], second[j][0]), min(first[i][1], second[j][1])
        if stop - start > longer_than:
            found.append((start, stop))
        if first[i][1] <= second[j][1]:
            i += 1
        else:
            j += 1
    return found


def _long_reds(greens: Iterable[list[tuple[float, float]]], begin: float, end: float) -> list[tuple[float, float]]:
    """The stretches in which any of the groups shows no green for longer than ``LONG_RED_S``, merged."""
    reds = []
    for rows in greens:
        for stop, start in zip([begin, *(row[1] for row in rows)], [*(row[0] for row in rows), end]):
            if start - stop > LONG_RED_S:
                reds.append((stop, start))
    merged: list[tuple[float, float]] = []
    for start, stop in sorted(reds):
        if merged and start <= merged[-1][1] + LONG_RED_S:
            merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
        else:
            merged.append((start, stop))
    return merged


def _with_built_program(phases: list[tuple[float, float, str]], windows: list[tuple[float, float]],
                        built: list[tuple[float, str]], size: int) -> list[tuple[float, float, str]]:
    """The recorded phases with the built program, cycle after cycle, in the windows. A window begins with amber for
    what was green and ends with amber for what the built program has green, so no stream is cut off."""
    result: list[tuple[float, float, str]] = []

    def amber(state: str) -> str:
        return "".join("y" if signal in "Gg" else signal for signal in state)

    for start, stop, state in phases:  # outside the windows
        for first, last in windows:
            if first < stop and last > start:
                if start < first:
                    result.append((start, first, state))
                start = max(start, last)
        if start < stop:
            result.append((start, stop, state))
    for first, last in windows:
        before = next((state for start, stop, state in phases if start < first <= stop), "r" * size)
        now = min(first + CLEAR_S, last)
        result.append((first, now, amber(before)))
        number = 0
        while now < last - CLEAR_S:
            duration, state = built[number % len(built)]
            until = min(now + duration, last - CLEAR_S)
            result.append((now, until, state))
            now, number = until, number + 1
        if now < last:
            result.append((now, last, amber(result[-1][2])))
    return sorted(result)


def _state_at(events: list[tuple[float, str]], time_s: float) -> str:
    position = bisect.bisect_right(events, (time_s, "~")) - 1
    return events[max(position, 0)][1]


def _green_share(events: list[tuple[float, str]], begin: float, end: float) -> float:
    i = max(bisect.bisect_right(events, (begin, "~")) - 1, 0)
    n = len(events)
    t = begin
    green = 0.0
    while t < end:
        while i + 1 < n and events[i + 1][0] <= t:
            i += 1
        next_t = events[i + 1][0] if i + 1 < n and events[i + 1][0] < end else end
        if events[i][1] in "GO":  # a dark signal stops nobody
            green += next_t - t
        t = next_t
    return green / (end - begin)


def observed_programs(*, net_file: Path, movements_csv: Path, states_csv: Path, output_dir: Path, begin: float = 0.0,
                      end: float = 86400.0) -> dict[str, Any]:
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
    groups, reasons = link_groups(net, movements)
    yields, crossing = _right_of_way(net)
    root = ET.Element("additional")
    junctions: list[dict[str, Any]] = []
    for controller in sorted(groups):
        links = groups[controller]
        # An edge inside the intersection has no signal: its links are open the whole time and give way as the
        # junction was built, like the links of an unsignalised junction between the stop lines.
        inside = {link for link, group in links.items() if group[1] == INSIDE}
        for group in {links[link] for link in inside}:
            states.setdefault(group, [(begin, "G")])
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
        # Two links that each must yield to the other cannot both be green: then a lane found the wrong group, or
        # the junction as built is not the one the groups were made for. Such a controller keeps its program.
        mutual = [(link, other) for link in links for other in yields.get((controller, link), ()) if other in links
                  and link < other and link in yields.get((controller, other), ()) and links[link] != links[other]
                  and link not in inside and other not in inside]
        greens = {group: _greens(states[group], begin, end) for group in used}
        faults: dict[Group, list[tuple[float, float]]] = defaultdict(list)

        def contradicted(pairs: Iterable[tuple[int, int]], longer_than: float) -> bool:
            """Whether two groups are green together too often to be a fault of the record; the few times go to ``faults``."""
            for one, two in sorted({tuple(sorted((links[link], links[other]))) for link, other in pairs}):
                common = _common_greens(greens[one], greens[two], longer_than)
                if len(common) > RECORD_FAULT_SHARE * min(len(greens[one]), len(greens[two])):
                    return True
                for group in (one, two):
                    faults[group] += common
            return False

        if contradicted(mutual, 0.0):
            reasons[controller] = "observed_greens_of_links_that_block_each_other"
            continue
        # Nor are two straight-on streams that cross ever green together for longer than the time stamps are coarse:
        # SUMO would let one of them yield and load the program without a word.
        if contradicted([(link, other) for link, other in crossing.get(controller, ())
                         if link in links and other in links and links[link] != links[other]
                         and link not in inside and other not in inside], CROSSING_GREEN_S):
            reasons[controller] = "observed_greens_of_straight_streams_that_cross"
            continue
        faults = {group: sorted(set(rows)) for group, rows in faults.items() if rows}
        switches = sorted({begin, *[time for group in used for time, _state in states[group] if begin < time < end],
                           *[time for rows in faults.values() for row in rows for time in row if begin < time < end]})
        logic = ET.SubElement(root, "tlLogic", id=controller, type="static", programID=PROGRAM_ID, offset="0")
        group_events = [states[group] for group in used]
        group_index = {group: idx for idx, group in enumerate(used)}
        ptrs = [max(bisect.bisect_right(ev, (begin, "~")) - 1, 0) for ev in group_events]
        lengths = [len(ev) for ev in group_events]
        link_spec = [
            (
                link,
                group_index[group],
                tuple(group_index[links[other]] for other in yields.get((controller, link), ()) if other in links),
            )
            for link, group in links.items()
        ]
        recorded: list[tuple[float, float, str]] = []
        for first, second in zip(switches, [*switches[1:], end]):
            for gi, ev in enumerate(group_events):
                p = ptrs[gi]
                n = lengths[gi]
                while p + 1 < n and ev[p + 1][0] <= first:
                    p += 1
                ptrs[gi] = p
            now_states = [ev[p][1] for ev, p in zip(group_events, ptrs)]
            for group, rows in faults.items():
                if any(start <= first < stop for start, stop in rows):
                    now_states[group_index[group]] = "y"
            line = ["r"] * size
            for link, gi, foe_gis in link_spec:
                state = now_states[gi]
                if state == "G" and foe_gis and any(now_states[fgi] == "G" for fgi in foe_gis):
                    state = "g"
                line[link] = state
            text = "".join(line)
            recorded.append((first, second, text))
        windows = _long_reds((_greens(states[group], begin, end, "GOoy") for group in used if group[1] != INSIDE), begin, end)  # dark stops nobody
        plan = [(float(phase.duration), phase.state) for phase in built_phases if float(phase.duration) > 0]
        if windows and plan and all(len(state) == size for _duration, state in plan):
            recorded = _with_built_program(recorded, windows, plan, size)
        else:
            windows = []
        merged: list[list[Any]] = []
        for first, second, text in recorded:
            if merged and merged[-1][1] == text:
                merged[-1][0] += second - first
            else:
                merged.append([second - first, text])
        for duration, text in merged:
            ET.SubElement(logic, "phase", duration=f"{duration:.12g}", state=text)
        phases = len(merged)
        built = _built_green_shares(tls)
        shares = []
        for link, group in sorted(links.items()):
            observed = _green_share(states[group], begin, end)
            shares.append({"link": link, "signal_group": "|".join(group), "observed_green_share": round(observed, 3),
                           "built_green_share": None if built.get(link) is None else round(built[link], 3)})
        known = [abs(row["observed_green_share"] - row["built_green_share"]) for row in shares if row["built_green_share"] is not None]
        observed_groups = [group for group in used if group[1] != INSIDE]
        first_state = min((states[group][0][0] for group in observed_groups), default=None)
        last_state = max((states[group][-1][0] for group in observed_groups), default=None)
        junctions.append({"controller": controller, "intersection": used[0][0], "car_links": len(links),
                          "signal_groups": len(observed_groups), "links_inside_the_intersection": len(inside),
                          "phases": phases, "seconds_on_the_built_program": round(sum(stop - start for start, stop in windows)),
                          "seconds_of_contradicting_greens_shown_amber": round(sum(
                              stop - start for start, stop in {row for rows in faults.values() for row in rows}), 1),
                          "first_switch_s": first_state, "last_switch_s": last_state,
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
        "car_links_inside_an_intersection": sum(row["links_inside_the_intersection"] for row in junctions),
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
