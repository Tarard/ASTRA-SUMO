"""How close a finished twin run is to the road, in four questions, read from the files the run wrote.

1. Did it run like traffic? (``health``) complete, gridlock and its onset, teleports and collisions per 10,000 trips.
2. How close is it where it was not told? (``closeness``) hourly flow at independent cross-sections, beside two
   references on the same sections and hours: other real days, and a guess that needs no simulation. With four or more
   comparable days also: how often it lies in their band, beside how often a real day does.
3. How much traffic ran? (``vehicle_km``) the fitted, drivable and driven distances beside the volume table.
   (``calibrators``) the share of vehicles that drove to an interior counted section themselves. The error at a
   section a calibrator holds is a residual of the fit and never a headline.
4. How sure is it? (``uncertainty``) the range over runs, and a 95 % interval from resampling junctions. Junctions with
   sections of one counter are drawn together: a city may write one count on several sections, and it is evidence once.

A number that the data at hand cannot give is ``{"value": "unknown", "reason": ...}``, never zero and never left out.

A cross-section is one edge with every car lane counted. It is independent when it lies on no input's road (the edges
reached from an input without a choice of way, downstream and upstream) and its counts, summed or by lane, are not an
input's series again. Runs that hold out different sections are read as the folds of a rotation.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import random
import re
import statistics
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, NamedTuple, Sequence

from .car_turns import car_may_follow
from .twin_metrics import geh

HOUR = 3600
# Gridlock: in this many quarter hours in a row more than half of the vehicles stand and the mean speed is below half
# of the run's own median between 01 and 05 h. One hour is a convention, not a gap in the data: over 230 day runs the
# longest such stretch takes every length from 0 to 71 quarter hours. With hourly counts (Paris) the calibrators insert
# in bursts and the stretches break. So the report gives the longest stretch and the largest standing share too.
GRIDLOCK_QUARTERS = 4
STANDING_SHARE = 0.5
SPEED_SHARE_OF_NIGHT = 0.5
NIGHT = (1 * HOUR, 5 * HOUR)
# The guess per road class: fixed groups, used when at least three input sections fall into the group.
ROAD_CLASSES = {"motorway": "main", "trunk": "main", "primary": "main", "secondary": "secondary", "tertiary": "tertiary"}
MIN_SECTIONS_PER_CLASS = 3
MIN_JUNCTIONS = 10
RESAMPLES = 2000
# A band of real days needs this many. With 13 Tuesdays in Hamburg and 12 in Paris, each day judged by n others, the t
# interval for a new day held 94 % of the hourly values (6 to 20 h) from four days on, in both cities, where mean plus or
# minus two standard deviations held 83 %. After eight days it hardly gets narrower.
MIN_DAYS_FOR_A_BAND = 4
CORRIDOR_REACH_M = 1500.0

SectionKey = frozenset  # the detectors of a section: they stay the same when a variant renames an edge
Cell = tuple[SectionKey, int]  # section, begin of the hour


def unknown(reason: str) -> dict[str, str]:
    return {"value": "unknown", "reason": reason}


def _car_lanes(edge: Any) -> list[int]:
    return [lane.getIndex() for lane in edge.getLanes() if lane.allows("passenger")]


def _ways(edge: Any, following: bool) -> list[Any]:
    """The car edges on from (or into) an edge, without the turn back into the other direction of the same road."""
    found = []
    for other in (edge.getOutgoing() if following else edge.getIncoming()):
        turns_back = other.getToNode() is edge.getFromNode() and other.getFromNode() is edge.getToNode()
        if not turns_back and (car_may_follow(edge, other) if following else car_may_follow(other, edge)):
            found.append(other)
    return found


def road_of(net: Any, edge_id: str) -> set[str]:
    """The edge and the edges reached from it without a choice of way, downstream and upstream."""
    road = {edge_id}
    for following in (True, False):
        edge = net.getEdge(edge_id)
        while True:
            ways = _ways(edge, following)
            if len(ways) != 1 or ways[0].getID() in road:
                break
            edge = ways[0]
            road.add(edge.getID())
    return road


def _turned(first: float, second: float) -> float:
    return abs((first - second + 180) % 360 - 180)


def _heading(edge: Any, end: bool) -> float:
    shape = edge.getShape()
    (x0, y0), (x1, y1) = (shape[-2], shape[-1]) if end else (shape[0], shape[1])
    return math.degrees(math.atan2(y1 - y0, x1 - x0))


def _straight_on(net: Any, edge_id: str, reach_m: float) -> list[tuple[float, str]]:
    """The edges of the straight way on from an edge, with the distance driven to the end of each."""
    edge, seen, driven, found = net.getEdge(edge_id), {edge_id}, 0.0, []
    while driven < reach_m:
        ways = [way for way in _ways(edge, True) if way.getID() not in seen
                and _turned(_heading(edge, True), _heading(way, False)) < 45]
        if not ways:
            break
        edge = min(ways, key=lambda way: (_turned(_heading(edge, True), _heading(way, False)), way.getID()))
        seen.add(edge.getID())
        driven += edge.getLength()
        found.append((driven, edge.getID()))
    return found


def corridor_of(net: Any, edge_ids: Iterable[str], among: Iterable[str], *, reach_m: float = CORRIDOR_REACH_M) -> set[str]:
    """The edges ``among`` that lie on the straight way before or behind one of ``edge_ids``, or on its road."""
    starts, among = set(edge_ids), set(among)
    own = set().union(*(road_of(net, edge_id) for edge_id in starts)) if starts else set()
    ahead = {other for edge_id in starts for _, other in _straight_on(net, edge_id, reach_m)}
    behind = {edge_id for edge_id in among if any(other in starts for _, other in _straight_on(net, edge_id, reach_m))}
    return (own | ahead | behind) & among


def _with_an_input_straight_on(run: Run) -> int:
    """Independent sections with an input on the straight way before or behind them: easier to predict than others."""
    inputs, sections = set(run.inputs.values()), set(run.sections.values())
    near = {edge for edge in sections if any(other in inputs for _, other in _straight_on(run.net, edge, CORRIDOR_REACH_M))}
    for edge in inputs:
        near.update(other for _, other in _straight_on(run.net, edge, CORRIDOR_REACH_M) if other in sections)
    return len(near)


def corridor_groups(net: Any, edge_ids: Iterable[str], *, reach_m: float = CORRIDOR_REACH_M,
                    max_size: int | None = None, one_counter: Iterable[Iterable[str]] = ()) -> list[list[str]]:
    """Counted edges in groups that see much of the same traffic: one road without a choice of way, the two directions
    of a road, and the straight way on within ``reach_m``. The nearest are grouped first; a group does not grow beyond
    ``max_size`` along the straight way, or a chain of counters across a city would be one group. One road and its
    two directions always stay together, and so do the edges of each group in ``one_counter`` (``same_counter``)."""
    edge_ids = sorted(set(edge_ids))
    parent = {edge_id: edge_id for edge_id in edge_ids}
    size = dict.fromkeys(edge_ids, 1)
    ahead: list[tuple[float, str, str]] = []

    def root(edge_id: str) -> str:
        while parent[edge_id] != edge_id:
            edge_id = parent[edge_id]
        return edge_id

    def join(first: str, second: str, limit: int | None = None) -> None:
        a, b = sorted((root(first), root(second)))
        if a != b and (limit is None or size[a] + size[b] <= limit):
            parent[b] = a
            size[a] += size[b]

    middle = {}
    for edge_id in edge_ids:
        edge = net.getEdge(edge_id)
        shape = edge.getShape()
        middle[edge_id] = (sum(p[0] for p in shape) / len(shape), sum(p[1] for p in shape) / len(shape))
        for other in road_of(net, edge_id) & parent.keys():
            join(edge_id, other)
        ahead += [(driven, edge_id, other) for driven, other in _straight_on(net, edge_id, reach_m) if other in parent]
    for number, first in enumerate(edge_ids):
        for second in edge_ids[number + 1:]:
            opposite = _turned(_heading(net.getEdge(first), False), _heading(net.getEdge(second), False)) > 150
            if opposite and math.dist(middle[first], middle[second]) < 60:
                join(first, second)
    for group in one_counter:
        first, *others = sorted(group)
        for other in others:
            join(first, other)
    for _distance, first, second in sorted(ahead):
        join(first, second, max_size)
    groups: dict[str, list[str]] = defaultdict(list)
    for edge_id in edge_ids:
        groups[root(edge_id)].append(edge_id)
    return sorted(groups.values(), key=lambda group: (-len(group), group))


def rotation_fold(groups: Sequence[Sequence[str]], *, folds: int, fold: int) -> list[str]:
    """The edges that fold ``fold`` (1 to ``folds``) leaves out: whole groups, the folds as even as they get."""
    if not (2 <= folds and 1 <= fold <= folds):
        raise ValueError("holdout_rotation needs folds of 2 or more and a fold between 1 and folds")
    if sum(map(len, groups)) < 2 * folds or len(groups) < folds:
        raise ValueError(f"holdout_rotation: too few sections to hold out ({sum(map(len, groups))} in {len(groups)} "
                         f"corridors for {folds} folds)")
    members: list[list[str]] = [[] for _ in range(folds)]
    for group in groups:
        min(members, key=len).extend(group)
    return sorted(members[fold - 1])


@dataclass
class Run:
    folder: Path
    manifest: Mapping[str, Any]
    net: Any
    roles: dict[str, str]
    edge_of: dict[str, str]
    lanes_of: dict[str, tuple[int, ...]]
    observed: dict[tuple[str, int], float]
    simulated: dict[tuple[str, int], float]
    begin: int
    end: int
    interval: int
    warmup: int = 0
    edge_flows: dict[tuple[str, int], float] = field(default_factory=dict)  # of a run whose model has no lanes
    sections: dict[SectionKey, str] = field(default_factory=dict)  # independent sections: detectors -> edge
    inputs: dict[SectionKey, str] = field(default_factory=dict)
    screened_out: Counter = field(default_factory=Counter)

    @property
    def seed(self) -> Any:
        return (self.manifest.get("settings") or {}).get("seed")

    @property
    def second_zero(self) -> int:
        """The time of day of second 0 of the counts. A manifest from before it was written down stands for midnight."""
        return int(self.manifest["window"].get("second_zero_s") or 0)

    @property
    def rotation(self) -> dict[str, int]:
        return (self.manifest.get("settings") or {}).get("holdout_rotation") or {}

    @property
    def held_out(self) -> frozenset[str]:
        return frozenset(detector for detector, role in self.roles.items() if role == "holdout")


def _net(path: Path, nets: dict[str, Any]) -> Any:
    """The network, read once for all runs whose network differs only in the header netconvert writes (time, paths)."""
    import sumolib

    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        body = False
        for line in stream:
            body = body or line.lstrip().startswith(b"<location")
            if body:
                digest.update(line)
    if not body:
        raise ValueError(f"{path}: not a SUMO network (no <location>)")
    key = digest.hexdigest()
    if key not in nets:
        nets[key] = sumolib.net.readNet(str(path), withInternal=False)
    return nets[key]


def load_run(folder: Path, manifest: Mapping[str, Any] | None = None, nets: dict[str, Any] | None = None) -> Run:
    """A run of ``astra twin build`` from its output folder. ``nets`` keeps the networks between calls."""
    folder = Path(folder).resolve()
    if manifest is None:
        manifest = json.loads((folder / "twin.manifest.json").read_text(encoding="utf-8"))
        if manifest.get("status") != "measured" and "complete_until" not in manifest.get("window", {}):
            raise ValueError(f"{folder}: the run is not measured ({manifest.get('reason')})")
    artifacts, window = manifest["artifacts"], manifest["window"]
    # Finished runs may have been moved as a folder. Read their own files even if the old name was reused.
    original = Path(artifacts.get("manifest", folder / "twin.manifest.json")).parent
    if original != folder:
        artifacts = {key: str(folder / Path(path).relative_to(original)) if path and Path(path).is_relative_to(original) else path
                     for key, path in artifacts.items()}
        manifest = {**manifest, "artifacts": artifacts}
    # A run that was stopped early is read up to its last complete hour.
    begin, end, interval = int(window["begin"]), int(window.get("complete_until", window["end"])), int(window["interval"])
    if HOUR % interval:
        raise ValueError(f"{folder}: counts every {interval} s do not add up to hours")
    net = _net(Path(artifacts.get("network") or manifest["inputs"]["net_file"]["path"]), {} if nets is None else nets)
    with Path(artifacts["detector_mapping"]).open(encoding="utf-8", newline="") as stream:
        mapping = {row["detector_id"]: row for row in csv.DictReader(stream) if row["mapping_status"] == "active"}
    roles, observed = {}, {}
    with Path(artifacts["expected_counts"]).open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            roles[row["detector_id"]] = row["role"]
            observed[(row["detector_id"], int(row["begin"]))] = float(row["expected_total"])
    from .detector_demand import safe_id

    raw_of, warmup, simulated = {safe_id(name): name for name in roles}, int(window.get("warmup_s") or 0), {}
    with Path(artifacts["comparison"]).open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["measured_nVehContrib"] not in {"", "None"}:
                simulated[(raw_of[row["detector_id"]], int(row["begin"]) - warmup)] = float(row["measured_nVehContrib"])
    run = Run(folder, manifest, net, roles, {name: mapping[name]["edge_id"] for name in roles},
              {name: tuple(int(index) for index in mapping[name]["lane_indices"].split()) for name in roles},
              observed, simulated, begin, end, interval, warmup)
    if artifacts.get("edge_flows"):
        with Path(artifacts["edge_flows"]).open(encoding="utf-8", newline="") as stream:
            run.edge_flows = {(row["edge_id"], int(row["begin"]) - warmup): float(row["vehicles"]) for row in csv.DictReader(stream)}
    _find_sections(run)
    return run


def _read_up_to(run: Run, end: int) -> Run:
    """The same run read only up to ``end``, with its sections chosen again for that part."""
    if run.end == end:
        return run
    shorter = replace(run, end=end, sections={}, inputs={}, screened_out=Counter())
    _find_sections(shorter)
    return shorter


def _whole_sections(run: Run, role: str) -> tuple[dict[SectionKey, str], int]:
    """Edges whose car lanes the detectors of a role count, each lane once; and the edges where they do not."""
    by_edge: dict[str, list[str]] = defaultdict(list)
    for detector, its_role in run.roles.items():
        if its_role == role:
            by_edge[run.edge_of[detector]].append(detector)
    sections, partial = {}, 0
    for edge_id, detectors in by_edge.items():
        lanes = set(_car_lanes(run.net.getEdge(edge_id)))
        whole = [detector for detector in detectors if set(run.lanes_of[detector]) == lanes]
        if whole:
            sections[SectionKey(min(whole).split("\0"))] = edge_id
        elif sorted(index for detector in detectors for index in run.lanes_of[detector]) == sorted(lanes):
            sections[SectionKey(detectors)] = edge_id
        else:
            partial += 1
    return sections, partial


def _same_series(first: Mapping[int, float], second: Mapping[int, float], intervals: int) -> bool:
    common = first.keys() & second.keys()
    return (len(common) >= max(4, 0.9 * intervals) and any(first[at] for at in common)
            and all(abs(first[at] - second[at]) < 0.5 for at in common))


def same_counter(series: Mapping[Any, Mapping[int, float]], intervals: int) -> list[list[Any]]:
    """Names whose counts are one series: the city writes the count of one counter on several sections."""
    groups: list[list[Any]] = []
    for name, values in series.items():
        home = next((group for group in groups if _same_series(series[group[0]], values, intervals)), None)
        if home is None:
            groups.append([name])
        else:
            home.append(name)
    return groups


def _find_sections(run: Run) -> None:
    held, partial = _whole_sections(run, "holdout")
    run.inputs, _ = _whole_sections(run, "fit")
    if partial:
        run.screened_out["not_every_car_lane_counted"] = partial
    series: dict[str, dict[int, float]] = defaultdict(dict)
    for (detector, at), value in run.observed.items():
        series[detector][at] = value
    # An input that counts part of an edge is one too: its road and its series are known to the fit's author.
    input_detectors = [detector for detector, role in run.roles.items() if role in {"fit", "compare_only"}]
    input_series = [series[name] for name in input_detectors]
    for input_key in run.inputs:
        if len(input_key) > 1:
            times = set.intersection(*(set(series[detector]) for detector in input_key))
            input_series.append({at: sum(series[detector][at] for detector in input_key) for at in times})
    roads = set().union(*(road_of(run.net, edge) for edge in {run.edge_of[name] for name in input_detectors}), set())
    intervals = (run.end - run.begin) // run.interval
    for key, edge_id in held.items():
        times = set.intersection(*(set(series[detector]) for detector in key))
        total = {at: sum(series[detector][at] for detector in key) for at in times}
        if edge_id in roads:
            run.screened_out["on_the_road_of_an_input"] += 1
        elif any(_same_series(candidate, other, intervals) for other in input_series
                 for candidate in (total, *(series[detector] for detector in key))):
            run.screened_out["the_same_series_as_an_input"] += 1
        else:
            run.sections[key] = edge_id


def _hourly(values: Mapping[tuple[str, int], float], keys: Iterable[SectionKey], *, begin: int, end: int,
            interval: int) -> dict[Cell, float]:
    """Hourly totals of sections; an hour with an interval missing at any detector is unknown and left out."""
    result: dict[Cell, float] = {}
    for key in keys:
        for hour in range(begin, end - HOUR + 1, HOUR):
            parts = [values.get((detector, at)) for detector in key for at in range(hour, hour + HOUR, interval)]
            if None not in parts:
                result[(key, hour)] = sum(parts)
    return result


def _simulated_hours(run: Run, keys: Sequence[SectionKey]) -> dict[Cell, float]:
    """Hourly simulated flow of sections: the sum of their detectors, or the flow of the edge where the run has no lanes."""
    window = {"begin": run.begin, "end": run.end, "interval": run.interval}
    if not run.edge_flows:
        return _hourly(run.simulated, keys, **window)
    by_edge = _hourly(run.edge_flows, [SectionKey([run.sections[key]]) for key in keys], **window)
    return {(key, hour): by_edge[(SectionKey([run.sections[key]]), hour)] for key in keys
            for hour in range(run.begin, run.end - HOUR + 1, HOUR) if (SectionKey([run.sections[key]]), hour) in by_edge}


# -- question 1 ------------------------------------------------------------------------------------------------------


def clock(seconds: float, second_zero: int = 0) -> str:
    """The time of day of a second of the counts. ``second_zero``: the clock time of second 0, in seconds after midnight."""
    seconds += second_zero
    return f"{int(seconds // HOUR):02d}:{int(seconds % HOUR // 60):02d}"


def _stretches(times: set[int]) -> tuple[int | None, int]:
    """The start of the first ``GRIDLOCK_QUARTERS`` quarter hours in a row, and the length of the longest stretch."""
    onset, longest = None, 0
    for time in sorted(times):
        if time - 900 in times:
            continue
        length = 1
        while time + 900 * length in times:
            length += 1
        longest = max(longest, length)
        if length >= GRIDLOCK_QUARTERS and onset is None:
            onset = time
    return onset, longest


class SummaryStep(NamedTuple):
    """One record of SUMO's summary output."""

    time: float
    running: int
    halting: int
    waiting: int
    speed: float
    teleports: int


