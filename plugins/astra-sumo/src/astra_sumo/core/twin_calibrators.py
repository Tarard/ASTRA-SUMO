"""SUMO calibrators on the counted edges: the simulation is made to carry the observed flow there.

A calibrator (https://sumo.dlr.de/docs/Simulation/Calibrator.html) sits at the start of an edge and adds or
removes vehicles so that the edge carries a given flow in each interval. With one on every counted edge the
counts decide how many vehicles drive there; what remains to choose is where a vehicle goes after the counted
edge. That comes from routes SUMO's own tools fit to the counts: random routes between the borders of the
network (``randomTrips.py``) without detours (``DETOUR_LIMIT``), then ``routeSampler.py`` in two steps, first on
routes that cross several counted edges, then on all routes for what the first step left unmet. Each counted edge gets the remainders of the
fitted routes from that edge on, weighted by how many fitted vehicles took them.

A count enforced by a calibrator is not evidence for the twin. Evidence is a detector on an edge without a
calibrator, and what the calibrators could not insert: an edge that cannot take its counted flow shows where
the network, or its signals, carry less than the road did.
"""
from __future__ import annotations

import math
import os
import sys
import xml.etree.ElementTree as ET
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from .command_runner import resolve_sumo_program, run_command
from .twin_report import clock, summary_steps
from .twin_watch import SUMMARY_PERIOD_S, RunWatch
from .route_sampler import resolve_route_sampler_script

RANDOM_TRIPS = 30000  # candidate routes drawn; routeSampler picks among them
VEHICLE_TYPE_ID = "evidence_car"
DEFAULT_LENGTH_M = 5.0  # SUMO's passenger car
SEVERAL_COUNTED_EDGES = 2  # the first routeSampler step uses routes that cross at least this many counted edges
TURN_BACK_DEGREES = 150.0  # a turn sharper than this between the same two junctions is a turn back
DETOUR_LIMIT = 1.3  # a candidate route takes at most this many times the fastest way between its ends on an empty network
DESTINATION_ONLY_S = 3600.0  # time over a road for destination traffic only, so that a legal way round is taken where there is one
PRIORITY_FACTOR = 5.0  # how strongly candidate routes keep to main roads, as in duarouter's --weights.priority-factor
# SUMO gives every edge inside a junction the lowest road class, so with the preference a second inside a junction costs up to 1 + factor times a second
# on a main road, and each place where the network cuts a road makes that road dearer. True: it costs what the lower of the two roads costs.
JUNCTIONS_COST_AS_THEIR_ROADS = False
RANDOM_FACTOR = 2.0  # duarouter --weights.random-factor for the candidate routes: each edge counts up to twice its time
MINOR_PENALTY_S, TURNAROUND_PENALTY_S = 1.5, 5.0  # duarouter's defaults for a way without priority and for a turn back
# SUMO's calibrator deletes every vehicle that enters its edge while a lane of the edge is slower than
# ``jamThreshold`` times the speed limit, holds more vehicles than one per (vehicle length and gap plus one
# headway at the speed limit, about 21 m at 50 km/h) and has its last vehicle within that distance of the lane
# start (``MSCalibrator::invalidJam``; SUMO's default threshold is 0.5). It counts a deleted vehicle towards its
# target and does not replace it. In front of a signal that is true in every red phase once four vehicles queue on
# a lane shorter than about 200 m, so the calibrator takes flow out that the signal would have passed. 0 turns
# the deleting off: a counted flow then falls short only where it could not be put on the edge.
JAM_THRESHOLD = 0.0
# A calibrator does not spread its flow over an interval. It waits for vehicles from upstream as long as it could
# still insert what is missing at one vehicle every three seconds (``MSCalibrator::execute``), and it removes
# surplus only once the count of the whole interval is reached. A count of 500 in an hour that it must insert
# itself comes as nothing for 25 minutes and then about 850 vehicles an hour. SUMO's documentation names both
# sides: late insertion with long intervals, vehicles removed and inserted again with short ones. A counted
# interval longer than ``LONG_INTERVAL_S`` is therefore given to the calibrator in pieces of ``FLOW_PIECE_S``.
LONG_INTERVAL_S = 900
FLOW_PIECE_S = 300
WATCH_EVERY_S = 10.0  # how often a running simulation is looked at
TIME_TO_TELEPORT_S = 300.0
# What a rerouted vehicle knows: the travel times of the last ten minutes. SUMO averages over ``adaptation-steps`` intervals, 180 by default: with
# intervals of 30 s that is an hour and a half, and nobody avoids a jam that has just begun.
REROUTE_INTERVAL_S = 60
REROUTE_STEPS = 10
LOCAL_TRAFFIC = "local_traffic"  # vehicle type of those with a destination on a road for destination traffic only


def _write(root: ET.Element, path: Path) -> Path:
    tree = ET.ElementTree(root)
    ET.indent(tree, space="    ")
    tree.write(path, encoding="utf-8", xml_declaration=True)
    return path


