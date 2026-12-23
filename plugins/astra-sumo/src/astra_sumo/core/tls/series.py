"""Put a stop line or crossing on the program of the junction beside it."""
from __future__ import annotations

import math
from collections import defaultdict
from itertools import groupby
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from ..artifact_io import copy_file_atomic
from ..osm_access import _permission_set
from ..split_junctions import _elements
from ..xml_stream import rewrite_indented

_REACH_M = 25.0


def _lane(link: ET.Element, side: str) -> tuple[str, str]:
    return link.get(side), link.get(side + "Lane")


def _index(link: ET.Element) -> int:
    return int(link.get("linkIndex", "-1"))


def _read(source: Path):
    """Use actual controller membership, including SL_ and joinedS_ groups. Count uncontrolled forks too."""
    lanes, nodes, programs = {}, {}, {}
    links, cars, turns = defaultdict(list), defaultdict(list), defaultdict(set)
    entering, leaving = defaultdict(set), defaultdict(set)
    for item in _elements(source):
        key = item.get("id")
        if item.tag == "edge" and not item.get("function"):
            nodes[key] = item.get("to")
            for lane in item.findall("lane"):
                attrs = lane.attrib if {"allow", "disallow"} & lane.attrib.keys() else item.attrib
                if "passenger" in _permission_set(attrs):
                    lanes[key, lane.get("index")] = float(lane.get("length", "0")), float(lane.get("speed", "0"))
        elif item.tag == "tlLogic":
            programs[key] = item if key not in programs else None
        elif item.tag == "connection":
            tl = item.get("tl")
            if tl:
                links[tl].append(item)
            if _lane(item, "from") not in lanes or _lane(item, "to") not in lanes:
                continue
            a, b = item.get("from"), item.get("to")
            # A turn reserved for deliveries still makes this a junction, but cannot release cars.
            turns[nodes[a]].add((a, b, item.get("dir")))
            if tl and "passenger" in _permission_set(item.attrib):
                cars[tl].append(item)
                entering[b].add(tl)
                leaving[a].add(tl)

    def junction(node):
        moves = turns[node]
        roads = {(a, b) for a, b, _ in moves}
        return (len(roads) > 2 or len({a for a, b in roads}) < len(roads)
                or len({b for a, b in roads}) < len(roads) or any(d in ("t", "T") for _, _, d in moves))

    centres = {tl for tl in cars if any(junction(nodes[c.get("from")]) for c in cars[tl])}
    near = {(a, b) for (edge, _), (length, _) in lanes.items() if 0 < length <= _REACH_M
            for a in entering.get(edge, ()) for b in leaving.get(edge, ()) if a != b}
    return lanes, programs, links, cars, centres, near


def _minimum(phase: ET.Element) -> float:
    return float(phase.get("minDur", phase.get("duration")))


def _timeline(logic: ET.Element | None, links: list[ET.Element], *, outer=False) -> list[str] | None:
    """Only netconvert's sequential, whole-second programs. A custom phase order needs its own proof."""
    if logic is None or logic.get("type") not in ("static", "actuated") or not len(logic):
        return None
    width = len(logic[0].get("state", ""))
    if any(not 0 <= _index(c) < width or "linkIndex2" in c.attrib for c in links):
        return None
    seconds = []
    for number, p in enumerate(logic):
        # A pedestrian call can repeat the outer car green. Its replacement serves the crossing
        # on every cycle. Never change the order of the retained controller.
        allowed = {"state", "duration", "minDur", "maxDur"}
        if outer and p.get("next") == f"{number} {(number + 1) % len(logic)}":
            allowed.add("next")
        state = p.get("state", "")
        if (p.tag != "phase" or set(p.keys()) - allowed
                or len(state) != width or set(state) - set("GgYyr")
                or not _minimum(p).is_integer() or _minimum(p) <= 0):
            return None
        seconds.extend([state] * int(_minimum(p)))
    return seconds