def summary_steps(summary_file: Path, *, unfinished: bool = False) -> list[SummaryStep]:
    """The records of a summary output. ``unfinished``: of a file that SUMO still writes or could not close, as far as it goes."""
    if not Path(summary_file).is_file():
        return []
    parser = ET.XMLPullParser(events=("end",))
    steps = []

    def take() -> None:
        for _event, step in parser.read_events():
            if step.tag == "step":
                steps.append(SummaryStep(float(step.get("time")), int(step.get("running")), int(step.get("halting")),
                                         int(step.get("waiting") or 0), float(step.get("meanSpeed")),
                                         int(step.get("teleports") or 0)))
            step.clear()

    with Path(summary_file).open("rb") as stream:
        while block := stream.read(1 << 16):
            parser.feed(block)
            take()
    if not unfinished:
        parser.close()
    return steps


def gridlock(summary_file: Path, *, begin: int, end: int, warmup_s: int = 0, unfinished: bool = False,
             second_zero: int = 0) -> dict[str, Any]:
    """Whether the network stood still, and since when. The rule compares the run with its own night, so it does not
    depend on the size of the network. It also counts as gridlock when for as long more vehicles wait to enter than
    drive: in the mesoscopic model a jammed network fills up and hardly any vehicle "stands". ``warmup_s``: how far the
    clock of the run is ahead of the clock of the counts. ``unfinished``: judge a run by the part that is written so far.
    ``second_zero``: the time of day of second 0 of the counts (``clock``); ``onset_s`` stays in seconds of the counts."""
    if not Path(summary_file).is_file():
        return unknown("no_summary_output")
    quarters: dict[int, tuple[int, int, float]] = {}
    waiting: dict[int, int] = {}
    try:
        for step in summary_steps(summary_file, unfinished=unfinished):
            time = step.time - warmup_s
            quarter = int(time // 900) * 900
            # One look per quarter hour, at its start, however often the run wrote a record.
            if begin <= time <= end and quarter not in quarters:
                quarters[quarter] = (step.running, step.halting, step.speed)
                waiting[quarter] = step.waiting
    except ET.ParseError:
        return unknown("summary_output_incomplete")
    night = [speed for time, (running, _halting, speed) in quarters.items()
             if running and speed >= 0 and NIGHT[0] <= (time + second_zero) % 86400 <= NIGHT[1]]
    if not night:
        return unknown("the_window_has_no_traffic_between_01_and_05_h")
    reference = statistics.median(night)
    if reference == 0:
        return unknown("the_night_traffic_stood_still")
    standing = {time for time, (running, halting, speed) in quarters.items()
                if running and halting / running > STANDING_SHARE and speed < SPEED_SHARE_OF_NIGHT * reference}
    onset, longest = _stretches(standing)
    backlog, backlog_longest = _stretches({time for time, count in waiting.items() if count > quarters[time][0]})
    if backlog is not None and (onset is None or backlog < onset):
        onset = backlog
    return {"gridlock": onset is not None, "onset_s": onset, "onset": None if onset is None else clock(onset, second_zero),
            "longest_standing_quarter_hours": longest, "longest_backlog_quarter_hours": backlog_longest,
            "largest_standing_share": round(max(halting / running for running, halting, _ in quarters.values() if running), 3)}


def _health(run: Run) -> dict[str, Any]:
    stage = run.manifest["stages"].get("run") or {}
    trips = (stage.get("vehicles") or {}).get("inserted")
    calibrators = stage.get("calibrators") or {}
    summary = Path(run.manifest["artifacts"].get("sumo_config") or run.folder / "run/twin.sumocfg").parent / "summary.xml"

    def rate(name: str) -> Any:
        return round(1e4 * stage[name] / trips, 1) if trips and stage.get(name) is not None else unknown("not_in_the_run")

    counted = calibrators.get("counted")
    return {"run": str(run.folder), "trips": trips if trips is not None else unknown("not_in_the_run"),
            # Of a run that was stopped early, the hour that showed the gridlock may lie after its last complete hour.
            "gridlock": gridlock(summary, begin=run.begin, end=int(run.manifest["window"]["end"]), warmup_s=run.warmup,
                                 second_zero=run.second_zero),
            "teleports_per_10000_trips": rate("teleports"), "collisions_per_10000_trips": rate("collisions"),
            "blocked_share": round(calibrators["not_inserted"] / counted, 4) if counted else unknown("no_calibrators")}


# -- question 3 ------------------------------------------------------------------------------------------------------


def _started_by_edge(demand_file: Path) -> Counter | None:
    """Vehicles of a route file by the edge they start on; None when it holds something that cannot be counted."""
    first_edge: dict[str, str] = {}
    started: Counter = Counter()
    if not demand_file.is_file():
        return started
    for _event, element in ET.iterparse(demand_file, events=("end",)):
        if element.tag == "route" and element.get("id") and element.get("edges"):
            first_edge[element.get("id")] = element.get("edges").split()[0]
        elif element.tag == "routeDistribution" and element.get("id"):
            firsts = {route.get("edges").split()[0] for route in element.findall("route") if route.get("edges")}
            if len(firsts) != 1:
                return None
            first_edge[element.get("id")] = firsts.pop()
        elif element.tag == "vehicle":
            route = element.find("route")
            edge = route.get("edges").split()[0] if route is not None and route.get("edges") else first_edge.get(
                element.get("route", ""))
            if edge is None:
                return None
            started[edge] += 1
            element.clear()
        elif element.tag in {"flow", "trip"}:
            return None
    return started


_TELEPORT_END = re.compile(r"ends teleporting on edge '([^']+)'(?::\d+)?(?:, time=(\d+))?")


def _self_driven(run: Run, only: Iterable[str] | None = None) -> dict[str, Any]:
    """The share of the vehicles at interior counted sections that drove there.

    Every vehicle that came to a section or was put on it counts once: ``passed`` (what the calibrator let through,
    without what it took out) plus ``removed`` and ``cleared``. Not self-driven are the ones taken out, the ones started on the section
    (by the calibrator or by the demand file) and the ones a teleport set down there. A section is interior when the
    onward routes of another section reach it: at the others nobody could have arrived. ``only`` limits the sections, to
    compare variants whose routes reach different ones.
    """
    calibrators = (run.manifest["stages"].get("run") or {}).get("calibrators")
    if not calibrators:
        return unknown("no_calibrators")
    folder = Path(run.manifest["artifacts"]["calibrators"]).parent
    started = _started_by_edge(folder / "demand.rou.xml")
    if started is None:
        return unknown("the_demand_file_holds_flows_or_trips")
    reached: set[str] = set()
    for _event, element in ET.iterparse(run.manifest["artifacts"]["calibrators"], events=("end",)):
        if element.tag == "route":
            reached.update(element.get("edges", "").split()[1:])
            element.clear()
    set_down: Counter = Counter()
    # The calibrators' totals of a run that was stopped early end at its last complete hour.
    own_end = run.manifest["window"].get("complete_until", math.inf)
    log = folder / "sumo.log"
    if log.is_file():
        with log.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if (match := _TELEPORT_END.search(line)) and float(match[2] or 0) < own_end:
                    set_down[match[1]] += 1
    rows = [row for row in calibrators["edges"] if row["edge_id"] in reached and (only is None or row["edge_id"] in only)]
    came = sum(row["passed"] + row["removed"] + row.get("cleared", 0) for row in rows)
    inserted = sum(row["inserted"] for row in rows)
    scheduled = sum(started[row["edge_id"]] for row in rows)
    teleported = sum(set_down[row["edge_id"]] for row in rows)
    removed = sum(row["removed"] + row.get("cleared", 0) for row in rows)
    trips = ((run.manifest["stages"]["run"].get("vehicles")) or {}).get("inserted")
    return {
        "interior_sections": len(rows), "interior_edges": sorted(row["edge_id"] for row in rows), "sections": len(calibrators["edges"]), "vehicles": came,
        "inserted": inserted, "started_by_the_demand_file": scheduled, "removed": removed, "teleported_onto": teleported,
        "self_driven_share": (round(1 - (inserted + scheduled + removed + teleported) / came, 4) if came
                              else unknown("no_interior_section")),
        "vehicles_started_on_no_counted_section": None if trips is None else trips - calibrators["inserted"] - sum(
            started[row["edge_id"]] for row in calibrators["edges"])}


# -- question 2 ------------------------------------------------------------------------------------------------------


def road_class(edge: Any) -> str:
    return ROAD_CLASSES.get((edge.getType() or "").split(".")[-1].removesuffix("_link"), "other")


def _fitted_routes(run: Run) -> Iterable[tuple[float, tuple[str, ...], int]]:
    """Departure, edges and index of the first fit counter (past the end when there is none)."""
    from .twin_calibrators import vehicle_routes

    stages, folder = run.manifest["stages"], run.folder / "fit"
    fit = stages.get("fit") or {}
    files = [folder / Path(name).name for name in fit.get("demand_files", [])] or sorted(folder.glob("sampled-*.rou.xml"))
    if not files:
        raise ValueError("no fitted routes")
    calibrators = stages.get("run", {}).get("calibrators") or {}
    counted = set(fit.get("counted_edges", ())) or {row["edge_id"] for row in calibrators.get("edges", ())}
    counted = counted or set(run.inputs.values())
    for path in files:
        for depart, edges in vehicle_routes(path):
            if not edges or depart is None or not math.isfinite(float(depart)):
                raise ValueError("missing fitted route or departure")
            at = float(depart)
            if run.begin <= at < run.end:
                first = next((i for i, edge in enumerate(edges) if edge in counted), len(edges))
                yield at, edges, first


def _fitted_km(run: Run, lengths: Mapping[str, float]) -> dict[str, Any]:
    """The first counter can be on a road outside the reported classes. Count each vehicle and each traversal."""
    method = run.manifest["stages"].get("fit", {}).get("method") or run.manifest.get("settings", {}).get("fit_method")
    fields = ("fitted", "drivable", "drivable_share")
    if method not in {"calibrators", "whole_trips"}:
        return dict.fromkeys(fields, unknown("no_fitted_routes_for_this_method"))
    fitted = drivable = 0.0
    try:
        for _, edges, first in _fitted_routes(run):
            for i, edge in enumerate(edges):
                length = lengths.get(edge, 0)
                fitted += length
                if method == "whole_trips" or i >= first:
                    drivable += length
    except (OSError, ET.ParseError, KeyError, ValueError):
        return dict.fromkeys(fields, unknown("missing_or_unreadable_fitted_routes"))
    return {"fitted": fitted, "drivable": drivable,
            "drivable_share": drivable / fitted if fitted else unknown("no_fitted_vehicle_km")}


def _driven_km(run: Run, lengths: Mapping[str, float]) -> Counter | dict[str, str]:
    """Vehicles that came onto each edge times its length. Mean speed times vehicle-seconds would add a car length each time."""
    folder = run.folder / "run"
    path = folder / "road-flows.xml"
    begin, end = run.begin + run.warmup, run.end + run.warmup
    driven: Counter = Counter()
    until = begin
    try:
        if not path.is_file():
            path = folder / "edge-flows.xml"
            definition = folder / "edge-flows.add.xml"
            if definition.is_file():
                for data in ET.parse(definition).iter("edgeData"):
                    if data.get("edges") and lengths.keys() - set(data.get("edges").split()):
                        return unknown("edge_flows_cover_only_selected_roads")
        for _, interval in ET.iterparse(path):
            if interval.tag != "interval":
                continue
            first, last = float(interval.attrib["begin"]), float(interval.attrib["end"])
            if first < end and last > begin:
                if first != until or last > end or last <= first:
                    return unknown("flows_do_not_cover_the_counted_window_exactly")
                until = last
                for edge in interval:
                    name = edge.attrib["id"]
                    if name in lengths:
                        vehicles = float(edge.attrib["entered"]) + float(edge.attrib["departed"])
                        if not math.isfinite(vehicles) or vehicles < 0:
                            return unknown("invalid_vehicles_in_edge_flows")
                        driven[name] += vehicles * lengths[name]
            interval.clear()
    except (OSError, ET.ParseError, KeyError, ValueError):
        return unknown("missing_or_unreadable_edge_flows")
    return driven if until == end else unknown("incomplete_edge_flows")


def _volume_km(run: Run, lengths: Mapping[str, float], driven: Counter | dict[str, str]) -> dict[str, Any]:
    """Compare a daily volume only with a full day of travel on exactly the roads with a source; a class mean is a guess."""
    fields = ("covered_road_km", "volume_table", "driven_on_covered_roads", "driven_share_of_table")
    if run.end - run.begin != 24 * HOUR:
        return dict.fromkeys(fields, unknown("volume_table_requires_a_full_day"))
    try:
        with (run.folder / "road-volumes.csv").open(encoding="utf-8", newline="") as stream:
            volumes = {row["edge_id"]: float(row["vehicles_per_day"]) for row in csv.DictReader(stream)
                       if row["edge_id"] in lengths and row["source"] not in {None, "", "unknown", "road class"} and row["vehicles_per_day"]}
    except (OSError, KeyError, ValueError, csv.Error):
        return dict.fromkeys(fields, unknown("missing_or_unreadable_road_volumes"))
    if not volumes:
        return dict.fromkeys(fields, unknown("no_roads_with_a_source_volume"))
    if any(not math.isfinite(value) or value < 0 for value in volumes.values()):
        return dict.fromkeys(fields, unknown("invalid_road_volume"))
    table = sum(lengths[name] * volume for name, volume in volumes.items())
    covered = share = driven
    if isinstance(driven, Counter):
        covered = sum(driven[name] for name in volumes)
        share = covered / table if table else unknown("zero_vehicle_km_in_volume_table")
    return {"covered_road_km": sum(lengths[name] for name in volumes), "volume_table": table,
            "driven_on_covered_roads": covered, "driven_share_of_table": share}


def _traffic(runs: Sequence[Run]) -> dict[str, Any]:
    rows = []
    for run in runs:
        lengths = {edge.getID(): edge.getLength() / 1000 for edge in run.net.getEdges()
                   if road_class(edge) in {"main", "secondary"} and edge.allows("passenger")}
        if not lengths:
            return unknown("no_main_or_secondary_passenger_roads")
        driven = _driven_km(run, lengths)
        rows.append({"road_km": sum(lengths.values()), **_fitted_km(run, lengths),
                     "driven": sum(driven.values()) if isinstance(driven, Counter) else driven,
                     **_volume_km(run, lengths, driven)})
    result: dict[str, Any] = {"scope": "main and secondary passenger roads over the counted window",
                              "note": "Matching station counts does not show that all traffic is present."}
    for key in rows[0]:
        values = [row[key] for row in rows]
        missing = next((value for value in values if isinstance(value, dict)), None)
        result[key] = missing or _over([round(value, 4) for value in values])
    return result


def _guesses(run: Run, cells: Iterable[Cell]) -> dict[str, dict[Cell, float]]:
    """The hourly flow of each cell guessed from the inputs alone: their mean flow per car lane in that hour times the
    lanes of the section, over the inputs of its road class and over all inputs."""
    inputs = _hourly(run.observed, run.inputs, begin=run.begin, end=run.end, interval=run.interval)
    per_lane: dict[tuple[str, int], list[float]] = defaultdict(list)
    for (key, hour), flow in inputs.items():
        edge = run.net.getEdge(run.inputs[key])
        for group in ("*", road_class(edge)):
            per_lane[(group, hour)].append(flow / len(_car_lanes(edge)))
    guesses: dict[str, dict[Cell, float]] = {"road_class": {}, "all_inputs": {}}
    for key, hour in cells:
        edge = run.net.getEdge(run.sections[key])
        everywhere = per_lane.get(("*", hour))
        if not everywhere:
            continue
        of_class = per_lane.get((road_class(edge), hour), [])
        chosen = of_class if len(of_class) >= MIN_SECTIONS_PER_CLASS else everywhere
        guesses["road_class"][(key, hour)] = statistics.fmean(chosen) * len(_car_lanes(edge))
        guesses["all_inputs"][(key, hour)] = statistics.fmean(everywhere) * len(_car_lanes(edge))
    return guesses


def _error(model: Mapping[Cell, float], real: Mapping[Cell, float], cells: Sequence[Cell]) -> dict[str, float]:
    total = sum(real[cell] for cell in cells)
    return {"WAPE_percent": round(100 * sum(abs(model[cell] - real[cell]) for cell in cells) / total, 1),
            "bias_percent": round(100 * (sum(model[cell] for cell in cells) - total) / total, 1),
            "GEH_lt5_percent": round(100 * sum(geh(real[cell], model[cell]) < 5 for cell in cells) / len(cells), 1)}


def _over(values: Sequence[float]) -> dict[str, float]:
    return {"mean": round(statistics.fmean(values), 4), "min": min(values), "max": max(values)}


def _interval(statistic: Callable[[Sequence[SectionKey]], float | None], junctions: Mapping[str, list[SectionKey]]) -> Any:
    """95 % interval of a statistic of sections when whole groups of ``junctions`` are drawn again with replacement."""
    if len(junctions) < MIN_JUNCTIONS:
        return unknown(f"fewer_than_{MIN_JUNCTIONS}_independent_groups")
    draw, names, values = random.Random(0), sorted(junctions), []
    for _ in range(RESAMPLES):
        value = statistic([key for name in draw.choices(names, k=len(names)) for key in junctions[name]])
        if value is not None:
            values.append(value)
    if len(values) < 0.95 * RESAMPLES:
        return unknown(f"defined_in_only_{len(values)}_of_{RESAMPLES}_resamples")
    values.sort()
    return [round(values[int(0.025 * len(values))], 3), round(values[int(0.975 * len(values)) - 1], 3)]


@dataclass
class _Side:
    """The runs of one network and setting. ``rounds[i]`` holds the i-th run of every fold."""
    rounds: list[list[Run]]
    real: dict[Cell, float]
    twins: list[dict[Cell, float]]
    owner: dict[SectionKey, Run]


def _side(runs: Sequence[Run]) -> _Side:
    folds: dict[frozenset[str], list[Run]] = defaultdict(list)
    for run in runs:
        folds[run.held_out].append(run)
    if len({len(row) for row in folds.values()}) != 1:
        raise ValueError("every fold needs the same number of runs, got " + ", ".join(str(len(row)) for row in folds.values()))
    rounds = [list(row) for row in zip(*folds.values())]
    owner: dict[SectionKey, Run] = {}
    for run in rounds[0]:
        for key in run.sections:
            owner.setdefault(key, run)
    real: dict[Cell, float] = {}
    twins: list[dict[Cell, float]] = []
    for row in rounds:
        twin: dict[Cell, float] = {}
        for run in row:
            mine = [key for key in run.sections if owner.get(key) is not None and owner[key].held_out == run.held_out]
            window = {"begin": run.begin, "end": run.end, "interval": run.interval}
            real.update(_hourly(run.observed, mine, **window))
            twin.update(_simulated_hours(run, mine))
        twins.append(twin)
    return _Side(rounds, real, twins, owner)


def _demand_and_supply(side: _Side, cells: Sequence[Cell]) -> dict[str, Any]:
    """Of the counted flow at the sections: what the fitted routes put there without a simulation, what is left of it
    from the first counted section on (a calibrator starts a vehicle there), and what the simulation brought."""
    real_of: Counter = Counter()
    for cell in cells:
        real_of[cell[0]] += side.real[cell]
    total, wanted, rows = sum(real_of.values()), set(cells), []
    for twin, row in zip(side.twins, side.rounds):
        volumes = {"fitted_routes": Counter(), "from_the_first_counted_section": Counter(), "simulated": Counter()}
        volumes["simulated"].update({cell: twin[cell] for cell in cells})
        for run in row:
            stage = run.manifest["stages"].get("fit") or {}
            if stage.get("method") not in {"calibrators", "whole_trips"} or not stage.get("demand_files"):
                return unknown("no_fitted_route_file_to_count")
            key_of = {edge: key for key, edge in run.sections.items() if side.owner[key].held_out == run.held_out}
            try:
                for depart, edges, first in _fitted_routes(run):
                    hour = run.begin + int((depart - run.begin) // HOUR) * HOUR
                    for edge in set(edges) & key_of.keys():
                        cell = (key_of[edge], hour)
                        if cell in wanted:
                            volumes["fitted_routes"][cell] += 1
                            if edge in edges[first:]:
                                volumes["from_the_first_counted_section"][cell] += 1
            except (OSError, ET.ParseError, KeyError, ValueError):
                return unknown("missing_or_unreadable_fitted_routes")
        row = {}
        for name, volume in volumes.items():
            of_section: Counter = Counter()
            for (key, _hour), flow in volume.items():
                of_section[key] += flow
            row[name] = {"share_of_counted": sum(volume.values()) / total,
                         "hourly_WAPE_percent": 100 * sum(abs(volume[cell] - side.real[cell]) for cell in cells) / total,
                         "section_total_WAPE_percent": 100 * sum(abs(of_section[key] - real) for key, real in real_of.items()) / total,
                         "sections_without_a_vehicle": sum(not of_section[key] for key in real_of)}
        rows.append(row)
    return {"basis": "totals per section over the hours used; route volumes by hour of departure",
            **{name: {key: round(statistics.fmean(row[name][key] for row in rows), 3) for key in rows[0][name]}
               for name in rows[0]}}


def comparable_days(tables: Any) -> list[list[Path]]:
    """The tables of each comparable day. A path, or a flat list of paths, is ONE day (tables of different detectors); a
    list that holds a list names one day per entry: ``[["stations-1.csv", "lanes-1.csv"], ["stations-2.csv"]]``."""
    if not tables:
        return []
    if isinstance(tables, (str, Path)):
        return [[Path(tables)]]
    if not any(isinstance(entry, (list, tuple)) for entry in tables):
        return [[Path(path) for path in tables]]
    days = [[Path(path) for path in entry] if isinstance(entry, (list, tuple)) else [Path(entry)] for entry in tables]
    if not all(days):
        raise ValueError("a comparable day names no table")
    return days


def _refuse_a_day_twice(fitted: Sequence[Mapping[Cell, float]], days: Sequence[Mapping[Cell, float]]) -> None:
    """A fitted day among the comparable ones, or one day counted as two, would make the real days look alike."""
    named = [*(("the simulated day", table) for table in fitted),
             *((f"comparable day {number}", day) for number, day in enumerate(days, start=1))]
    for at, (first_name, first) in enumerate(named):
        for second_name, second in named[max(at + 1, len(fitted)):]:
            common = [cell for cell in first.keys() & second.keys() if first[cell] or second[cell]]
            if len(common) >= 6 and sum(first[cell] == second[cell] for cell in common) >= 0.9 * len(common):
                raise ValueError(f"{second_name} holds the counts of {first_name}: name each day once, without the simulated one")


def _counted_enough(day: Mapping[Cell, float], cells: Sequence[Cell]) -> bool:
    """A day that counted few of the section hours says little: it sets no lowest, median or highest value."""
    return 2 * sum(cell in day for cell in cells) >= len(cells)


def _other_days(days: Sequence[Mapping[Cell, float]], real: Mapping[Cell, float],
                cells: Sequence[Cell]) -> tuple[dict[str, Any], Counter]:
    """How far the comparable days are from the simulated one: the mean over the days that counted a cell, the same as
    ``_error`` for one day; and the distance per section."""
    off: Counter = Counter()
    total = sum(real[cell] for cell in cells)
    difference = near = 0.0
    for cell in cells:
        values = [day[cell] for day in days if cell in day]
        off[cell[0]] += statistics.fmean(abs(value - real[cell]) for value in values)
        difference += statistics.fmean(value - real[cell] for value in values)
        near += statistics.fmean(geh(real[cell], value) < 5 for value in values)
    result: dict[str, Any] = {"WAPE_percent": round(100 * sum(off.values()) / total, 1), "bias_percent": round(100 * difference / total, 1),
                              "GEH_lt5_percent": round(100 * near / len(cells), 1), "days": len(days)}
    if len(days) > 1:
        alone = [_error(day, real, known) for day in days if _counted_enough(day, cells)
                 and (known := [cell for cell in cells if cell in day]) and sum(real[cell] for cell in known)]
        for name in ("WAPE_percent", "GEH_lt5_percent"):
            result[f"{name}_of_single_days"] = [min(row[name] for row in alone), max(row[name] for row in alone)] \
                if alone else unknown("no_day_counted_half_of_the_section_hours")
    return result, off


def _band(values: Sequence[float]) -> tuple[float, float]:
    """Mean and half-width of the 95 % t interval for one more day like these."""
    from scipy.stats import t

    n = len(values)
    return statistics.fmean(values), float(t.ppf(0.975, n - 1)) * statistics.stdev(values) * math.sqrt(1 + 1 / n)


def _among_real_days(side: _Side, days: Sequence[Mapping[Cell, float]], cells: Sequence[Cell], fitted_days: int = 1) -> dict[str, Any]:
    """Whether the twin could be a real day. The band of a section hour comes from the comparable days that counted it.
    The simulated day and each comparable day are judged the same way by the others, so the shares can be read side by
    side. The mean of several fitted days is no real day and is not judged; the real days then need one day more."""
    needed = MIN_DAYS_FOR_A_BAND + (fitted_days > 1)
    if len(days) < needed:
        return unknown(f"fewer_than_{needed}_comparable_days")

    def judged(value_of: Mapping[Cell, float], others: Sequence[Mapping[Cell, float]]) -> list[tuple[float, float, float]]:
        rows = []
        for cell in cells:
            values = [day[cell] for day in others if cell in day]
            if cell in value_of and len(values) >= MIN_DAYS_FOR_A_BAND:
                rows.append((value_of[cell], *_band(values)))
        return rows

    def inside(rows: Sequence[tuple[float, float, float]]) -> float:
        return round(100 * sum(abs(value - mean) <= half + 1e-9 for value, mean, half in rows) / len(rows), 1)

    twins = [judged(twin, days) for twin in side.twins]
    if not twins[0]:
        return unknown(f"no_section_hour_is_counted_on_{MIN_DAYS_FOR_A_BAND}_comparable_days")
    known = [cell for cell in cells if sum(cell in day for day in days) >= MIN_DAYS_FOR_A_BAND]
    named = [*([("the simulated day", side.real)] if fitted_days == 1 else []),
             *((f"comparable day {number}", day) for number, day in enumerate(days, start=1))]
    single = []
    for name, day in named:
        if rows := judged(day, [other for _name, other in named if other is not day]):
            single.append({"day": name, "section_hours": len(rows), "inside_percent": inside(rows)})
    shares = [row["inside_percent"] for row in single if 2 * row["section_hours"] >= len(known)]
    if not shares:
        return unknown("no_real_day_can_be_judged_on_half_of_the_section_hours")
    widths = [100 * half / mean for _, mean, half in twins[0] if mean]
    total = sum(side.real[cell] for cell in known)
    return {
        "days": len(days), "section_hours": len(known), "section_hours_counted_on_fewer_days": len(cells) - len(known),
        "twin_inside_percent": _over([inside(rows) for rows in twins]),
        "real_days_inside_percent": {"lowest": min(shares), "median": round(statistics.median(shares), 1)},
        "median_half_width_percent_of_the_mean": round(statistics.median(widths), 1) if widths else unknown("no_traffic"),
        "twin_bias_percent": _over([round(100 * (sum(twin[cell] for cell in known) - total) / total, 1) for twin in side.twins])
        if total else unknown("no_traffic"),
        "single_days": single,
        "meaning": "Inside: possible on a day like these, not right. A twin that is low everywhere can lie inside a wide band; read "
                   "the width and the bias with the share. A day judged on less than half of the section hours sets no lowest "
                   "or median value."}


def _groups(side: _Side, cells: Sequence[Cell]) -> tuple[dict[str, list[SectionKey]], list[list[SectionKey]], int]:
    """The sections in groups that are one piece of evidence each, the sections of each counter, and the number of junctions."""
    sections = sorted({key for key, _hour in cells}, key=sorted)
    junctions: dict[str, list[SectionKey]] = defaultdict(list)
    for key in sections:
        run = side.owner[key]
        junctions[run.net.getEdge(run.sections[key]).getToNode().getID()].append(key)
    hours: dict[SectionKey, dict[int, float]] = defaultdict(dict)
    for key, hour in cells:
        hours[key][hour] = side.real[(key, hour)]
    counters = same_counter({key: hours[key] for key in sections}, max(len(row) for row in hours.values()))
    # Sections of one junction and sections of one counter are one piece of evidence each; what they link is drawn together.
    groups: dict[str, list[SectionKey]] = dict(junctions)
    for counter in counters:
        linked = [name for name, members in groups.items() if set(members) & set(counter)]
        groups[linked[0]] = [key for name in linked for key in groups[name]]
        for name in linked[1:]:
            del groups[name]
    return groups, counters, len(junctions)


def _closeness(side: _Side, cells: Sequence[Cell], days: Sequence[Mapping[Cell, float]],
               guesses: Mapping[str, Mapping[Cell, float]], fitted_days: int = 1) -> dict[str, Any]:
    sections = sorted({key for key, _hour in cells}, key=sorted)
    groups, counters, junctions = _groups(side, cells)
    errors = [_error(twin, side.real, cells) for twin in side.twins]

    def by_section(model: Mapping[Cell, float]) -> Counter:
        result: Counter = Counter()
        for cell in cells:
            result[cell[0]] += abs(model[cell] - side.real[cell])
        return result

    off_twin: Counter = Counter()
    for twin in side.twins:
        off_twin.update({key: value / len(side.twins) for key, value in by_section(twin).items()})
    counted: Counter = Counter()
    for cell in cells:
        counted[cell[0]] += side.real[cell]

    def ratio(over: Counter) -> Callable[[Sequence[SectionKey]], float | None]:
        return lambda drawn: 100 * sum(over[key] for key in drawn) / total if (total := sum(counted[key] for key in drawn)) else None

    other_days, off_repeat = _other_days(days, side.real, cells) if days else (unknown("no_counts_of_another_day"), Counter())
    result: dict[str, Any] = {
        "sections": len(sections), "counters": len(counters), "junctions": junctions,
        "independent_groups": len(groups), "section_hours": len(cells),
        "mean_hourly_flow": round(sum(counted.values()) / len(cells), 1),
        "twin": {name: _over([row[name] for row in errors]) for name in errors[0]},
        "twin_WAPE_95_percent_interval": _interval(ratio(off_twin), groups),
        # The error above weighs a counter by the sections its count stands on; one bad counter on six of them would lead it.
        **({"twin_WAPE_each_counter_once": round(100 * sum(off_twin[key] / len(counter) for counter in counters for key in counter) / once, 1)}
           if len(counters) < len(sections) and (once := sum(counted[key] / len(counter) for counter in counters for key in counter)) else {}),
        "another_real_day": other_days, "real_day_band": _among_real_days(side, days, cells, fitted_days),
        **({"fitted_counts": f"the mean of {fitted_days} days"} if fitted_days > 1 else {}),
        "guess_without_simulation": {name: _error(guess, side.real, cells) for name, guess in guesses.items()}}
    index: dict[str, Any] = {}
    for name, guess in guesses.items():
        if not days:
            index[name] = unknown("no_counts_of_another_day")
            continue
        off_guess = by_section(guess)

        def closeness(drawn: Sequence[SectionKey], off_guess: Counter = off_guess, off_repeat: Counter = off_repeat) -> float | None:
            room = sum(off_guess[key] - off_repeat[key] for key in drawn)
            return sum(off_guess[key] - off_twin[key] for key in drawn) / room if room > 0 else None

        value = closeness(sections)
        index[name] = unknown("the_guess_is_no_worse_than_another_day") if value is None else {
            "value": round(value, 3), "95_percent_interval": _interval(closeness, groups)}
    result["closeness_index"] = {"meaning": "0 as far off as the guess, 1 as close as another real day; not clipped", **index}
    return result


def _repeat_day(files: Sequence[Path], side: _Side) -> dict[Cell, float]:
    from .detector_twin import read_counts

    result: dict[Cell, float] = {}
    first = side.rounds[0][0]
    for path in files:
        # A run made before the setting existed kept every zero as counted.
        table = read_counts(path, begin=first.begin, end=first.end,
                            zero_counts=(first.manifest.get("settings") or {}).get("zero_counts", "trust"))
        if HOUR % table["interval"]:
            raise ValueError(f"{path}: counts every {table['interval']} s do not add up to hours")
        values = {(detector, at): float(value) for (detector, at, _end), value in table["counts"].items()}
        flows = _hourly(values, side.owner, begin=first.begin, end=first.end, interval=table["interval"])
        if flows.keys() & result.keys():
            raise ValueError(f"{path}: counts sections that another table of the same day counts too. For several days give a "
                             "list of lists, one per day")
        result.update(flows)
    return result


def _fitted_days(side: _Side) -> tuple[list[dict[Cell, float]], int]:
    """The tables the runs were fitted to, and of how many days they are: several tables may be parts of one day
    (stations, lanes) or several days, whose mean was fitted. Days are the tables that count a typical section hour."""
    inputs = side.rounds[0][0].manifest.get("inputs") or {}
    files = [Path(row["path"]) for name, row in inputs.items() if re.fullmatch(r"counts_csv(_\d+)?", name) and row]
    if len(files) < 2:
        return [side.real], 1
    if gone := [str(path) for path in files if not path.is_file()]:
        raise ValueError(f"the counts the runs were fitted to are needed beside other days, and are gone: {', '.join(gone)}")
    tables = [_repeat_day([path], side) for path in files]
    return tables, statistics.median_low(list(Counter(cell for table in tables for cell in table).values()) or [1])


def twin_report(runs: Sequence[Run], *, repeat_counts: Any = (), baseline: Sequence[Run] = ()) -> dict[str, Any]:
    """The report of the runs of one twin (seeds, or the folds of a rotation), and with ``baseline`` the difference to
    another variant on identical sections and hours. ``repeat_counts``: see ``comparable_days``."""
    if not runs:
        raise ValueError("the report needs at least one run")
    if len({(run.begin, int(run.manifest["window"]["end"])) for run in (*runs, *baseline)}) != 1:
        raise ValueError("the runs do not cover the same window")
    if len({run.second_zero for run in (*runs, *baseline)}) != 1:
        raise ValueError("second 0 of the counts is not the same time of day in all runs")
    second_zero = runs[0].second_zero
    # Runs that were stopped early end at different hours: all are read up to the first of them, so that every row of the
    # report, the baseline's too, is about the same hours.
    planned_end = int(runs[0].manifest["window"]["end"])
    until = min(run.end for run in (*runs, *baseline))
    own_ends = [clock(run.end, second_zero) for run in runs]
    runs, baseline = ([_read_up_to(run, until) for run in group] for group in (runs, baseline))
    for group in (runs, baseline):
        if len({run.folder for run in group}) != len(group):
            raise ValueError("a run is named twice")
    if baseline:
        # Pairs are the runs with the same detectors held out and the same seed, in whatever order they were named.
        runs, baseline = (sorted(group, key=_pair_key) for group in (runs, baseline))
        if list(map(_pair_key, runs)) != list(map(_pair_key, baseline)):
            raise ValueError("the baseline needs the same seeds with the same detectors held out")
    side, other = _side(runs), _side(baseline) if baseline else None
    health = [_health(run) for run in runs]
    other_health = [_health(run) for run in baseline]
    jams = [row["gridlock"] for row in (*health, *other_health)]
    onsets = [row["onset_s"] for row in jams if row.get("onset_s") is not None]
    first_onset = min(onsets, default=None)
    driven = [_self_driven(run) for run in runs]
    shares = [row.get("self_driven_share") for row in driven]
    known_shares = [value for value in shares if isinstance(value, (int, float))]
    folds = len(side.rounds[0])
    rotation = {(run.rotation["folds"], run.rotation["fold"]) for run in runs if run.rotation}
    if len({number for number, _fold in rotation}) > 1:
        raise ValueError("the runs belong to rotations of different numbers of folds")
    planned = next((number for number, _fold in rotation), folds)
    missing = sorted(set(range(1, planned + 1)) - {fold for _number, fold in rotation}) if rotation else []
    no_verdict = next((row["reason"] for row in jams if "gridlock" not in row), None)

    every: set[Cell] = set(side.real).intersection(*side.twins)
    not_simulated = len(side.real) - len(every)
    if other is not None:
        every = every.intersection(other.real, *other.twins)
    dropped = 0
    days = [_repeat_day(files, side) for files in comparable_days(repeat_counts)]
    fitted_days = 1
    if days:
        fitted, fitted_days = _fitted_days(side)
        _refuse_a_day_twice(fitted, days)
        # One day has to have counted a cell; of several days, enough for a band, or all when there are fewer.
        needed = min(len(days), MIN_DAYS_FOR_A_BAND)
        common = {cell for cell in every if sum(cell in day for day in days) >= needed}
        dropped, days = len(every) - len(common), days if common else []
        every = common or every
    guesses: dict[str, dict[Cell, float]] = {"road_class": {}, "all_inputs": {}}
    for run in side.rounds[0]:
        mine = [cell for cell in every if side.owner[cell[0]] is run]
        for name, values in _guesses(run, mine).items():
            guesses[name].update(values)
    cells = sorted((cell for cell in every if cell in guesses["all_inputs"]), key=lambda cell: (sorted(cell[0]), cell[1]))
    used = [cell for cell in cells if first_onset is None or cell[1] + HOUR <= first_onset]
    screened: Counter = Counter()
    for run in side.rounds[0]:
        screened.update(run.screened_out)
    all_hours = "all" if until == planned_end else f"all up to {clock(until, second_zero)}, the last complete hour of the run that stopped first"
    labels = sorted({str(run.manifest["label"]) for run in runs if run.manifest.get("label")})
    report: dict[str, Any] = {
        "schema": "astra.twin-report/v1", "status": "measured", **({"label": "; ".join(labels)} if labels else {}), "runs": len(runs),
        **({"read_up_to": {"hour": clock(until, second_zero), "planned": clock(planned_end, second_zero), "complete_hours_of_each_run": own_ends,
                           "note": "At least one run was stopped early. Flows, total and GEH of every run are read up to the first "
                                   "stop; self_driven_share is that of each run's own hours."}} if until < planned_end else {}),
        "rotation": {
            "folds": planned, "missing_folds": missing,
            "sections_held_out": [len({run.edge_of[name] for name in run.held_out}) for run in side.rounds[0]],
            "of_them_with_an_input_on_the_straight_way_within_1500_m": [
                _with_an_input_straight_on(run) for run in side.rounds[0]]}
        if rotation or folds > 1 else None,
        "health": health, "calibrators": {
            "self_driven": driven, "note": "Errors at sections a calibrator holds are a residual of the fit "
                                           "(stages.comparison.scorecards.fit), not closeness."},
        "sections": {"independent": len(side.owner), "screened_out": dict(screened),
                     "section_hours_without_another_day": dropped,
                     "section_hours_without_a_simulated_count": not_simulated}}
    if not side.owner:
        closeness: Any = unknown("no_sensor_was_held_out" if not any(run.held_out for run in runs)
                                 else "no_held_out_section_is_independent")
    elif not used or not sum(side.real[cell] for cell in used):
        closeness = unknown("no_complete_hour_before_the_gridlock" if first_onset is not None else "no_complete_hour_is_known_on_every_side")
    else:
        closeness = {
            "hours": (all_hours + (f", not checked for gridlock ({no_verdict})" if no_verdict else ""))
            if first_onset is None or until <= first_onset
            else f"before {clock(first_onset, second_zero)}, the first gridlock of the runs compared",
            **_closeness(side, used, days, guesses, fitted_days), "demand_and_supply": _demand_and_supply(side, used)}
        if len(used) != len(cells):
            closeness["whole_window"] = {
                "twin": {name: _over([_error(twin, side.real, cells)[name] for twin in side.twins])
                         for name in ("WAPE_percent", "bias_percent")},
                "note": "with the hours after the gridlock"}
        if rotation or folds > 1:
            closeness["note"] = ((f"Folds {missing} of {planned} are missing: this is not the whole rotation. " if missing else "")
                                 + f"{sum(map(_with_an_input_straight_on, side.rounds[0]))} of the {len(side.owner)} sections have "
                                   "an input on the same straight road within 1.5 km and are easier to predict. "
                                   "Sections left out in turn. Counting stations stand on main roads, so this understates "
                                 "the error on roads without one.")
    report["closeness"] = closeness
    known = "twin" in closeness
    report["headline"] = {
        "hourly_flow_WAPE_percent": {
            "twin": closeness["twin"]["WAPE_percent"], "another_real_day": closeness["another_real_day"].get(
                "WAPE_percent", closeness["another_real_day"]), "other_real_days": closeness["another_real_day"].get("days", 0),
            "guess_per_road_class": closeness["guess_without_simulation"]["road_class"]["WAPE_percent"],
            "guess_over_all_inputs": closeness["guess_without_simulation"]["all_inputs"]["WAPE_percent"],
            "hours": closeness["hours"]} if known else closeness,
        "total_bias_percent": closeness["twin"]["bias_percent"] if known else closeness,
        "real_day_band": _band_headline(closeness["real_day_band"]) if known else closeness,
        "GEH_lt5_percent": _geh_headline(closeness) if known else closeness,
        "self_driven_share": _over(known_shares) if known_shares and len(known_shares) == len(shares) else next(
            (value for value in (row if "reason" in row else row.get("self_driven_share") for row in driven)
             if isinstance(value, dict)), unknown("no_calibrators")),
        "vehicle_km": _traffic(runs),
        "gridlock": {"runs_with_gridlock": sum(bool(row["gridlock"].get("gridlock")) for row in health),
                     "runs": len(health), "onsets": [row["gridlock"].get("onset") for row in health],
                     # Beside the verdict, so that a run close to the rule can be seen.
                     "longest_standing_quarter_hours": [row["gridlock"]["longest_standing_quarter_hours"] for row in health],
                     "largest_standing_share": [row["gridlock"]["largest_standing_share"] for row in health]}
        if all("gridlock" in row["gridlock"] for row in health) else next(
            row["gridlock"] for row in health if "gridlock" not in row["gridlock"])}
    report["uncertainty"] = {
        "runs_per_section": len(side.rounds), "over_runs": "min and max beside each mean" if len(side.rounds) > 1 else unknown("one_run"),
        "over_independent_groups": closeness.get("twin_WAPE_95_percent_interval") if known else closeness,
        "over_junctions": closeness.get("twin_WAPE_95_percent_interval") if known else closeness}  # the older name of the same
    if other is not None:
        report["against_baseline"] = _difference(side, other, used, other_health) if known else closeness
        report["against_baseline"] = {**report["against_baseline"], "self_driven_share": _common_share(runs, baseline)}
    if volumes := (runs[0].manifest.get("stages") or {}).get("road_volumes"):
        report["road_volumes"] = volumes
    return report


def _band_headline(band: Mapping[str, Any]) -> dict[str, Any]:
    names = ("days", "twin_inside_percent", "real_days_inside_percent", "median_half_width_percent_of_the_mean", "twin_bias_percent")
    return dict(band) if "reason" in band else {name: band[name] for name in names}


def _geh_headline(closeness: Mapping[str, Any]) -> dict[str, Any]:
    """GEH below 5 never alone: no fixed share is a target, because real days do not reach it everywhere. The twin and
    the real days are held against the same counts, the simulated day's."""
    other = closeness["another_real_day"]
    return {"twin": closeness["twin"]["GEH_lt5_percent"], "another_real_day": other.get("GEH_lt5_percent", other),
            **({"single_days": other["GEH_lt5_percent_of_single_days"]} if "GEH_lt5_percent_of_single_days" in other else {})}


def _pair_key(run: Run) -> tuple[list[str], str]:
    return sorted(run.held_out), str(run.seed)


def _common_share(runs: Sequence[Run], baseline: Sequence[Run]) -> dict[str, Any]:
    """The self-driven shares of both variants, pair by pair at the sections that are interior in both runs."""
    here, there, sections = [], [], []
    for run, other in zip(runs, baseline):
        common = set.intersection(*(set(row.get("interior_edges", ())) for row in map(_self_driven, (run, other))))
        if not common:
            continue
        shares = [_self_driven(side, common)["self_driven_share"] for side in (run, other)]
        if not any(isinstance(share, dict) for share in shares):
            here.append(shares[0])
            there.append(shares[1])
            sections.append(len(common))
    if not here:
        return unknown("no_section_with_traffic_is_interior_in_both_runs_of_a_pair")
    return {"pairs": len(here), "sections": sections, "report": _over(here), "baseline": _over(there)}


def _difference(side: _Side, other: _Side, cells: Sequence[Cell], other_health: list[dict[str, Any]]) -> dict[str, Any]:
    """Report minus baseline, pair by pair, on the same section hours."""
    pairs = list(zip(side.twins, other.twins))
    here = [_error(twin, side.real, cells) for twin, _ in pairs]
    there = [_error(twin, other.real, cells) for _, twin in pairs]
    differences = [a["WAPE_percent"] - b["WAPE_percent"] for a, b in zip(here, there)]
    farther, counted = Counter(), Counter()  # by how much the report is farther from the count than the baseline
    for cell in cells:
        counted[cell[0]] += side.real[cell]
        farther[cell[0]] += sum(abs(twin[cell] - side.real[cell]) - abs(base[cell] - other.real[cell]) for twin, base in pairs) / len(pairs)
    return {
        "pairs": len(pairs), "section_hours": len(cells), "baseline_health": other_health,
        "baseline": {name: _over([row[name] for row in there]) for name in there[0]},
        "WAPE_difference_points": round(statistics.fmean(differences), 2),
        # Over the choice of places, for the given runs: another choice of held-out folds or of inputs is not covered. The
        # standard error below is over the seeds only.
        "WAPE_difference_95_percent_interval": _interval(
            lambda drawn: 100 * sum(farther[key] for key in drawn) / total if (total := sum(counted[key] for key in drawn)) else None,
            _groups(side, cells)[0]),
        "interval_covers": "the choice of places for the given runs, not the choice of the held-out folds or of the inputs",
        "standard_error": round(statistics.stdev(differences) / math.sqrt(len(differences)), 2) if len(differences) > 1
        else unknown("one_pair")}


def _text(value: Any, unit: str = "", scale: float = 1.0) -> str:
    if isinstance(value, dict) and value.get("value") == "unknown":
        return f"unknown ({value['reason']})"
    if isinstance(value, dict) and "mean" in value:
        spread = "" if value["min"] == value["max"] else f" ({value['min'] * scale:.1f} to {value['max'] * scale:.1f})"
        return f"{value['mean'] * scale:.1f}{unit}{spread}"
    return f"{value * scale:.1f}{unit}"


def _range(value: Any, unit: str, digits: int) -> str:
    return _text(value) if isinstance(value, dict) else f"{value[0]:.{digits}f} to {value[1]:.{digits}f}{unit}"


def _traffic_text(km: Mapping[str, Any]) -> str:
    if "reason" in km:
        return _text(km)
    fit = _text(km["fitted"])
    if "reason" not in km["fitted"]:
        fit += f" fitted, {_text(km['drivable'])} drivable ({_text(km['drivable_share'], ' %', 100)} of fitted)"
    else:
        fit = f"fitted and drivable {fit}"
    table = _text(km["volume_table"])
    if "reason" not in km["volume_table"]:
        table = (f"On {_text(km['covered_road_km'])} of {_text(km['road_km'])} road km, "
                 f"{_text(km['driven_on_covered_roads'])} driven against a table estimate of {table} "
                 f"({_text(km['driven_share_of_table'], ' %', 100)})")
    else:
        table = f"Volume comparison {table}"
    return f"{fit}, {_text(km['driven'])} driven. {table}. {km['note']}"


def _days_text(other: Mapping[str, Any], name: str = "WAPE_percent") -> str:
    if other.get("days", 1) == 1:
        return f"another real day | {_text(other.get(name, other), ' %')}"
    return f"{other['days']} other real days on average | {_text(other[name], ' %')} (single days {_range(other[f'{name}_of_single_days'], ' %', 1)})"


def _band_lines(head: Mapping[str, Any], closeness: Mapping[str, Any]) -> list[str]:
    band, hours = head["real_day_band"], head["GEH_lt5_percent"]
    if "reason" in band:
        lines = [f"| Inside the band of real days | {_text(band)} |"]
    else:
        real = band["real_days_inside_percent"]
        lines = [f"| Inside the band of {band['days']} real days | {_text(band['twin_inside_percent'], ' %')}; real days: median "
                 f"{real['median']:.1f} %, lowest {real['lowest']:.1f} %. Half-width of the band "
                 f"{_text(band['median_half_width_percent_of_the_mean'], ' %')} of the mean (median); bias of the twin there "
                 f"{_text(band['twin_bias_percent'], ' %')} |"]
    if "twin" in hours:
        lines += [f"| Hours with GEH below 5 | {_text(hours['twin'], ' %')} |",
                  f"| the same, {_days_text(closeness['another_real_day'], 'GEH_lt5_percent')} |"]
    return lines


def report_text(report: Mapping[str, Any]) -> str:
    """The report on one page of Markdown."""
    head, closeness = report["headline"], report["closeness"]
    flow, jam = head["hourly_flow_WAPE_percent"], head["gridlock"]
    lines = ["# Twin report", "", f"{report['runs']} run(s). Sections held out and independent: {report['sections']['independent']}"
             + (f", with the counts of {closeness['counters']} different counters" if "counters" in closeness else "") + ".",
             *(["", f"**These runs give {report['label']}.**"] if report.get("label") else []),
             *(["", f"**All runs are read up to {cut['hour']} of {cut['planned']}**, where the first one stopped (last complete hour of "
                    f"each run: {', '.join(cut['complete_hours_of_each_run'])})."] if (cut := report.get("read_up_to")) else []), "", "| | value |", "|---|---|"]
    if "twin" in flow:
        lines += [f"| Hourly flow error at independent sections (WAPE); hours: {flow['hours']} | {_text(flow['twin'], ' %')}"
                  f"; 95 % interval over {closeness['independent_groups']} groups of junctions and counters {_range(closeness['twin_WAPE_95_percent_interval'], ' %', 1)} |",
                  *([f"| the same, each counter counted once | {closeness['twin_WAPE_each_counter_once']:.1f} % |"]
                    if "twin_WAPE_each_counter_once" in closeness else []),
                  f"| the same, {_days_text(closeness['another_real_day'])} |",
                  f"| the same, guess without simulation, per road class | {_text(flow['guess_per_road_class'], ' %')} |",
                  f"| the same, guess without simulation, over all inputs | {_text(flow['guess_over_all_inputs'], ' %')} |"]
        for name, words in (("road_class", "per road class"), ("all_inputs", "over all inputs")):
            index = closeness["closeness_index"][name]
            lines.append(f"| Closeness index against the guess {words} (0 the guess, 1 another real day) | " + (
                _text(index) if "reason" in index else
                f"{index['value']:.2f}; 95 % interval {_range(index['95_percent_interval'], '', 2)}") + " |")
    else:
        lines.append(f"| Hourly flow error at independent sections | {_text(flow)} |")
    lines += [f"| Total bias | {_text(head['total_bias_percent'], ' %')} |", *_band_lines(head, closeness),
              f"| Vehicles that drove to interior counted sections themselves | {_text(head['self_driven_share'], ' %', 100)} |",
              f"| Vehicle-km on main and secondary passenger roads | {_traffic_text(head['vehicle_km'])} |",
              "| Gridlock | " + (f"no verdict ({jam['reason']}); this does not say that the traffic flowed" if "reason" in jam else f"{jam['runs_with_gridlock']} of {jam['runs']} runs"
                                 + (f", onset {', '.join(at or 'none' for at in jam['onsets'])}" if jam["runs_with_gridlock"] else "")
                                 + f"; longest standing {max(jam['longest_standing_quarter_hours'])} quarter hours in a row, "
                                   f"at most {100 * max(jam['largest_standing_share']):.0f} % of the vehicles") + " |"]
    if fitted := closeness.get("fitted_counts"):
        lines += ["", f"The runs were fitted to {fitted}, which is smoother than any one day: the distances above are from that mean."]
    if (volumes := report.get("road_volumes")) and volumes["status"] == "measured":
        lines += ["", "**Traffic on every road** (`road-volumes.csv` of the first run): the best known daily volume, where it comes from, "
                      "and whether the simulated one lies where 80 % of true values lay for that source.", "",
                  "| volume from | roads | simulated inside | below | above |", "|---|---|---|---|---|"]
        lines += [f"| {row['source']} | {row['km']:.1f} km | " + (" | ".join(
            f"{100 * row[key] / row['compared_km']:.0f} %" for key in ("inside_km", "below_km", "above_km"))
            if row["compared_km"] else "not compared | | ") + " |" for row in volumes["by_source"]]
    if note := closeness.get("note"):
        lines += ["", note]
    lines += ["", report["calibrators"]["note"]]
    return "\n".join(lines) + "\n"