def _counted_edges(edge_data_file: Path) -> set[str]:
    return {edge.get("id", "") for interval in ET.parse(edge_data_file).getroot() for edge in interval}


def _edge_ends(net_file: Path) -> dict[str, tuple[str, str, float, float]]:
    """From and to junction of every edge that is not inside a junction, and its heading in degrees at start and end."""
    ends = {}
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "edge":
            lane = element.find("lane")
            if element.get("function") != "internal" and element.get("from") and lane is not None:
                points = [tuple(map(float, point.split(",")[:2])) for point in lane.get("shape", "").split()]
                start, end = (math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) for a, b in (points[:2], points[-2:]))
                ends[element.get("id", "")] = (element.get("from", ""), element.get("to", ""), start, end)
            element.clear()
    return ends


def _turns_back(ends: dict[str, tuple[str, str, float, float]], first: str, second: str) -> bool:
    """A vehicle that goes back to the junction it came from. Two edges between the same two junctions are not enough: inside a large
    junction made of parts a road can go straight on that way."""
    one, two = ends.get(first), ends.get(second)
    return one is not None and two is not None and one[:2] == two[1::-1] and abs((one[3] - two[2] + 180) % 360 - 180) > TURN_BACK_DEGREES


def _comes_back(ends: dict[str, tuple[str, str, float, float]], edges: tuple[str, ...]) -> bool:
    """A route that comes back on a road in the other direction, at once or after a way round the block. The two directions of a
    road are seen where they join the same two junctions; carriageways with junctions of their own are not."""
    between: dict[tuple[str, str], list[str]] = defaultdict(list)
    for edge in edges:
        if edge in ends:
            start, stop = ends[edge][:2]
            if any(_turns_back(ends, earlier, edge) for earlier in between[stop, start]):
                return True
            between[start, stop].append(edge)
    return False


def _free_flow_seconds(net_file: Path) -> dict[str, float]:
    """The time over every edge at its speed limit."""
    seconds = {}
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "edge":
            lanes = element.findall("lane")
            if element.get("from") and lanes:
                seconds[element.get("id", "")] = float(lanes[0].get("length", 0)) / max(float(lane.get("speed", 1)) for lane in lanes)
            element.clear()
    return seconds


def _destination_roads(net_file: Path) -> set[str]:
    """Edges that only traffic with a destination there may use, by the OpenStreetMap tags the network keeps as ``param``. SUMO knows no such
    permission. The most specific of the four tags decides, as in OpenStreetMap."""
    found = set()
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "edge":
            tags = {param.get("key"): param.get("value", "") for param in element.findall("param")}
            allowed = next((tags[key] for key in ("motorcar", "motor_vehicle", "vehicle", "access") if key in tags), "")
            if element.get("from") and "destination" in allowed.split(";"):
                found.add(element.get("id", ""))
            element.clear()
    return found


def _passes_through(edges: tuple[str, ...], destination_only: set[str]) -> bool:
    """Whether a route uses a road for destination traffic only between its start and its end. At its start or its end it may."""
    others = [number for number, edge in enumerate(edges) if edge not in destination_only]
    return bool(others) and any(edge in destination_only for edge in edges[others[0]:others[-1]])


def _preferred_times(net_file: Path, *, junctions_as_roads: bool = JUNCTIONS_COST_AS_THEIR_ROADS) -> dict[str, float]:
    """The time of every edge as duarouter's ``--weights.priority-factor`` counts it: an edge of a lower road class seems slower, up to 1 + factor times.
    duarouter 1.27.1 drops its random factor when that option is set, without a word, so the preference is given as edge times instead. Without a random
    factor the ways are nearly those of the option: 1,397 of 1,401 trips between 400 drawn edges on one Hamburg network, 230 of 250 between random
    ends on another, the rest nearly equal ways. Edges inside junctions count too, with their waits: as the
    lowest class, like in duarouter, or with ``junctions_as_roads`` as the lower class of the two roads they join."""
    edges: dict[str, tuple[float, int]] = {}
    waits: dict[str, float] = {}
    joins: list[tuple[str, str, str]] = []
    for _event, element in ET.iterparse(net_file, events=("end",)):
        if element.tag == "edge":
            lanes = element.findall("lane")
            if lanes:
                speed = max(float(lane.get("speed", "0")) for lane in lanes)
                edges[element.get("id", "")] = (float(lanes[0].get("length", "0")) / max(speed, 0.1), int(element.get("priority", "-1")))
        elif element.tag == "connection" and element.get("via"):
            inside = element.get("via", "").rsplit("_", 1)[0]
            joins.append((element.get("from", ""), element.get("to", ""), inside))
            waits[inside] = (0.0 if element.get("tl") else TURNAROUND_PENALTY_S if element.get("dir") in {"t", "T"}
                             else MINOR_PENALTY_S if element.get("state") in {"m", "=", "s", "w"} else 0.0)
        if element.tag in {"edge", "junction", "tlLogic"}:
            element.clear()
    # The range stays SUMO's, with the lowest class of the junctions in it, so that no road changes its price.
    classes = [priority for _time, priority in edges.values()]
    low, span = min(classes, default=0), max(classes, default=0) - min(classes, default=0)
    if junctions_as_roads:
        lower: dict[str, int] = {}
        # A way with a stop inside the junction is two edges; the second is joined to the first, so the first comes first.
        for first, last, inside in sorted(joins, key=lambda join: join[0].startswith(":")):
            if first in edges and last in edges and inside in edges:
                joined = min(lower.get(first, edges[first][1]), edges[last][1])
                lower[inside] = min(joined, lower.get(inside, joined))
        edges.update({inside: (edges[inside][0], priority) for inside, priority in lower.items()})
    return {edge: (time + waits.get(edge, 0.0)) * (1 + PRIORITY_FACTOR * (1 - (priority - low) / span) if span else 1.0)
            for edge, (time, priority) in edges.items()}


