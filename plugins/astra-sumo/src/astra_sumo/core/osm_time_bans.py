"""Roads OSM closes to cars at the modelled day and hours, as a closing file beside the network.

OSM gives such a ban under a conditional key: ``motorcar:conditional=no @ (Mo-Fr 06:00-09:00)``. It can not go into the
network, because it holds for some hours only. With the day and hours of the study (``scenario_window``) every condition
is read for that time, and the roads it closes go into a SUMO additional file of closing rerouters, one interval per
ban, in seconds from the start of the window. A ban at other hours closes nothing. Without a window nothing is closed
and the report counts the ways that have such a ban.

Only roads that cars may use in the network are looked at. Among them are those with a fixed ban that a condition lifts for
some hours: the network keeps them open, and they are closed here for the rest of the window.

The value that holds at a moment comes from the most specific key that has one (``motorcar`` before ``motor_vehicle``,
``vehicle`` and ``access``; a key for one direction before the plain one); at one key a condition that holds comes before
the fixed value. Only ``no`` closes a road: who may deliver or live there is not a closure. Read are weekdays, hours,
``24/7``, dates and months with or without a year, and lists of them. Public holidays (``PH``) are not known: the rest of
such a condition is read and the way is named. A condition of another kind (weight, length, seasons by name) is named and
closes nothing.
"""
from __future__ import annotations

import gzip
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .osm_access import _conditional_clauses, _edge_direction
from .split_junctions import _elements

_KEYS = ("access", "vehicle", "motor_vehicle", "motorcar")  # from general to specific
_DAYS = ("mo", "tu", "we", "th", "fr", "sa", "su")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_CAR_CLASSES = "passenger private"
_DAY = r"(?:mo|tu|we|th|fr|sa|su)"
_DATE = r"(?:(\d{4})\s+)?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:\s+(\d{1,2})(?!\d|:))?"
_DATES = re.compile(rf"^{_DATE}(?:\s*-\s*{_DATE})?\s*:?\s*")
_WEEKDAYS = re.compile(rf"^((?:{_DAY})(?:\s*-\s*{_DAY})?(?:\s*,\s*{_DAY}(?:\s*-\s*{_DAY})?)*)\s*:?\s*(?![a-z])")
_HOLIDAY_IN_A_LIST = re.compile(rf",\s*ph\b(?=[\s,])|^ph\s*,\s*(?={_DAY})")
_HOURS = re.compile(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$")
REPORT_ROW_LIMIT = 20

Interval = tuple[datetime, datetime]


def read_window(text: str) -> Interval:
    """``2026-12-01T06:00/2026-12-01T10:00`` as two local times."""
    parts = str(text).split("/")
    try:
        begin, end = (datetime.fromisoformat(part.strip()) for part in parts)
    except ValueError:
        raise ValueError("scenario_window must be two local times, such as 2026-12-01T06:00/2026-12-01T10:00") from None
    if begin.tzinfo or end.tzinfo or end <= begin:
        raise ValueError("scenario_window must be two local times without a time zone, the second after the first")
    return begin, end


def _rules(condition: str) -> list[str]:
    """The rules of a condition: parts at ``;``, and at a comma that starts a new rule with its own days or dates."""
    text = condition.strip()
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1]
    rules: list[str] = []
    for part in text.split(";"):
        pieces = [piece.strip() for piece in part.split(",")]
        for at, piece in enumerate(pieces):
            starts = re.match(rf"^(?:{_DAY}(?:\s*-\s*{_DAY})?|ph|{_DATE}.*?)\s*:?\s*\d{{1,2}}:\d{{2}}", piece)
            if at and not (starts and re.search(r"\d:\d{2}|\d$", rules[-1])):
                rules[-1] += "," + piece  # more hours, or the next of the days that share the hours after them
            else:
                rules.append(piece)
    return [rule for rule in rules if rule]


def _dates(groups: tuple[str | None, ...], day: date) -> bool:
    """Whether a day lies in ``[year] month day [- [year] month day]``."""
    year, month, number, last_year, last_month, last_number = groups
    first = (int(year) if year else None, _MONTHS.index(month or "") + 1, int(number or 1))  # a month without a day is the whole month
    last = (first[0], first[1], int(number or 31)) if last_month is None else (
        int(last_year) if last_year else first[0], _MONTHS.index(last_month) + 1, int(last_number or 31))
    if first[0] is not None and last[0] is not None:
        return (first[0], *first[1:]) <= (day.year, day.month, day.day) <= (last[0], *last[1:])
    at, low, high = (day.month, day.day), first[1:], last[1:]
    return low <= at <= high if low <= high else at >= low or at <= high


def _weekdays(text: str) -> set[int]:
    days: set[int] = set()
    for part in text.split(","):
        first, _, last = (piece.strip() for piece in part.partition("-"))
        start, stop = _DAYS.index(first), _DAYS.index(last or first)
        days |= {(start + step) % 7 for step in range((stop - start) % 7 + 1)}
    return days


