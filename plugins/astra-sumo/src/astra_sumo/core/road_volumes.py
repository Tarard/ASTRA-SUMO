"""The daily and hourly volume of every road: the best known value, its source, and what the simulation carries there.

A twin carries its counted roads; on the others its volume follows the routes that were drawn. So the table names what is
known without the simulation, in this order: the count of the day, a volume measured there in an earlier year, a volume
from a table that a model made, the mean of the counted sections of the road class. ``RANGES`` says how far each source was from the
truth, and the table marks where the simulated volume lies outside.
"""

from __future__ import annotations

import csv
import math
import statistics
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .detector_demand import write_csv
from .twin_report import MIN_SECTIONS_PER_CLASS, _straight_on, corridor_of, road_class, road_of

HOURS = 24
SOURCES_DISAGREE = "the_sources_disagree"
# True daily volume over the volume of the source, 10th and 90th percentile, against ordinary Tuesdays of November and December 2026
# (docs/experiment-log.md). A measured volume by the years it is older than the counts; one older still is not used.
RANGES = {
    "counted on the day": (0.94, 1.13),  # another Tuesday one or two weeks apart, 74 counters in Hamburg and Paris
    "measured 0 to 3 years before": (0.73, 1.25),  # 102 values: half of a two-way yearly value of Hamburg's gauges against one direction
    "measured 4 to 7 years before": (0.68, 1.40),  # 144 values, the same way
    "model": (0.46, 1.38),  # Hamburg's map of 2019, per direction: the wider side of 33 stations and 59 junction counts
    "road class": (0.52, 1.60),  # 72 counters left out in turn and 70 junction counts, Hamburg and Paris
}
MEASURED_YEARS = ((3, "measured 0 to 3 years before"), (7, "measured 4 to 7 years before"))
TABLE_REACH_M = 22.0  # a road of the volume table lies this near to the edges it describes
ROAD_REACH_M = 600.0  # how far a road is followed to see whether it has another direction
WIDE_REACH_M = 100.0  # an opposite road of the same class within this reach may be the other direction, or another street
LANE_VOLUME_PER_DAY = 20000.0  # more than a city lane carries: 1800 an hour at half green, all day long, is 21,600
CARRIAGEWAY_REACH_M = 40.0  # the other direction of a divided road lies this near
NEAR_HELD_OUT_M = 150.0  # a measured point this near to a held-out section counts the same traffic
PARALLEL = 0.9  # cosine of the angle between two lines that run the same way
ARM_ANGLE_DEG = 45.0  # the road of a counted junction arm leaves the junction within this of the arm: tables name eight directions
ARM_RING_M = (24.0, 60.0)  # where a road leads is read this far from the middle: nearer lies the junction, farther the road may bend
NO_ROAD_ON_THE_ARM = "no_road_on_the_counted_arm"
TUNNEL_AND_SURFACE = "one_volume_for_a_tunnel_and_the_road_above"


def _lanes(edge: Any) -> int:
    return sum(1 for lane in edge.getLanes() if lane.allows("passenger"))


def _direction(line: Any, along: float) -> tuple[float, float]:
    first, last = line.interpolate(max(0.0, along - 3)), line.interpolate(min(line.length, along + 3))
    length = math.hypot(last.x - first.x, last.y - first.y) or 1.0
    return (last.x - first.x) / length, (last.y - first.y) / length


def _in_tunnel(edge: Any) -> bool:
    return edge.getParam("tunnel", "no") not in {"no", "building_passage"}


def _bearing(middle: Any, place: Any) -> float:
    return math.degrees(math.atan2(place.x - middle.x, place.y - middle.y)) % 360


def _apart(one: float, other: float) -> float:
    return abs((one - other + 180) % 360 - 180)