def _weights(times: Mapping[str, float], path: Path) -> tuple[str, ...]:
    """The options that make duarouter use these edge times, at every hour."""
    root = ET.Element("meandata")
    interval = ET.SubElement(root, "interval", begin="0", end="86400", id="times")
    for edge, time in sorted(times.items()):
        ET.SubElement(interval, "edge", id=edge, traveltime=f"{time:.6g}")
    return "--weight-files", str(_write(root, path)), "--weights.expand", "true"


def _ways_between(net_file: Path, pairs: list[tuple[str, str]], destination_only: set[str], output_dir: Path, name: str, *options: str,
                  timeout_seconds: float, times: Mapping[str, float] | None = None) -> dict[tuple[str, str], tuple[str, ...]] | str:
    """duarouter's way for every pair of first and last edge, round the roads for destination traffic only where there is another one;
    its error text when it fails. ``times`` replaces the edges' own times."""
    root = ET.Element("trips")
    ET.SubElement(root, "vType", id="passenger", vClass="passenger")
    for number, (first, last) in enumerate(pairs):
        ET.SubElement(root, "trip", id=str(number), type="passenger", depart=str(number), attrib={"from": first, "to": last})
    trips, found = _write(root, output_dir / f"{name}.trips.xml"), output_dir / f"{name}.rou.xml"
    if destination_only or times:
        known = {**(times or {}), **dict.fromkeys(destination_only, DESTINATION_ONLY_S)}
        options = (*options, *_weights(known, output_dir / f"{name}.weights.xml"))
    routed = run_command(["duarouter", "-n", str(net_file), "--route-files", str(trips), "-o", str(found), *options, "--ignore-errors", "true",
                          "--no-warnings", "true", "--no-step-log", "true"], cwd=output_dir, timeout_seconds=timeout_seconds)
    if routed.status != "pass" or not found.is_file():
        return (routed.stderr or routed.error)[-800:]
    return {pairs[number]: edges for number, edges in _numbered_routes(found).items()}


def close_destination_roads(net_file: Path, demand_files: list[Path], run_dir: Path, *, timeout_seconds: float) -> dict[str, Any]:
    """Keep rerouted vehicles off the roads for destination traffic only. SUMO's rerouting knows permissions of vehicle classes and nothing else, and
    leads vehicles through such a road when it is faster. So these roads are closed to class ``passenger`` while the simulation runs, and a
    vehicle that starts or ends there, or has no other way, gets class ``private``. That class is used only when it may drive exactly where
    ``passenger`` may. Returns the ``additional`` file, the demand with the types, and how many vehicles got one; ``additional`` is None
    when there is nothing to close, with the reason."""
    closed = _destination_roads(net_file)
    if not closed:
        return {"additional": None, "demand": demand_files, "reason": "no_road_for_destination_traffic_only"}
    for _event, lane in ET.iterparse(net_file, events=("end",)):
        if lane.tag == "lane":
            allowed, forbidden = (lane.get("allow") or "").split(), (lane.get("disallow") or "").split()
            open_to = {name: name in allowed or "all" in allowed if allowed else not {name, "all"} & set(forbidden) for name in ("passenger", "private")}
            if open_to["passenger"] != open_to["private"]:
                return {"additional": None, "demand": demand_files, "reason": "class_private_has_other_permissions_than_passenger"}
        elif lane.tag == "edge":
            lane.clear()
    through = sorted({(edges[0], edges[-1]) for file in demand_files for edges in _route_edges(file) if _passes_through(edges, closed)})
    legal = _ways_between(net_file, through, closed, run_dir, "legal", timeout_seconds=timeout_seconds) if through else {}
    if isinstance(legal, str):
        return {"error": legal}
    no_other_way = {pair for pair in through if pair not in legal or _passes_through(legal[pair], closed)}
    counts, demand = Counter(), []
    for file in demand_files:
        typed = run_dir / f"typed-{Path(file).name}"
        with typed.open("w", encoding="utf-8") as out:
            out.write("<routes>\n")
            for _event, vehicle in ET.iterparse(file, events=("end",)):
                if vehicle.tag != "vehicle":
                    continue
                edges = tuple((vehicle.find("route").get("edges") or "").split())
                if edges[0] in closed or edges[-1] in closed or (edges[0], edges[-1]) in no_other_way:
                    vehicle.set("type", LOCAL_TRAFFIC)
                    counts["vehicles_with_a_destination_there"] += 1
                elif _passes_through(edges, closed):
                    counts["vehicles_led_round"] += 1
                out.write(ET.tostring(vehicle, encoding="unicode").strip() + "\n")
                vehicle.clear()
            out.write("</routes>\n")
        demand.append(typed)
    root = ET.Element("additional")
    ET.SubElement(root, "vType", id=LOCAL_TRAFFIC, vClass="private")
    interval = ET.SubElement(ET.SubElement(root, "rerouter", id="destination_only", edges=min(closed), probability="0"),
                             "interval", begin="0", end="1000000")
    for edge in sorted(closed):
        ET.SubElement(interval, "closingReroute", id=edge, disallow="passenger")
    return {"additional": _write(root, run_dir / "destination-roads.add.xml"), "demand": demand, "reason": "", "roads": len(closed),
            **{key: counts[key] for key in ("vehicles_with_a_destination_there", "vehicles_led_round")}}