def holding_intervals(condition: str, begin: datetime, end: datetime) -> tuple[list[Interval], list[str]]:
    """When a condition holds between two times, and its rules that were not read."""
    found: list[Interval] = []
    unread: list[str] = []
    for rule in _rules(condition.strip().lower()):
        rest, in_dates, weekdays = rule, None, None
        if rest == "24/7":
            rest = "00:00-24:00"
        elif _HOLIDAY_IN_A_LIST.search(rest):
            unread.append("ph")  # the weekdays beside it are read
            rest = _HOLIDAY_IN_A_LIST.sub("", rest)
        if match := _DATES.match(rest):
            in_dates, rest = match.groups(), rest[match.end():]
        if match := _WEEKDAYS.match(rest):
            weekdays, rest = _weekdays(match[1]), rest[match.end():]
        hours = [_HOURS.match(piece.strip()) for piece in rest.split(",")] if rest.strip() else []
        if not all(hours) or (not hours and in_dates is None and weekdays is None):
            unread.append(rule)
            continue
        spans = [(int(h[1]) * 60 + int(h[2]), int(h[3]) * 60 + int(h[4])) for h in hours if h] or [(0, 24 * 60)]
        day = begin.date() - timedelta(days=1)  # the night before reaches into the first morning
        while day <= end.date():
            if (in_dates is None or _dates(in_dates, day)) and (weekdays is None or day.weekday() in weekdays):
                midnight = datetime(day.year, day.month, day.day)
                for start, stop in spans:
                    low = max(begin, midnight + timedelta(minutes=start))
                    high = min(end, midnight + timedelta(minutes=stop if stop > start else stop + 24 * 60))
                    if low < high:
                        found.append((low, high))
            day += timedelta(days=1)
    return sorted(found), unread


def car_bans(tags: Mapping[str, str], direction: str | None, begin: datetime, end: datetime) -> tuple[list[Interval], list[str]]:
    """The times in the window at which the road is closed to cars, and the conditions not read."""
    tags = {key: str(value).strip().lower() for key, value in tags.items()}
    levels: list[tuple[list[tuple[str, list[Interval]]], str | None]] = []  # from specific to general
    unread: list[str] = []
    for key in reversed(_KEYS):
        for name in ((f"{key}:{direction}",) if direction else ()) + (key,):
            rules: list[tuple[str, list[Interval]]] = []
            value = tags.get(f"{name}:conditional")
            clauses = _conditional_clauses(value) if value is not None else []
            if clauses is None:
                unread.append(f"{name}:conditional={value}")
            for restriction, condition in clauses or ():
                times, left = holding_intervals(condition, begin, end) if condition else ([], [f"{restriction} without a condition"])
                unread += [f"{name}:conditional {rule}" for rule in left]
                rules.append((restriction, times))
            levels.append((rules, tags.get(name)))

    def holds(moment: datetime) -> str | None:
        for rules, fixed in levels:
            # A later clause overrides an earlier one (OSM wiki, Conditional restrictions).
            for restriction, times in reversed(rules):
                if any(low <= moment < high for low, high in times):
                    return restriction
            if fixed is not None and fixed != "unknown":
                return fixed
        return None

    cuts = sorted({begin, end, *(at for rules, _ in levels for _, times in rules for span in times for at in span)})
    closed: list[Interval] = []
    for low, high in zip(cuts, cuts[1:]):
        if holds(low) == "no":
            if closed and closed[-1][1] == low:
                closed[-1] = (closed[-1][0], high)
            else:
                closed.append((low, high))
    return closed, unread


def _fixed_value(tags: Mapping[str, str], direction: str | None) -> str | None:
    """The fixed value for cars, from the most specific key."""
    for key in reversed(_KEYS):
        for name in ((f"{key}:{direction}",) if direction else ()) + (key,):
            if name in tags and tags[name].strip().lower() != "unknown":
                return tags[name].strip().lower()
    return None