def _runs(mask):
    """True runs that start after a false second, including across the cycle boundary."""
    for start, on in enumerate(mask):
        if on and not mask[start - 1]:
            length = 1
            while mask[(start + length) % len(mask)]:
                length += 1
            yield start, length


def _project(main, outer, junction, lanes, car_links, links):
    """Append one signal column per outer index on the shortest possible junction cycle."""
    green = {}
    for c in car_links:
        lane = _lane(c, "to")
        downstream = [q for q in junction if _lane(q, "from") == lane]
        travel = 0
        if not downstream or not 0 < lanes[lane][0] <= _REACH_M:
            lane = _lane(c, "from")
            # A car can change lanes on the exit. Serve every lane for any feeder of that road.
            downstream = [q for q in junction if q.get("to") == lane[0]]
            length, speed = lanes[lane]
            if not downstream or not 0 < length <= _REACH_M or speed <= 0:
                return None, "not_all_streams_reach_junction"
            travel = math.ceil(length / speed)
        # Any reachable turn may release the lane. Requiring all turns at once could starve a shared
        # lane forever. The turn itself is still governed by the unchanged junction signal.
        on = [any(s[_index(q)] in ("GgYy" if travel else "Gg") for q in downstream) for s in main]
        if not any(on):
            return None, "no_green"
        if travel:
            # Even the last car entering on yellow gets the link's free-flow travel time.
            for start, length in list(_runs(on)):
                for t in range(start + length, start + length + travel):
                    on[t % len(on)] = True
        i = _index(c)
        if i in green and green[i] != (on, travel):
            return None, "shared_index_different_streams"
        green[i] = on, travel

    # A cycle lane going along the very same road, already signalled exactly like the cars,
    # crosses none of them. A path across the road must instead fit the separate red interval.
    other = set()
    for c in links:
        if c in car_links:
            continue
        i = _index(c)
        parallel = [q for q in car_links if c.get("dir") == q.get("dir") == "s"
                    and c.get("from") == q.get("from") and c.get("to") == q.get("to")
                    and all(s[i] == s[_index(q)] for s in outer)]
        if parallel:
            adjacent = min(parallel, key=lambda q: (abs(int(q.get("fromLane")) - int(c.get("fromLane"))), _index(q)))
            timing = green[_index(adjacent)]
            if i in green and green[i] != timing:
                return None, "shared_index_different_streams"
            green[i] = timing
        else:
            other.add(i)

    # Only subsets of a car group already served together, retaining any yielding greens.
    if other & green.keys() or not any(all(s[i] in "Gg" for i in green) for s in outer):
        return None, "different_outer_groups"
    columns = {}
    for i, (on, travel) in green.items():
        yellow = max((n for _, n in _runs([s[i] in "yY" for s in outer])), default=0)
        if not yellow and not all(on):
            return None, "missing_yellow"
        go = "g" if any(s[i] == "g" for s in outer) else "G"
        column = [go] * len(main)
        for start, length in _runs([not v for v in on]):
            if length < yellow or (travel and length == yellow):
                if travel:
                    continue  # no time to close and reopen the exit
                return None, "no_room_for_yellow"
            for t in range(length):
                column[(start + t) % len(main)] = "y" if t < yellow else "r"
        columns[i] = column

    if other:
        # Keep the original crossing sequence, including bicycle yellow and all-red clearance on
        # either side. An extension of a junction green can only lengthen these minimum times.
        red = [all(s[i] == "r" for i in green) for s in outer]
        blocks = list(_runs(red))
        if (len(blocks) != 1 or any(not any(s[i] in "Gg" for s in outer)
                                    or any(not r and s[i] != "r" for r, s in zip(red, outer)) for i in other)):
            return None, "no_separate_crossing_group"
        start, need = blocks[0]
        available = [all(col[t] == "r" for col in columns.values()) for t in range(len(main))]
        gap, room = max(_runs(available), key=lambda x: x[1], default=(0, 0))
        if room < need:
            return None, "no_room_for_crossing"
        for i in other:
            columns[i] = ["r"] * len(main)
            for t in range(need):
                columns[i][(gap + t) % len(main)] = outer[(start + t) % len(outer)][i]
    return ["".join(columns[i][t] for i in sorted(columns)) for t in range(len(main))], None