def _direct_routes(net_file: Path, ends: dict[str, tuple[str, str, float, float]], routes: dict[tuple[str, ...], int], counted: set[str],
                   output_dir: Path, *, timeout_seconds: float) -> dict[str, Any]:
    """The routes without a detour: at most ``DETOUR_LIMIT`` times the fastest way between their ends, never back on a road
    in the other direction, and not through a road for destination traffic only. routeSampler takes the vehicles a counted road needs from any candidate, also from the few that
    wander, and can send hundreds an hour round one block. A counted edge that would lose its last route keeps the quickest
    of them; the report names the edge and how many times the fastest way that route takes."""
    seconds, destination_only = _free_flow_seconds(net_file), _destination_roads(net_file)
    fastest = _ways_between(net_file, sorted({(edges[0], edges[-1]) for edges in routes}), destination_only, output_dir, "fastest",
                            timeout_seconds=timeout_seconds)
    if isinstance(fastest, str):
        return {"error": fastest}

    def drive(edges: tuple[str, ...]) -> float:
        return sum(seconds[edge] for edge in edges)

    quickest = {pair: drive(edges) for pair, edges in fastest.items()}
    detour = {edges: drive(edges) / quickest[edges[0], edges[-1]] if quickest.get((edges[0], edges[-1])) else 1.0 for edges in routes}
    long = {edges for edges in routes if detour[edges] > DETOUR_LIMIT + 1e-9}
    back = {edges for edges in routes if _comes_back(ends, edges)}
    through = {edges for edges in routes if _passes_through(edges, destination_only)}
    kept = {edges: count for edges, count in routes.items() if edges not in long and edges not in back and edges not in through}
    kept_for = {}
    for edge in sorted(counted - {edge for edges in kept for edge in edges}):
        if only := [edges for edges in routes if edge in edges]:
            best = min(only, key=lambda edges: (drive(edges), edges))
            kept[best] = routes[best]
            kept_for[edge] = round(detour[best], 2)
    return {"routes": kept, "report": {"limit": DETOUR_LIMIT, "left_out_too_long": len(long), "left_out_coming_back": len(back - long),
                                        "left_out_through_destination_only_roads": len(through - long - back),
                                        "counted_edges_kept_with_a_detour": kept_for}}


def _numbered_routes(route_file: Path) -> dict[int, tuple[str, ...]]:
    found = {}
    for _event, element in ET.iterparse(route_file, events=("end",)):
        if element.tag == "vehicle":
            route = element.find("route")
            if route is not None:
                found[int(element.get("id", "0"))] = tuple((route.get("edges") or "").split())
            element.clear()
    return found


def vehicle_routes(route_file: Path) -> Iterator[tuple[str | None, tuple[str, ...]]]:
    """The departure and edges of each vehicle in file order, with inline or named routes."""
    named: dict[str, tuple[str, ...]] = {}
    for _event, element in ET.iterparse(route_file, events=("end",)):
        if element.tag == "route" and element.get("id"):
            named[element.get("id", "")] = tuple((element.get("edges") or "").split())
        elif element.tag == "vehicle":
            inner = element.find("route")
            edges = named.get(element.get("route", "")) if inner is None else tuple((inner.get("edges") or "").split())
            yield element.get("depart"), edges or ()
            element.clear()


def _route_edges(route_file: Path) -> list[tuple[str, ...]]:
    return [edges for _, edges in vehicle_routes(route_file) if edges]