def _conditional_ways(osm_file: Path) -> dict[str, dict[str, str]]:
    ways: dict[str, dict[str, str]] = {}
    with (gzip.open(osm_file) if Path(osm_file).suffix == ".gz" else Path(osm_file).open("rb")) as stream:
        for element in _elements(stream):
            if element.tag == "way":
                tags = {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag")}
                if "highway" in tags and any(key.endswith(":conditional") and key.split(":", 1)[0] in _KEYS for key in tags):
                    ways[element.get("id", "")] = tags
    return ways


def _car_edges(net_file: Path, ways: Iterable[str]) -> list[tuple[str, str]]:
    """(edge, way) for the edges of these ways that a car may use."""
    from .osm_access import _permission_set

    wanted, found = set(ways), []
    with Path(net_file).open("rb") as stream:
        for element in _elements(stream):
            if element.tag != "edge" or element.get("function"):
                continue
            way = re.sub(r"^-|#.*$", "", element.get("id", ""))
            if way in wanted and any(
                    "passenger" in _permission_set(lane.attrib if {"allow", "disallow"} & lane.attrib.keys() else element.attrib)
                    for lane in element.findall("lane")):
                found.append((element.get("id", ""), way))
    return found


def _carried_over(edges: list[tuple[str, str]], net_file: Path, old_edges_file: Path) -> list[tuple[str, str, str]]:
    """The same roads in a network whose edges were put together from these (``car_network``): edge now, way, edge before. A road that
    is closed on one of its pieces is closed: nobody gets through. Pieces inside a junction now are no road any more. A piece that lies on
    two edges now, where the network cut the road, is closed on both."""
    with Path(net_file).open("rb") as stream:
        there = {element.get("id", "") for element in _elements(stream) if element.tag == "edge"}
    table = json.loads(Path(old_edges_file).read_text(encoding="utf-8"))
    now = {edge_id: [row.get("edge", "") for row in (table[edge_id], *table[edge_id].get("also", ()))] if edge_id in table else [edge_id] for edge_id, _ in edges}
    return [(part, way, edge_id) for edge_id, way in edges for part in now[edge_id] if part in there]


def write_time_bans(osm_file: Path, net_file: Path, output_file: Path, scenario_window: str | None,
                    *, before: tuple[Path, Path] | None = None) -> dict[str, Any]:
    """Write the closing file for the window and say which roads it closes, which conditions were not read, or, without a
    window, how many ways have a ban by time.

    The id of an edge names its way and direction on the map. Where edges of ``net_file`` were put together from others, ``before`` is
    the network before that and the table that says where its edges went."""
    ways = _conditional_ways(Path(osm_file))
    edges = (_carried_over(_car_edges(before[0], ways), Path(net_file), before[1]) if before
             else [(edge_id, way, edge_id) for edge_id, way in _car_edges(Path(net_file), ways)])
    report: dict[str, Any] = {"scenario_window": scenario_window, "file": None,
                              "ways_with_a_condition_for_cars": len({way for _, way, _ in edges})}
    # A fixed ban that a condition lifts for some hours: the network keeps the road open, so without the hours it is open too long.
    lifted = list(dict.fromkeys(edge_id for edge_id, way, named in edges if _fixed_value(ways[way], _edge_direction(named, way)) == "no"))
    report["open_although_banned_at_other_hours"] = {"edge_count": len(lifted), "edges": lifted[:REPORT_ROW_LIMIT]}
    if scenario_window is None:
        return {**report, "status": "no_effect", "reason": "no_scenario_window" if edges else "no_way_with_a_condition"}
    begin, end = read_window(scenario_window)
    closures: dict[Interval, list[str]] = {}
    rows, unread = [], {}
    for edge_id, way, named in edges:
        closed, left = car_bans(ways[way], _edge_direction(named, way), begin, end)
        if left:
            unread[way] = {"way_id": way, "name": ways[way].get("name", ""), "not_read": sorted(set(left))}
        for span in closed:
            closures.setdefault(span, []).append(edge_id)
            rows.append({"edge": edge_id, "way_id": way, "name": ways[way].get("name", ""),
                         "from": span[0].isoformat(timespec="minutes"), "to": span[1].isoformat(timespec="minutes")})
    report.update(closed_edge_count=len({row["edge"] for row in rows}), closed=rows[:REPORT_ROW_LIMIT],
                  conditions_not_read_count=len(unread), conditions_not_read=list(unread.values())[:REPORT_ROW_LIMIT])
    if not rows:
        return {**report, "status": "no_effect", "reason": "no_ban_holds_in_the_window"}
    root = ET.Element("additional")
    root.append(ET.Comment(f" Roads closed to cars by OSM, {scenario_window} local time. Second 0 is {begin.isoformat(timespec='minutes')}: "
                           "a simulation with another start needs its own file. "))
    for number, (span, closed_edges) in enumerate(sorted(closures.items())):
        # A rerouter needs an edge to stand on; with probability 0 it sends nobody round and only closes the roads.
        rerouter = ET.SubElement(root, "rerouter", id=f"time_ban_{number}", edges=min(closed_edges), probability="0")
        interval = ET.SubElement(rerouter, "interval", **{key: f"{(at - begin).total_seconds():g}" for key, at in zip(("begin", "end"), span)})
        for edge_id in sorted(set(closed_edges)):
            ET.SubElement(interval, "closingReroute", id=edge_id, disallow=_CAR_CLASSES)
    ET.indent(root)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(output_file, encoding="utf-8", xml_declaration=True)
    return {**report, "status": "measured", "file": str(Path(output_file).resolve())}
