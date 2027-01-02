"""What OSM says about the lanes of a way, put in the form netconvert reads: lane counts and lanes closed to cars.

**Lane counts** for main roads that OSM gives none: a one-way road takes that of the roads it continues (``infer_lane_counts``), a two-way road
has one lane in each direction (``one_lane_each_way``).

netconvert gives a way without ``lanes`` the lane count of its road class: one lane for a one-way secondary road.
Where such a way continues a two-lane road, two lanes run into one and the junction passes half the traffic: on
the Hamburg network compared with a hand-made one, 24 ways were narrower for this reason, one of them at the end
of a 780 m queue. The mapper left the tag out; the road did not lose a lane.

A one-way main-road way without a lane count takes the count of the one-way ways it continues: the widest way
that ends where it starts and the widest that starts where it ends, each within ``STRAIGHT_ON_DEG`` of its own
direction, and of the two sides the smaller. Ways named in turn fill a chain of untagged ways. Lanes for buses and trams do not count:
Badenerstrasse in Zurich got three lanes for cars from a way whose three are one for cars, one for trams and one for buses against them.

A two-way primary or trunk road gets two lanes in each direction from netconvert. That is right for a one-way one; but who maps a wide two-way
road states its lanes. In Hamburg, Zurich and Ingolstadt (January 2027) 135 two-way ways of these classes have a number, 122 of them three
lanes or more. The 12 without one are all in Ingolstadt: on the aerial photos 11 have one lane in each direction, and one lies inside a junction.
The next piece with a number is no better witness: near a junction it has the lanes of the approach.

Where a road parts, its lanes are shared out and not doubled: beside branches with a known count an untagged branch takes
what they leave of the road before, at least one lane; so does an arm of a merge. A slip road beside the three lanes of an
approach has one lane, not three. Held against the hand-made network of Ingolstadt (January 2027, 58 such ways found there):
39 have its lane count, before 20; of the 35 that changed 25 are right, before 6.

**Lanes closed to cars** (``fit_lane_access``). ``--osm.lane-access`` reads ``vehicle:lanes``, ``bus:lanes``,
``psv:lanes`` and ``bicycle:lanes`` and gives the first value to the leftmost lane, the second to the next one,
whatever the number of values. But the values count every lane on the ground and ``lanes`` leaves cycle lanes out:
with ``lanes=3`` and ``bicycle:lanes=||designated|`` (a cycle lane between the straight and the right-turn lane) the
third car lane would become the cycle lane and the turn would be closed. So the values of cycle lanes are taken out
where that makes the counts equal, and tags that still do not fit the lanes are left out and reported.
``motorcar:lanes``, ``motor_vehicle:lanes`` and ``access:lanes``, which netconvert does not read, are carried over. A lane that is for buses and
bicycles (``bus;bicycle``) is none for cars. ``lanes:bus=1`` counts the lanes for buses without saying which: what no other tag closes lies at the
kerb. And a lane in the middle for both directions (``lanes:both_ways``) that is closed to cars is the innermost of the backward lanes, where
netconvert builds it.

**Painted arrows** (``lane_arrows``) for the lanes cars may use: ``turn:lanes`` lists the cycle and bus lanes as well.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Mapping, Sequence

MAIN_ROADS = frozenset({"motorway", "trunk", "primary", "secondary", "tertiary", "motorway_link", "trunk_link",
                        "primary_link", "secondary_link", "tertiary_link"})
STRAIGHT_ON_DEG = 40.0
_ROUNDS = 6


def is_one_way(tags: Mapping[str, str]) -> bool:
    """Whether cars may drive a road along its line only. A motorway and a roundabout are one-way unless the map says no, as for netconvert."""
    stated = tags.get("oneway")
    return stated in {"yes", "true", "1"} or stated not in {"no", "false", "0"} and (
        tags.get("junction") == "roundabout" or tags.get("highway", "").startswith("motorway"))


def is_reversed(tags: Mapping[str, str]) -> bool:
    """Whether the traffic of a one-way road runs against the direction of its way: its lanes are the backward ones."""
    return tags.get("oneway") in {"-1", "reverse"}


def idle_exceptions(tags: Mapping[str, str]) -> list[str]:
    """``oneway:bus=no`` and ``oneway:psv=no`` on a road that is two-way for everyone: they say nothing, but netconvert
    then opens the backward direction to buses only."""
    if is_one_way(tags) or is_reversed(tags):
        return []
    return [key for key in ("oneway:bus", "oneway:psv") if tags.get(key) == "no"]


def _count(value: str | None) -> int | None:
    try:
        return int(float(value)) if value is not None else None
    except ValueError:
        return None


def _bearing(first: tuple[float, float], second: tuple[float, float]) -> float:
    (lon1, lat1), (lon2, lat2) = first, second
    return math.degrees(math.atan2((lon2 - lon1) * math.cos(math.radians(lat1)), lat2 - lat1)) % 360.0


def _turn(first: float, second: float) -> float:
    return abs((first - second + 180.0) % 360.0 - 180.0)


def infer_lane_counts(ways: Mapping[str, tuple[Mapping[str, str], Sequence[str]]],
                      positions: Mapping[str, tuple[float, float]]) -> dict[str, int]:
    """Lane count per way id for the one-way main-road ways that have none and continue a way that has one.

    ``ways`` maps a way id to its tags and node ids; ``positions`` maps a node id to (lon, lat).
    """
    roads = {way_id: (tags, nodes) for way_id, (tags, nodes) in ways.items()
             if tags.get("highway") in MAIN_ROADS and is_one_way(tags) and len(nodes) >= 2
             and all(node in positions for node in (nodes[0], nodes[1], nodes[-2], nodes[-1]))}
    known = {way_id: _car_lanes(tags) for way_id, (tags, _nodes) in roads.items()}
    starts, ends = defaultdict(list), defaultdict(list)
    for way_id, (_tags, nodes) in roads.items():
        starts[nodes[0]].append(way_id)
        ends[nodes[-1]].append(way_id)

    def heading(way_id: str, at_end: bool) -> float:
        nodes = roads[way_id][1]
        pair = (nodes[-2], nodes[-1]) if at_end else (nodes[0], nodes[1])
        return _bearing(positions[pair[0]], positions[pair[1]])

    def left_by(stems: Sequence[str], branches: Sequence[str], way_id: str, stem_end: bool) -> int | None:
        """The lanes that the widest road way_id continues leaves for it beside the other branches."""
        onward = [other for other in stems if other != way_id and known[other]
                  and _turn(heading(other, stem_end), heading(way_id, not stem_end)) <= STRAIGHT_ON_DEG]
        if not onward:
            return None
        stem = max(onward, key=lambda other: known[other])
        taken = sum(known[other] or 0 for other in branches
                    if other != way_id and _turn(heading(stem, stem_end), heading(other, not stem_end)) <= STRAIGHT_ON_DEG)
        return max(1, known[stem] - taken) if taken else known[stem]

    inferred: dict[str, int] = {}
    for _round in range(_ROUNDS):
        found: dict[str, int] = {}
        for way_id, (_tags, nodes) in roads.items():
            if known[way_id] is not None:
                continue
            sides = [side for side in (left_by(ends[nodes[0]], starts[nodes[0]], way_id, True),
                                       left_by(starts[nodes[-1]], ends[nodes[-1]], way_id, False)) if side]
            if sides:
                found[way_id] = min(sides)
        if not found:
            break
        known.update(found)
        inferred.update(found)
    return inferred


def _car_lanes(tags: Mapping[str, str]) -> int | None:
    """The lanes of a one-way road that cars may use, or None when the map does not count its lanes. A road that has lanes, and none for
    cars, gets no number from the roads beside it: that would open it."""
    lanes = _count(tags.get("lanes")) and _lanes_towards(tags, backward=False)
    return max(0, lanes - fit_lane_access(tags)["closed"]) if lanes else None


def one_lane_each_way(tags: Mapping[str, str]) -> bool:
    """Whether a two-way road whose lanes nobody counts gets two in each direction from netconvert (docstring)."""
    return (tags.get("highway") in {"primary", "trunk"} and not is_one_way(tags) and not is_reversed(tags)
            and not {"lanes", "lanes:forward", "lanes:backward"} & tags.keys())


# The tags that say whether cars may use a lane, the most specific first: it decides where two say different things.
_CAR_ACCESS = ("motorcar", "motor_vehicle", "vehicle", "access")
_READ_BY_NETCONVERT = ("vehicle", "bus", "psv", "bicycle")
_CLOSED_TO_CARS = frozenset({"no", "private", "psv", "bus", "taxi", "bicycle"})


def _lanes_towards(tags: Mapping[str, str], backward: bool) -> int | None:
    """The lane count netconvert takes from the tags for one direction, or None when it takes a default."""
    total, ahead, back = (_count(tags.get(key)) for key in ("lanes", "lanes:forward", "lanes:backward"))
    if is_reversed(tags):
        return (back or total) if backward else None
    if is_one_way(tags):
        return ahead or total
    own, other = (back, ahead) if backward else (ahead, back)
    if own:
        return own
    if not total:
        return None
    if other:
        return max(1, total - other)
    return max(1, total // 2 if backward else (total + 1) // 2)


def _bus_lanes(tags: Mapping[str, str], direction: str) -> int:
    """How many lanes for buses the map counts in one direction (``lanes:bus``, ``lanes:psv``). Of the number for both those of the other
    direction come off; on a one-way road with a number for each, whoever comes against the cars is a bus."""
    def stated(end: str) -> int | None:
        counts = [count for name in ("bus", "psv") if (count := _count(tags.get(f"lanes:{name}{end}"))) is not None]
        return max(counts) if counts else None

    own, both, single = stated(f":{direction}"), stated("") or 0, is_one_way(tags) or is_reversed(tags)
    if own is not None:
        return own
    opposite = "forward" if direction == "backward" else "backward"
    other = stated(f":{opposite}")
    if single:
        # Without a number for its own direction netconvert builds all the lanes that way.
        other = (other if other is not None else _count(tags.get(f"lanes:{opposite}"))) if f"lanes:{direction}" in tags else None
    if other is not None:
        return max(0, both - other)
    return both if single else both // 2 if both % 2 == 0 else 0


def _with_the_middle_lane(tags: Mapping[str, str]) -> Mapping[str, str]:
    """The tags with a lane for both directions (``lanes:both_ways``) that is closed to cars as the innermost of the backward lanes."""
    middle, back = (_count(tags.get(f"lanes:{side}")) or 0 for side in ("both_ways", "backward"))
    names = [name for name in (*_CAR_ACCESS, "bus", "psv", "bicycle") if f"{name}:lanes:both_ways" in tags]
    row = {name: tags[f"{name}:lanes:both_ways"].split("|")[0] for name in names}
    if not middle or not back or is_one_way(tags) or is_reversed(tags) or not _closed_to_cars(_as_netconvert_reads(row, cycle_lanes=True)):
        return tags
    changed = {f"{name}:lanes:backward": "|".join([row.get(name, "")] * middle + (tags.get(f"{name}:lanes:backward") or "|" * (back - 1)).split("|"))
               for name in (*_CAR_ACCESS, "bus", "psv", "bicycle") if name in names or f"{name}:lanes:backward" in tags}
    if "turn:lanes:backward" in tags:
        changed["turn:lanes:backward"] = "none|" * middle + tags["turn:lanes:backward"]
    return {**tags, **changed, "lanes:backward": str(back + middle)}


def fit_lane_access(tags: Mapping[str, str], left_hand: bool = False) -> dict[str, Any]:
    """The lane access tags of a way, fitted to the lanes netconvert gives it. ``left_hand``: cars drive on the left.

    ``tags`` holds the tags to set (a value) or to take out (None). ``left_out`` names, per direction, why the tags of
    that direction are not used: ``values_differ_in_length``, ``lane_count_differs``, ``no_lane_count`` (netconvert then
    takes the default of the road class, which the values need not fit) or, for a two-way road or one against its way
    direction whose tags name no direction, ``no_direction``. ``closed`` counts the lanes that end up closed to cars, and
    ``no_car_lane`` names the directions that keep none open.
    """
    stated_tags, tags = tags, _with_the_middle_lane(tags)
    changed: dict[str, str | None] = {key: value for key, value in tags.items() if stated_tags.get(key) != value}
    left_out: dict[str, str] = {}
    closed = 0
    no_car_lane: list[str] = []
    cycle_lanes = any(key.startswith("cycleway") and {"lane", "opposite_lane", "exclusive"} & set(value.split("|")) for key, value in tags.items())
    directions = [("", ("",)), ("forward", (":forward",)), ("backward", (":backward",))]
    if is_reversed(tags):
        directions = [("", ("",)), ("backward", (":backward",))]
    elif is_one_way(tags):
        directions = [("forward", ("", ":forward"))]
    for direction, suffixes in directions:
        stated = {(name, suffix): tags[f"{name}:lanes{suffix}"].split("|") for name in (*_CAR_ACCESS, "bus", "psv", "bicycle")
                  for suffix in suffixes if tags.get(f"{name}:lanes{suffix}")}
        count = _lanes_towards(tags, direction == "backward") if direction else None
        for_buses = _bus_lanes(tags, direction) if direction else 0
        if not stated and not (count and 0 < for_buses < count):
            continue
        values = {name: row for (name, _), row in stated.items()}
        old = {f"{name}:lanes{suffix}": None for name, suffix in stated if name in _READ_BY_NETCONVERT}
        lengths = {len(row) for row in values.values()}
        reason = "no_direction" if not direction else "values_differ_in_length" if len(lengths) > 1 else None
        rows: list[dict[str, str]] = [{} for _lane in range(count or 0)]
        if reason is None and stated:
            rows = [{name: row[index] for name, row in values.items()} for index in range(lengths.pop())]
            if len(rows) != count:
                on_the_ground = rows
                rows = [row for row in on_the_ground if not _is_cycle_lane(row)]
                if len(rows) != count:
                    reason = "no_lane_count" if count is None else "lane_count_differs"
                for key in (f"turn:lanes{suffix}" for suffix in suffixes) if reason is None else ():
                    arrows = tags.get(key, "").split("|")
                    if len(on_the_ground) == len(arrows):
                        changed[key] = "|".join(arrow for arrow, row in zip(arrows, on_the_ground) if not _is_cycle_lane(row))
        if reason is not None:
            left_out[direction or "both"] = reason
            changed.update(old)
            continue
        fitted = [_as_netconvert_reads(row, cycle_lanes=cycle_lanes) for row in rows]
        open_lanes = [row for row in (fitted if left_hand else fitted[::-1]) if not _closed_to_cars(row)]
        for row in open_lanes[:max(0, for_buses - len(fitted) + len(open_lanes))] if for_buses < len(fitted) else ():
            row.update(vehicle="no", bus=row["bus"] if row["bus"] in {"yes", "designated"} else "designated")
        shut = sum(_closed_to_cars(row) for row in fitted)
        closed += shut
        if shut == len(fitted):
            no_car_lane.append(direction)
        suffix = suffixes[-1] if not stated or any(end == suffixes[-1] for _, end in stated) else suffixes[0]
        new = {f"{name}:lanes{suffix}": "|".join(row[name] for row in fitted) for name in _READ_BY_NETCONVERT
               if any(row[name] for row in fitted)}
        changed.update({**old, **new})
    return {"tags": {key: value for key, value in changed.items() if stated_tags.get(key) != value}, "left_out": left_out,
            "closed": closed, "no_car_lane": no_car_lane}


def lane_arrows(tags: Mapping[str, str], backward: bool) -> list[list[str]] | None:
    """The painted arrows (``turn:lanes``) of the lanes cars may use in one direction, from the left, or None.

    ``tags`` are those of the filtered extract: cycle lanes are out of them where they are out of the lane count."""
    suffixes = (":backward",) if backward else ("", ":forward") if is_one_way(tags) else (":forward",)
    stated = {name: tags[f"{name}:lanes{suffix}"].split("|") for name in ("turn", *_READ_BY_NETCONVERT) for suffix in suffixes
              if tags.get(f"{name}:lanes{suffix}")}
    arrows = stated.pop("turn", None)
    if arrows is None:
        return None
    if stated and {len(row) for row in stated.values()} == {len(arrows)}:
        arrows = [arrow for index, arrow in enumerate(arrows)
                  if not _closed_to_cars({name: stated.get(name, [""] * len(arrows))[index] for name in _READ_BY_NETCONVERT})]
    return [[part for part in arrow.split(";") if part and part != "none"] for arrow in arrows]


def car_lane_arrows(tags: Mapping[str, str], backward: bool, car_lanes: int, left_hand: bool = False) -> list[list[str]] | None:
    """``lane_arrows`` for exactly ``car_lanes`` lanes, or None. One arrow too many is that of the cycle lane at the kerb,
    where ``cycleway`` names one on that side: ``turn:lanes`` counts it and ``lanes`` does not."""
    arrows = lane_arrows(tags, backward)
    kerb = "left" if left_hand != backward else "right"
    if arrows is not None and len(arrows) == car_lanes + 1 and any(
            {"lane", "exclusive"} & {tags.get(f"cycleway{side}"), tags.get(f"cycleway{side}:lane")} for side in ("", ":both", f":{kerb}")):
        arrows = arrows[1:] if left_hand else arrows[:-1]
    return arrows if arrows is not None and len(arrows) == car_lanes else None


def _car_access(row: Mapping[str, str]) -> str:
    return next((row[name] for name in _CAR_ACCESS if row.get(name)), "")


def _is_cycle_lane(row: Mapping[str, str]) -> bool:
    car = _car_access(row)
    return ("designated" not in {row.get("bus"), row.get("psv")}
            and (row.get("bicycle") == "designated" and car in {"", "no"} or row.get("bicycle") == "yes" and car == "no"))


def _as_netconvert_reads(row: Mapping[str, str], *, cycle_lanes: bool) -> dict[str, str]:
    """One lane in the four tags netconvert reads. A lane designated to buses is closed to cars unless a tag opens it to
    them in so many words, and so is one designated to cyclists on a road that has cycle lanes (``cycle_lanes``: its
    ``cycleway`` says so). Without that the tag only marks a lane that cyclists should take: Madrid's lanes for 30 km/h
    are ``bicycle:lanes=designated|no``, and cars drive on them. No other lane is opened."""
    car = _car_access(row)
    fitted = {name: row.get(name, "") for name in _READ_BY_NETCONVERT}
    if fitted["bicycle"] == "designated" and not car and not cycle_lanes:
        fitted["bicycle"] = "yes"
    let_in = set(car.split(";"))
    for name in {"psv", "bus", "bicycle"} & let_in:
        fitted[name] = fitted[name] or ("yes" if name == "bicycle" else "designated")
    fitted["vehicle"] = ("no" if let_in <= _CLOSED_TO_CARS else
                         "yes" if car and "designated" in {fitted["bus"], fitted["psv"], fitted["bicycle"]} else "")
    return fitted


def _closed_to_cars(row: Mapping[str, str]) -> bool:
    return row["vehicle"] == "no" or (not row["vehicle"] and "designated" in {row["bus"], row["psv"], row["bicycle"]})