def sample_route_usage(*, net_file: Path, edge_data_file: Path, output_dir: Path, begin: int, end: int,
                       interval: int, seed: int = 42, timeout_seconds: float = 3600.0,
                       one_step: bool = False) -> dict[str, Any]:
    """Routes fitted to the edge counts by randomTrips and a two-step routeSampler; nothing is simulated.

    ``one_step`` leaves out the first step, the preference for routes over several counted edges. That step gives fewer
    vehicles for the same counts, and too few on the roads between the counters: at 39 Hamburg stations left out in
    turn the hourly error of the route volumes is 56 % with it and 46 % without (five seeds).
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    sampler = resolve_route_sampler_script()
    trips_script = None if sampler is None else sampler.with_name("randomTrips.py")
    if sampler is None or trips_script is None or not trips_script.is_file():
        return {"status": "blocked", "reason": "routeSampler.py or randomTrips.py was not found"}
    env = {**os.environ, "DUAROUTER_BINARY": resolve_sumo_program("duarouter")}
    random_routes = output_dir / "random.rou.xml"
    trips = output_dir / "random.trips.xml"
    drawn = run_command(
        [sys.executable, str(trips_script), "-n", str(net_file), "-b", "0", "-e", str(RANDOM_TRIPS), "-p", "1",
         "--seed", str(seed), "--vehicle-class", "passenger", "--fringe-factor", "20", "--min-distance", "400", "-L",
         "-o", str(trips)], cwd=output_dir, timeout_seconds=timeout_seconds, env=env)
    if drawn.status != "pass" or not trips.is_file():
        return {"status": "blocked", "reason": "randomTrips failed", "error": (drawn.stderr or drawn.error)[-800:]}
    # Fastest paths on an empty network cut through side streets; counted traffic keeps to the main roads.
    # An edge of a higher road class counts as faster, and the random factor gives trips between the same ends different ways.
    times = _preferred_times(net_file)
    drawing = ("--seed", str(seed), "--weights.random-factor", f"{RANDOM_FACTOR:g}", "--remove-loops", "true")
    routed = run_command(
        ["duarouter", "-n", str(net_file), "--route-files", str(trips), "-o", str(random_routes), *drawing,
         *_weights(times, output_dir / "random.weights.xml"), "--ignore-errors", "true", "--no-warnings", "true", "--no-step-log", "true"],
        cwd=output_dir, timeout_seconds=timeout_seconds)
    if routed.status != "pass" or not random_routes.is_file():
        return {"status": "blocked", "reason": "duarouter failed", "error": (routed.stderr or routed.error)[-800:]}
    counted = _counted_edges(edge_data_file)
    ends = _edge_ends(net_file)
    crossing: dict[tuple[str, ...], int] = {}
    turned_back = 0
    drawn_routes, rerouted = list(_route_edges(random_routes)), 0
    destination_only = _destination_roads(net_file)
    # A trip whose drawn way passes a road for destination traffic only is not lost: its driver takes the legal way round.
    closed = sorted({(edges[0], edges[-1]) for edges in drawn_routes if _passes_through(edges, destination_only)})
    if closed:
        legal = _ways_between(net_file, closed, destination_only, output_dir, "legal", *drawing, timeout_seconds=timeout_seconds, times=times)
        if isinstance(legal, str):
            return {"status": "blocked", "reason": "duarouter failed on the ways round closed roads", "error": legal}
        for number, edges in enumerate(drawn_routes):
            way = legal.get((edges[0], edges[-1])) if _passes_through(edges, destination_only) else None
            if way and not _passes_through(way, destination_only):
                drawn_routes[number] = way
                rerouted += 1
    for edges in drawn_routes:
        # A fastest path between two random border edges may turn around inside the network; traffic that
        # crosses a counter does not, and a turning vehicle blocks the lane it waits in.
        if any(_turns_back(ends, first, second) for first, second in zip(edges, edges[1:])):
            turned_back += edges not in crossing
            continue
        crossing.setdefault(edges, len(counted & set(edges)))
    direct = _direct_routes(net_file, ends, crossing, counted, output_dir, timeout_seconds=timeout_seconds)
    if "error" in direct:
        return {"status": "blocked", "reason": "duarouter failed on the fastest ways", "error": direct["error"]}
    crossing = direct["routes"]

    def candidates(name: str, at_least: int, power: int) -> tuple[Path, int]:
        root = ET.Element("routes")
        kept = 0
        for number, (edges, count) in enumerate(crossing.items()):
            if count >= at_least:
                ET.SubElement(root, "route", id=f"r{number}", edges=" ".join(edges), probability=str(count ** power))
                kept += 1
        return _write(root, output_dir / name), kept

    # Counts leave open how many vehicles there are: one vehicle over three counted edges and three vehicles over
    # one each give the same counts. Routes over several counted edges are fitted first, so the fewer vehicles.
    several, several_count = (None, 0) if one_step else candidates("routes-several-counts.rou.xml", SEVERAL_COUNTED_EDGES, 2)
    every, every_count = candidates("routes-any-count.rou.xml", 1, 0)
    if not every_count:
        return {"status": "blocked", "reason": "no_random_route_crosses_a_counted_edge", "random_routes": len(crossing)}
    window = ["--begin", str(begin), "--end", str(end), "--interval", str(interval), "--seed", str(seed), "--weighted"]
    steps = []
    counts_file, attribute = edge_data_file, "count"
    for number, (routes, kept) in enumerate(((several, several_count), (every, every_count)), start=1):
        if not kept:
            continue
        demand, mismatch = output_dir / f"sampled-{number}.rou.xml", output_dir / f"mismatch-{number}.xml"
        fitted = run_command(
            [sys.executable, str(sampler), "-r", str(routes), "--edgedata-files", str(counts_file),
             "--edgedata-attribute", attribute, "--mismatch-output", str(mismatch), "-o", str(demand),
             "--prefix", f"s{number}_", *window], cwd=output_dir, timeout_seconds=timeout_seconds, env=env)
        if fitted.status != "pass" or not demand.is_file() or not mismatch.is_file():
            return {"status": "blocked", "reason": f"routeSampler step {number} failed",
                    "error": (fitted.stderr or fitted.error)[-800:]}
        steps.append({"routes": kept, "demand": demand, "mismatch": mismatch})
        counts_file, attribute = mismatch, "deficit"
    unmet = sum(abs(float(edge.get("deficit") or 0)) for interval_ in ET.parse(steps[-1]["mismatch"]).getroot()
                for edge in interval_)
    total = sum(float(edge.get("count") or 0) for interval_ in ET.parse(edge_data_file).getroot() for edge in interval_)
    driven = [edges for step in steps for edges in _route_edges(step["demand"])]
    crossings = sum(len(counted & set(edges)) for edges in driven)
    return {"status": "measured" if driven else "blocked", "reason": "" if driven else "routeSampler chose no vehicle",
            "random_routes": len(crossing), "random_routes_turning_back_left_out": turned_back,
            "detours": {**direct["report"], "rerouted_round_destination_only_roads": rerouted},
            "routes_over_several_counted_edges": several_count,
            "routes_over_a_counted_edge": every_count, "vehicles": len(driven),
            "counted_crossings_per_vehicle": round(crossings / len(driven), 3) if driven else None,
            "unmet_count": unmet, "constraint_match_fraction": round(1 - unmet / total, 4) if total else None,
            "demand_files": [str(step["demand"]) for step in steps], "driven": driven}


def flow_pieces(first: int, last: int, count: int) -> list[tuple[int, int, int]]:
    """(begin, end, vehicles) of the flows of one counted interval: one, or pieces whose vehicles add up to ``count``."""
    pieces = (last - first) // FLOW_PIECE_S if last - first > LONG_INTERVAL_S else 1
    return [(first + (last - first) * number // pieces, first + (last - first) * (number + 1) // pieces,
             count * (number + 1) // pieces - count * number // pieces) for number in range(pieces)]


def _shortest_lanes(net_file: Path) -> dict[str, float]:
    lengths = {}
    for _, node in ET.iterparse(net_file):
        if node.tag == "edge" and node.get("from"):
            lengths[node.attrib["id"]] = min(float(lane.attrib["length"]) for lane in node.findall("lane"))
        if node.tag != "lane":
            node.clear()
    return lengths


def _start_position(lane_length: float, car_length: float) -> str:
    """Where the front of an inserted vehicle starts: just short of one car length, so that its back is still before the
    lane and a loop at the very start of the lane sees it pass. SUMO's own choice has the back 0.1 m inside the lane."""
    return f"{min(car_length - 0.1, max(0.0, lane_length - 0.1)):g}"