def _append(logic: ET.Element, extra: list[str]) -> bool:
    """Split only at a change of the appended links. Keep the sum of each original phase's
    duration, minDur and maxDur. Put all variable seconds on a part without new yellow."""
    phases, pos = [], 0
    for p in logic:
        size = int(_minimum(p))
        runs = [(s, len(list(group))) for s, group in groupby(extra[pos:pos + size])]
        pos += size
        extend = next((i for i, (s, _) in enumerate(runs) if not set(s) & set("yY")), None)
        if extend is None and "minDur" in p.attrib:
            return False
        if len(runs) == 1:
            phases.append(ET.Element("phase", {**p.attrib, "state": p.get("state") + runs[0][0]}))
            continue
        for i, (s, seconds) in enumerate(runs):
            attrs = {"duration": str(seconds), "state": p.get("state") + s}
            if i == extend:
                for key in ("duration", "minDur", "maxDur"):
                    if key in p.attrib:
                        attrs[key] = f"{float(p.get(key)) - size + seconds:g}"
            phases.append(ET.Element("phase", attrs))
    logic[:] = phases
    return True


def join_series_signals(source: Path, output: Path) -> dict[str, Any]:
    """Write a new network only if at least one pair can share a program."""
    if output.resolve() == source.resolve():
        raise ValueError("series signals need a separate output")
    lanes, programs, links, cars, centres, near = _read(source)
    changed, left, remap, kept = [], [], {}, set()
    # Only a junction supplies the clock. Two isolated crossings keep their own programs.
    # Prefer the junction ahead if a stop line lies between two, then break ties by ID.
    pairs = {tuple(sorted(pair, key=lambda tl: (tl in centres, tl))) for pair in near}
    for a, b in sorted(pairs, key=lambda pair: (pair not in near, pair)):
        row = {"controllers": sorted((a, b)), "directions": int((a, b) in near) + int((b, a) in near)}
        if any(all(c.get("dir") in ("t", "T") for c in cars[tl]) for tl in (a, b)):
            left.append({**row, "reason": "turnaround_only"})
            continue
        if a in centres or b not in centres:
            left.append({**row, "reason": "two_junctions" if a in centres else "two_crossings"})
            continue
        if a in remap:
            left.append({**row, "reason": "already_grouped"})
            continue
        main, outer = _timeline(programs.get(b), links[b]), _timeline(programs.get(a), links[a], outer=True)
        if not main or not outer or (programs[a].get("type") == "actuated" and programs[b].get("type") != "actuated"):
            left.append({**row, "reason": "unsupported_program"})
            continue
        extra, reason = _project(main, outer, cars[b], lanes, cars[a], links[a])
        if reason or not _append(programs[b], extra):
            left.append({**row, "reason": reason or "no_room_for_yellow"})
            continue
        indices = sorted({_index(c) for c in links[a]})
        remap[a] = b, {index: len(main[0]) + i for i, index in enumerate(indices)}
        kept.add(b)
        changed.append({**row, "junction": b, "outer": a, "before": (a, b) in near, "behind": (b, a) in near})

    def edit(_, element):
        if element.tag == "tlLogic":
            key = element.get("id")
            if key in remap:
                return None
            if key in kept:
                return programs[key]
        if element.tag == "connection" and element.get("tl") in remap:
            tl, indices = remap[element.get("tl")]
            element.set("tl", tl)
            element.set("linkIndex", str(indices[_index(element)]))
        return element

    if changed:
        copy_file_atomic(source, output)
        rewrite_indented(output, edit)
    return {"changed": changed, "left": left}