def _leads_to(lines: Sequence[Any], middle: Any, mark: Any) -> float | None:
    """The bearing from the middle of a junction to a road outside it, on the side of the mark; None for a piece inside the junction."""
    ring = [place for line in lines for place in (line.interpolate(4.0 * step) for step in range(int(line.length // 4) + 1))
            if ARM_RING_M[0] <= place.distance(middle) <= ARM_RING_M[1]]
    nearest = [math.radians(_bearing(middle, place)) for place in sorted(ring, key=mark.distance)[:6]]
    return math.degrees(math.atan2(sum(map(math.sin, nearest)), sum(map(math.cos, nearest)))) % 360 if nearest else None


def _same_flow(net: Any, edge: str) -> set[str]:
    """The edges that carry the traffic of an edge and no other. ``road_of`` alone also follows a side street into the main road
    it can only join: that road has other feeders."""
    return {edge, *(other for other in road_of(net, edge) if edge in road_of(net, other))}


def volumes_by_edge(net: Any, table: Path, *, without_stations: Collection[str] = (),
                    away_from: Collection[str] = (), counts_year: int | None = None,
                    not_used: dict[str, str] | None = None) -> dict[str, tuple[float, str, str]]:
    """Vehicles a day of each edge from a table of volumes per road, the kind of source, a key of ``RANGES``, and its
    name with the year.

    Columns: ``geometry`` (WKT, lon lat), ``directions`` (``both``: the volume is the sum of both directions, ``along``:
    of the drawn one), ``vehicles_per_day`` and optionally ``stations`` (the counting stations a volume comes from; a row
    that names one of ``without_stations`` is left out), ``kind`` and ``year``: a row of kind ``measured`` is judged by
    its age in ``counts_year`` (``MEASURED_YEARS``), every other one is a ``model``. Two parallel lines of a divided road each repeat the total, so
    an edge gets half of it when its road has another direction: beside the edge, or beside at least half of the straight
    road before and behind it, for the opposite side can be cut off at the border or lie far off. A one-way street keeps the
    whole volume. Where only a farther road of the same class runs the other way it cannot be told, and where a volume is
    more than the lanes carry it cannot be right: such an edge gets none, and ``not_used`` receives the reason. A point is a count at one place: it
    holds for the nearest road up to the next junctions, goes before a line there. The nearest road beside a junction is often the crossing
    one, so a table of counted junction arms can say more: ``junction`` (one name for all its arms) and ``middle`` (WKT point), with
    ``geometry`` on the side of the arm. The count then holds for the nearest road that leaves the junction on this arm and on no
    other one of the table, and not for a tunnel below; without such a road it is left out and ``not_used`` says so. One volume for a tunnel
    and the road above it together, a line along both or an arm with a ramp on it, goes to neither. No edge on the corridor of the edges
    ``away_from`` gets a volume, in either direction, and no point within ``NEAR_HELD_OUT_M`` of them is read: a map made
    with counts knows the traffic there. Roads below tertiary are left out: a parallel side street would get
    the volume of the main road.
    """
    from shapely import wkt
    from shapely.geometry import LineString, Point
    from shapely.strtree import STRtree

    roads, points_counted = [], []
    arms: dict[str, list[float]] = defaultdict(list)
    held_out = [LineString(net.getEdge(edge).getShape()) for edge in away_from if net.hasEdge(edge)]
    with table.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["directions"] not in {"both", "along"}:
                raise ValueError(f"directions must be both or along, not {row['directions']!r}")
            shape = wkt.loads(row["geometry"])
            arm = None
            if row.get("junction") and row.get("middle"):
                middle = wkt.loads(row["middle"])
                middle = Point(net.convertLonLat2XY(middle.x, middle.y))
                arm = row["junction"], middle, _bearing(middle, Point(net.convertLonLat2XY(shape.x, shape.y)))
                arms[arm[0]].append(arm[2])
            if set((row.get("stations") or "").split()) & set(without_stations):
                continue
            source = "model"
            if row.get("kind") == "measured":
                if counts_year is None:
                    raise ValueError("counts_year is needed: a measured volume is judged by its age")
                age = max(0, counts_year - int(row["year"]))
                source = next((name for years, name in MEASURED_YEARS if age <= years), "")
                if not source:
                    continue
            origin = " ".join(text for text in (row.get("source"), row.get("year")) if text)
            volume = float(row["vehicles_per_day"])
            if not math.isfinite(volume) or volume < 0:
                raise ValueError("vehicles_per_day must be a number of vehicles; leave a road without a volume out")
            if shape.geom_type == "Point":
                if row["directions"] != "both":
                    raise ValueError("a point has no drawn direction: directions must be both")
                place = Point(net.convertLonLat2XY(shape.x, shape.y))
                if all(line.distance(place) > NEAR_HELD_OUT_M for line in held_out):
                    points_counted.append((place, volume, source, origin, arm))
                continue
            line = LineString([net.convertLonLat2XY(*point[:2]) for point in shape.coords])
            roads.append((line, volume, row["directions"] == "both", source, origin))
    if not roads and not points_counted:
        return {}
    shapes = {edge.getID(): LineString(edge.getShape()) for edge in net.getEdges()
              if _lanes(edge) and road_class(edge) != "other"}
    names = list(shapes)
    near = STRtree([shapes[name] for name in names])

    def opposite(edge: str, at: Any, reach_m: float) -> list[str]:
        ahead = _direction(shapes[edge], shapes[edge].project(at))
        others = [(names[index], _direction(shapes[names[index]], shapes[names[index]].project(at)))
                  for index in near.query(at.buffer(reach_m)) if shapes[names[index]].distance(at) <= reach_m]
        return sorted((name for name, back in others if ahead[0] * back[0] + ahead[1] * back[1] < -PARALLEL),
                      key=lambda name: shapes[name].distance(at))

    beside: dict[str, bool] = {}

    def has_side(edge: str) -> bool:
        if edge not in beside:
            beside[edge] = bool(opposite(edge, shapes[edge].interpolate(0.5, normalized=True), CARRIAGEWAY_REACH_M))
        return beside[edge]

    before: dict[str, list[str]] = defaultdict(list)
    after = {edge: [name for _, name in _straight_on(net, edge, ROAD_REACH_M) if name in shapes] for edge in shapes}
    for edge, others in after.items():
        for other in others:
            before[other].append(edge)

    def directions(edge: str) -> int:
        """2 when the road of the edge has another direction, 1 for a one-way street, 0 when it cannot be told."""
        if has_side(edge):
            return 2
        road = {*after[edge], *before[edge]} - {edge}
        length = sum(shapes[name].length for name in road)
        if length and sum(shapes[name].length for name in road if has_side(name)) >= 0.5 * length:
            return 2
        far = opposite(edge, shapes[edge].interpolate(0.5, normalized=True), WIDE_REACH_M)
        return 0 if any(road_class(net.getEdge(name)) == road_class(net.getEdge(edge)) for name in far) else 1

    doubts = {} if not_used is None else not_used
    volumes: dict[str, tuple[float, str, str]] = {}
    tree = STRtree([road[0] for road in roads])
    found = {}
    for edge, line in shapes.items() if roads else ():
        points = max(3, int(line.length // 10))
        votes: Counter[int] = Counter()
        for number in range(points):
            along = (number + 0.5) / points * line.length
            point, ahead, nearest = line.interpolate(along), _direction(line, along), None
            for index in tree.query(point.buffer(TABLE_REACH_M)):
                road, _volume, both, _source, _origin = roads[index]
                other = _direction(road, road.project(point))
                cosine = ahead[0] * other[0] + ahead[1] * other[1]
                distance = road.distance(point)
                if (distance <= TABLE_REACH_M and (abs(cosine) if both else cosine) > PARALLEL
                        and (nearest is None or distance < nearest[0])):
                    nearest = (distance, int(index))
            if nearest:
                votes[nearest[1]] += 1
        if votes and votes.most_common(1)[0][1] >= 0.5 * points:
            found[edge] = votes.most_common(1)[0][0]
    below = {edge: _in_tunnel(net.getEdge(edge)) for edge in found}

    def stacked(edge: str) -> bool:
        """Whether the line of the edge also describes a road on the other level, tunnel or surface, that runs beside it."""
        line = shapes[edge]
        at = line.interpolate(0.5, normalized=True)
        ahead = _direction(line, line.project(at))
        for index in near.query(at.buffer(CARRIAGEWAY_REACH_M)):
            other = names[index]
            if found.get(other) == found[edge] and below[other] != below[edge] and shapes[other].distance(at) <= CARRIAGEWAY_REACH_M:
                along = _direction(shapes[other], shapes[other].project(at))
                if abs(ahead[0] * along[0] + ahead[1] * along[1]) > PARALLEL:
                    return True
        return False

    for edge, number in found.items():
        _line, volume, both, source, origin = roads[number]
        if stacked(edge):
            doubts[edge] = TUNNEL_AND_SURFACE
            continue
        ways = directions(edge) if both else 1
        if ways:
            volumes[edge] = (volume / ways, source, origin)
        else:
            doubts[edge] = "direction_of_a_two_way_volume_unknown"
    # Where several points describe a road the nearest one holds, and a point beside the road before one that only
    # reached it as the other direction: the small arm of a junction must not speak for the main road next to it.
    counted: dict[str, tuple[bool, float, float, str, str]] = {}

    def on_arm(edge: str, mark: Any, arm: tuple[str, Any, float]) -> bool:
        junction, middle, heading = arm
        bearing = _leads_to([shapes[edge]], middle, mark)
        if bearing is None:
            bearing = _leads_to([shapes[part] for part in _same_flow(net, edge) if part in shapes], middle, mark)
        return bearing is not None and _apart(bearing, heading) <= min(ARM_ANGLE_DEG, *(_apart(bearing, other) for other in arms[junction]))

    def leads_below(edge: str) -> bool:
        return any(_in_tunnel(net.getEdge(part)) for part in _same_flow(net, edge))

    for place, volume, source, origin, arm in points_counted:
        close = [names[index] for index in near.query(place.buffer(TABLE_REACH_M))
                 if shapes[names[index]].distance(place) <= TABLE_REACH_M]
        if not close:
            continue
        fitting = [name for name in close if arm is None or not _in_tunnel(net.getEdge(name)) and on_arm(name, place, arm)]
        if arm is not None and any(leads_below(name) for name in fitting):
            doubts.update(dict.fromkeys(fitting, TUNNEL_AND_SURFACE))
            continue
        edge = min(fitting or close, key=lambda name: (shapes[name].distance(place), name))
        if not fitting:
            doubts[edge] = NO_ROAD_ON_THE_ARM
            continue
        back = [name for name in opposite(edge, place, CARRIAGEWAY_REACH_M) if arm is None or not leads_below(name)][:1]
        for direction in (edge, *back):
            ways = 2 if back else directions(direction)
            if not ways:
                doubts[direction] = "direction_of_a_two_way_volume_unknown"
                continue
            held = (direction != edge, shapes[direction].distance(place), volume / ways, source, origin)
            for part in _same_flow(net, direction):
                counted[part] = min(counted.get(part, held), held)
    volumes.update({edge: (volume, source, origin) for edge, (_other, _distance, volume, source, origin) in counted.items()})
    for edge, (volume, _source, _origin) in list(volumes.items()):
        if volume > LANE_VOLUME_PER_DAY * _lanes(net.getEdge(edge)):
            doubts[edge] = "more_than_the_lanes_carry"
            del volumes[edge]
        else:
            doubts.pop(edge, None)
    starts = {edge for edge in away_from if net.hasEdge(edge)}
    for edge in sorted(starts & shapes.keys()):
        starts.update(opposite(edge, shapes[edge].interpolate(0.5, normalized=True), CARRIAGEWAY_REACH_M)[:1])
    for edge in corridor_of(net, starts, volumes):
        del volumes[edge]
    return volumes


def volumes_of_tables(net: Any, tables: Sequence[Path], *, not_used: dict[str, str] | None = None, **options: Any) -> list[dict[str, tuple[float, str, str]]]:
    """``volumes_by_edge`` of every table. Where the ranges (``RANGES``) that two tables give for a road have no value in common, one of
    them is wrong and nothing here tells which: a count can lie beside another arm of its junction, or the road can have changed since. Then none
    is used, and ``not_used`` names both."""
    doubts = {} if not_used is None else not_used
    known = [volumes_by_edge(net, table, not_used=doubts, **options) for table in tables]
    for edge in sorted({edge for table in known for edge in table}):
        said = [table[edge] for table in known if edge in table]
        low = max(volume * RANGES[source][0] for volume, source, _origin in said)
        high = min(volume * RANGES[source][1] for volume, source, _origin in said)
        if low > high:
            for table in known:
                table.pop(edge, None)
            doubts[edge] = f"{SOURCES_DISAGREE}: " + ", ".join(f"{volume:.0f} ({source})" for volume, source, _origin in said)
    return known


def simulated_hours(flows_file: Path, *, begin: int) -> dict[str, list[float]]:
    """Vehicles that entered each edge in each hour, from SUMO's edge data."""
    hours: dict[str, list[float]] = defaultdict(lambda: [0.0] * HOURS)
    for _event, element in ET.iterparse(flows_file, events=("end",)):
        if element.tag == "interval":
            hour = int(float(element.get("begin", "0")) - begin) // 3600
            for edge in element if 0 <= hour < HOURS else ():
                hours[edge.get("id", "")][hour] += float(edge.get("entered", "0")) + float(edge.get("departed", "0"))
            element.clear()
    return hours


def road_volumes(net: Any, counted: Mapping[str, Sequence[float]], tables: Sequence[Path], *, output_dir: Path,
                 simulated: Mapping[str, Sequence[float]] | None = None, counts_year: int | None = None,
                 without_stations: Collection[str] = (), away_from: Collection[str] = ()) -> dict[str, Any]:
    """Write ``road-volumes.csv`` (a row per edge) and ``road-volumes-hourly.csv`` and return the summary by source.

    ``counted`` holds the 24 hourly counts of every edge that was counted all day. What is held out must not be in it; the
    tables then say nothing about the corridor of a held-out section either (``volumes_by_edge``).
    """
    not_used: dict[str, str] = {}
    known = volumes_of_tables(net, tables, without_stations=without_stations, away_from=away_from, counts_year=counts_year, not_used=not_used)
    of_day = {edge: sum(hours) for edge, hours in counted.items()}
    # A yearly mean becomes the day of the counts by what the counted sections say of the same table.
    scales = []
    for table in known:
        both = [edge for edge in of_day if edge in table]
        base = sum(table[edge][0] for edge in both)
        scales.append(sum(of_day[edge] for edge in both) / base if len(both) >= MIN_SECTIONS_PER_CLASS and base else 1.0)
    total = sum(of_day.values())
    shape = [sum(hours[hour] for hours in counted.values()) / total for hour in range(HOURS)] if total else []
    per_lane: dict[str, list[list[float]]] = defaultdict(list)
    same_road: dict[str, str] = {}
    for edge, hours in sorted(counted.items()):
        per_lane[road_class(net.getEdge(edge))].append([value / max(1, _lanes(net.getEdge(edge))) for value in hours])
        for other in _same_flow(net, edge):
            same_road.setdefault(other, edge)
    same_road.update({edge: edge for edge in counted})

    days, by_hour, summary = [], [], defaultdict(Counter)
    for edge in sorted(net.getEdges(), key=lambda item: item.getID()):
        name, lanes = edge.getID(), _lanes(edge)
        if not lanes:
            continue
        number = next((number for number, table in enumerate(known) if name in table), None)
        of_class = per_lane.get(road_class(edge), [])
        if name in same_road:
            hours, source, origin = list(counted[same_road[name]]), "counted on the day", ""
        elif number is not None and shape:
            volume, source, origin = known[number][name]
            hours = [volume * scales[number] * share for share in shape]
        elif len(of_class) >= MIN_SECTIONS_PER_CLASS:
            hours, source, origin = [statistics.fmean(row[hour] for row in of_class) * lanes for hour in range(HOURS)], "road class", ""
        else:
            hours, source, origin = [], "unknown", ""
        driven = None if simulated is None else list(simulated.get(name, [0.0] * HOURS))
        low, high, mark = "", "", ""
        if hours:
            low, high = (round(sum(hours) * factor) for factor in RANGES[source])
            if driven is not None:
                mark = "below" if sum(driven) < low else "above" if sum(driven) > high else "inside"
        lon, lat = net.convertXY2LonLat(*edge.getShape()[len(edge.getShape()) // 2]) if net.hasGeoProj() else ("", "")
        days.append({"edge_id": name, "lon": lon and round(lon, 6), "lat": lat and round(lat, 6), "road_class": road_class(edge),
                     "lanes": lanes, "length_m": round(edge.getLength(), 1), "vehicles_per_day": round(sum(hours)) if hours else "",
                     "source": source, "origin": origin,
                     "note": not_used.get(name, "") if source in {"road class", "unknown"} else "", "range_low": low, "range_high": high,
                     "simulated_per_day": "" if driven is None else round(sum(driven)), "simulated_is": mark})
        by_hour += [{"edge_id": name, "hour": hour, "vehicles": round(hours[hour]) if hours else "",
                     "simulated": "" if driven is None else round(driven[hour])} for hour in range(HOURS)]
        summary[source].update({"edges": 1, "km": edge.getLength() / 1000, **({
            "compared_km": edge.getLength() / 1000, f"{mark}_km": edge.getLength() / 1000} if mark else {})})
    daily, hourly = output_dir / "road-volumes.csv", output_dir / "road-volumes-hourly.csv"
    write_csv(daily, days, list(days[0]) if days else ["edge_id"])
    write_csv(hourly, by_hour, ["edge_id", "hour", "vehicles", "simulated"])
    return {"status": "measured", "file": str(daily), "hourly_file": str(hourly),
            "by_source": [{"source": source, "edges": summary[source]["edges"],
                           "range": RANGES.get(source), **{key: round(summary[source][key], 2) for key in (
                               "km", "compared_km", "inside_km", "below_km", "above_km")}}
                          for source in (*RANGES, "unknown") if source in summary],
            "volumes_not_used": dict(Counter(row["note"].partition(":")[0] for row in days if row["note"])),
            "claim_boundary": "The volume of a road without a count is an estimate; its range holds 80 % of the true values found "
                              "for that source in Hamburg and Paris. The simulated volume is not evidence for it."}