def write_calibrators(*, net_file: Path, driven: list[tuple[str, ...]], constraints: dict[tuple[int, int, str], int],
                      output_file: Path, log_name: str = "calibrators.xml", jam_threshold: float = JAM_THRESHOLD,
                      vehicle_type: dict[str, float] | None = None) -> dict[str, Any]:
    """One calibrator per counted edge with the counted flow of each interval and the fitted routes onward.

    ``constraints`` maps (begin, end, edge) to a count. An interval without a count gets no flow: the calibrator
    leaves the edge alone then. An edge no fitted route crosses gets no calibrator and is named in the result.
    A long counted interval is written as several flows (``flow_pieces``).
    ``jam_threshold`` is the calibrators' ``jamThreshold``: 0 (default) never deletes a queued vehicle, a value
    up to 1 deletes the vehicles that enter while a lane is that much slower than its limit and full to its start.
    ``vehicle_type`` holds ``length``, ``minGap`` and ``sigma`` of the car that is inserted (``twin_vehicle_type``);
    None keeps SUMO's default car. Every inserted vehicle starts where a loop at the start of the lane sees it
    (``_start_position``).
    """
    counted = {edge_id for _begin, _end, edge_id in constraints}
    onward: dict[str, Counter[tuple[str, ...]]] = defaultdict(Counter)
    for edges in driven:
        for index, edge_id in enumerate(edges):
            if edge_id in counted:
                onward[edge_id][edges[index:]] += 1
    root = ET.Element("additional")
    if vehicle_type:
        ET.SubElement(root, "vType", id=VEHICLE_TYPE_ID, **{key: f"{value:g}" for key, value in sorted(vehicle_type.items())})
    typed = {"type": VEHICLE_TYPE_ID} if vehicle_type else {}
    car_length = float((vehicle_type or {}).get("length", DEFAULT_LENGTH_M))
    lengths = _shortest_lanes(net_file)
    for edge_id in sorted(onward):
        distribution = ET.SubElement(root, "routeDistribution", id=f"onward_{edge_id}")
        for edges, vehicles in onward[edge_id].most_common():
            ET.SubElement(distribution, "route", edges=" ".join(edges), probability=str(vehicles))
    for edge_id in sorted(onward):
        calibrator = ET.SubElement(root, "calibrator", id=f"cal_{edge_id}", edge=edge_id, pos="0", output=log_name,
                                   jamThreshold=f"{jam_threshold:g}")
        for (first, last, constrained), count in sorted(constraints.items()):
            if constrained == edge_id:
                for begin, end, vehicles in flow_pieces(first, last, count):
                    ET.SubElement(calibrator, "flow", begin=str(begin), end=str(end),
                                  vehsPerHour=f"{vehicles * 3600 / (end - begin):.2f}", route=f"onward_{edge_id}",
                                  departSpeed="max", departLane="best",
                                  departPos=_start_position(lengths[edge_id], car_length), **typed)
    result = {"file": str(output_file), "calibrated_edges": sorted(onward),
              "counted_edges_without_route": sorted(counted - set(onward)),
              "routes_onward": sum(len(routes) for routes in onward.values())}
    _write(root, output_file)
    return result


def calibrator_shortfall(log_file: Path, constraints: dict[tuple[int, int, str], int]) -> list[dict[str, Any]]:
    """Per calibrated edge: counted vehicles, vehicles that passed, inserted and removed ones; largest shortfall first.

    ``passed`` is the calibrator's own count: the vehicles that came onto its edge, from upstream or inserted,
    and that it did not delete. ``removed`` vehicles arrived from upstream beyond the count. ``cleared`` vehicles
    entered while the calibrator held the edge for jammed and were deleted (none with ``jam_threshold`` 0); they
    count towards its target, so they are not replaced, and a loop near the start of the edge has counted them
    already. ``not_inserted`` is the rest of the shortfall: flow the calibrator could not put on the edge because
    the start of its lanes was occupied, which points at the junction downstream.
    """
    until = max((last for _first, last, _edge in constraints), default=0)  # of a run that was stopped early: its complete part
    asked: dict[str, int] = defaultdict(int)
    begins: dict[str, list[int]] = defaultdict(list)
    for (first, _last, edge_id), count in sorted(constraints.items()):
        asked[edge_id] += count
        begins[edge_id].append(first)
    passed_in: dict[tuple[str, int], int] = defaultdict(int)  # by counted interval, whatever its pieces
    seen: dict[str, dict[str, int]] = defaultdict(
        lambda: {"passed": 0, "inserted": 0, "removed": 0, "cleared": 0, "not_inserted": 0})
    full: dict[str, int] = defaultdict(int)
    for _event, element in ET.iterparse(log_file, events=("end",)):
        if element.tag != "interval" or float(element.get("begin") or 0) >= until:
            continue
        edge_id = (element.get("id") or "")[4:]
        row = seen[edge_id]
        row["passed"] += int(float(element.get("nVehContrib") or 0))
        row["inserted"] += int(float(element.get("inserted") or 0))
        row["removed"] += int(float(element.get("removed") or 0))
        row["cleared"] += int(float(element.get("cleared") or 0))
        # The calibrator inserts while passed + cleared is below the target of the interval (MSCalibrator::execute).
        wished = int(float(element.get("aspiredFlow") or 0)
                     * (float(element.get("end") or 0) - float(element.get("begin") or 0)) / 3600 + 0.5)
        row["not_inserted"] += max(0, wished - int(float(element.get("nVehContrib") or 0))
                                   - int(float(element.get("cleared") or 0)))
        at = bisect_right(begins[edge_id], float(element.get("begin") or 0)) - 1
        if at >= 0:
            passed_in[(edge_id, begins[edge_id][at])] += int(float(element.get("nVehContrib") or 0))
        element.clear()
    for (first, _last, edge_id), count in constraints.items():
        if passed_in[(edge_id, first)] < 0.9 * count:
            full[edge_id] += 1
    empty = {"passed": 0, "inserted": 0, "removed": 0, "cleared": 0, "not_inserted": 0}
    rows = [{"edge_id": edge_id, "counted": asked.get(edge_id, 0), **seen.get(edge_id, empty),
             "shortfall": asked.get(edge_id, 0) - seen.get(edge_id, empty)["passed"],
             "shortfall_share": round(1 - seen.get(edge_id, empty)["passed"] / asked[edge_id], 4) if asked.get(edge_id) else None,
             "intervals_below_90_percent": full.get(edge_id, 0)} for edge_id in sorted(seen.keys() | asked.keys())]
    return sorted(rows, key=lambda row: -row["shortfall"])


def run_calibrated(*, net_file: Path, run_dir: Path, additional_files: list[Path], begin: int, end: int,
                   step_length: float = 1.0, seed: int = 42, time_to_teleport_s: float = TIME_TO_TELEPORT_S,
                   sumo_binary: str = "sumo", sumo_options: tuple[str, ...] = (),
                   timeout_seconds: float = 3600.0, reroute_period_s: float | None = None,
                   route_files: tuple[Path, ...] = (), counts_end: int | None = None,
                   stop_at_gridlock: bool = False, second_zero: int = 0) -> dict[str, Any]:
    """Run SUMO from a configuration in ``run_dir`` whose only vehicles come from the calibrators, or are those of
    ``route_files``.

    ``reroute_period_s`` lets every vehicle look for the fastest path to its destination that often (SUMO's
    rerouting device). The fitted routes follow fastest paths on an empty network and can send most vehicles of
    a counted edge into one street; with a period shorter than a trip they leave a queue for another path.

    While it runs, ``twin_watch`` says on stderr how far it is and when it stands still; with ``stop_at_gridlock`` it stops
    then; ``second_zero`` is the time of day of second 0 (``twin_report.clock``). A run ended by that or by the time limit is ``blocked`` with ``simulated_until_s``, and what it wrote is complete up to
    that time.
    """
    (run_dir / "demand.rou.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<routes/>\n', encoding="utf-8")
    rerouting = "" if reroute_period_s is None else (
        '    <routing>\n        <device.rerouting.probability value="1"/>\n'
        f'        <device.rerouting.period value="{reroute_period_s:g}"/>\n'
        f'        <device.rerouting.adaptation-interval value="{REROUTE_INTERVAL_S}"/>\n'
        f'        <device.rerouting.adaptation-steps value="{REROUTE_STEPS}"/>\n    </routing>\n')
    config = run_dir / "twin.sumocfg"
    config.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<configuration>\n    <input>\n'
        f'        <net-file value="{net_file}"/>\n'
        f'        <route-files value="{",".join(["demand.rou.xml", *map(str, route_files)])}"/>\n'
        f'        <additional-files value="{",".join(path.name for path in additional_files)}"/>\n    </input>\n'
        '    <output>\n        <statistic-output value="statistics.xml"/>\n'
        '        <summary-output value="summary.xml"/>\n        <summary-output.period value="' f'{SUMMARY_PERIOD_S}' '"/>\n'
        '        <collision-output value="collisions.xml"/>\n    </output>\n    <time>\n'
        f'        <begin value="{begin}"/>\n        <end value="{end}"/>\n'
        f'        <step-length value="{step_length:g}"/>\n    </time>\n    <processing>\n'
        f'        <time-to-teleport value="{time_to_teleport_s:g}"/>\n'
        '        <collision.check-junctions value="true"/>\n    </processing>\n    <report>\n'
        '        <duration-log.statistics value="true"/>\n        <no-step-log value="true"/>\n'
        '        <log value="sumo.log"/>\n    </report>\n'
        f'    <random_number>\n        <seed value="{seed}"/>\n    </random_number>\n{rerouting}</configuration>\n',
        encoding="utf-8")
    result = run_command([sumo_binary, "-c", config.name, *sumo_options], cwd=run_dir, timeout_seconds=timeout_seconds,
                         watch=RunWatch(run_dir, begin=begin, end=end, counts_end=counts_end, stop_at_gridlock=stop_at_gridlock,
                                        second_zero=second_zero),
                         watch_every_seconds=WATCH_EVERY_S, grace_seconds=60.0)
    statistics = run_dir / "statistics.xml"
    early: dict[str, Any] = {}
    if result.status in {"timeout", "stopped"}:
        steps = summary_steps(run_dir / "summary.xml", unfinished=True)
        until = steps[-1].time if steps else float(begin)
        limit = result.status == "timeout"
        early = {"status": "blocked", "reason": "time_limit_reached" if limit else result.error, "config": str(config),
                 "message": (f"time limit of {timeout_seconds:g} s reached" if limit else "stopped at gridlock")
                 + f" at simulated time {clock(until, second_zero)} of {clock(end, second_zero)}"}
        if not statistics.is_file():  # killed before it closed its files
            return early
        early["simulated_until_s"] = until
    elif result.status != "pass" or not statistics.is_file():
        errors = [line for line in result.stderr.splitlines() if line.startswith("Error")]
        return {"status": "blocked", "reason": "sumo_failed", "config": str(config),
                "error": "\n".join(errors)[:800] or (result.stderr or result.error)[-800:]}
    root = ET.parse(statistics).getroot()

    def numbers(tag: str) -> dict[str, float]:
        element = root.find(tag)
        return {} if element is None else {key: float(value) for key, value in element.attrib.items()}

    vehicles = numbers("vehicles")
    return {"status": "measured", "config": str(config),
            "vehicles": {key: int(value) for key, value in vehicles.items()},
            "teleports": int(numbers("teleports").get("total", 0)),
            "collisions": int(numbers("safety").get("collisions", 0)),
            "emergency_braking": int(numbers("safety").get("emergencyBraking", 0)),
            "trip_statistics": numbers("vehicleTripStatistics"), **early}
