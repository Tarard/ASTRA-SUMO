"""Speed limits that netconvert does not find in the tags: main roads without one inside a built-up area, and limits given by a word.

netconvert gives a way without ``maxspeed`` the speed of its road class: 100 km/h for a primary or secondary road and
80 km/h for a tertiary one, in the middle of a town as well. At a signal that has a second effect: above
``--tls.minor-left.max-speed`` (70 km/h) netconvert does not let a left turn give way in the green of its approach, and a
left turn with a lane of its own gets only a short stage. On the Ingolstadt network of 2020, 35 of 374 signalled
approaches were above 70 km/h, against 1 in the hand-made network of the city.

``urban_speeds`` names the ways that get ``URBAN_SPEED_KMH`` instead: primary, secondary and tertiary roads and their
links without any speed tag, where at least half of the way lies in a built-up area. OSM extracts of roads hold no
buildings, so the roads are the witness. A place is built up when within ``RADIUS_M`` there are ``WITNESS_M`` of

- residential and living streets, or
- roads with a numeric speed limit, more than half of them limited to 50 km/h or less.

A way with any speed tag (``maxspeed``, ``maxspeed:type``, ``zone:maxspeed``, ``source:maxspeed``, ...), a speed limit in
``traffic_sign`` or ``zone:traffic`` outside towns is never changed,
and neither are motorways and trunk roads. A road outside a built-up area keeps the speed of its class. The value is the
limit inside built-up areas in most of Europe; it is a default and no evidence of the limit on the street.

**Limits by word** (``speed_by_word``). ``maxspeed:type=CH:urban`` or ``DE:zone:30`` names the rule that holds and not the number. netconvert 1.27.1 reads
such words in ``maxspeed``, ``maxspeed:type`` and ``zone:maxspeed``, but it knows few: ``urban`` and ``rural`` for Germany, Austria, France and
Italy, and zones only as ``DE:zone30`` or ``DE:30``. A way with a word it does not know gets the speed of its class, 80 km/h for the
tertiary roads of Zurich that are tagged ``CH:urban``; ``source:maxspeed`` it never reads. So the number is written where a way has none.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Mapping, Sequence

URBAN_SPEED_KMH = 50
RADIUS_M = 300.0
WITNESS_M = 500.0
_STEP_M = 25.0
_SAMPLE_M = 100.0
FAST_BY_DEFAULT = frozenset({"primary", "secondary", "tertiary", "primary_link", "secondary_link", "tertiary_link"})
# Where a word can stand, the one that states the limit first, and what it says: a country, then a zone with its number or the kind of area.
_WORDED = ("maxspeed", "maxspeed:type", "zone:maxspeed", "source:maxspeed", "maxspeed:source")
_WORD = re.compile(r"([A-Z]{2})(?:-[A-Z]+)?:(?:(?:zone:?)?(\d+)|(urban|rural))")
_RURAL_KMH = {"AT": 100, "CH": 80, "DE": 100, "FR": 80}  # the general limit outside towns; of these netconvert lacks the Swiss one
_MILES = frozenset({"GB", "US"})
_STREETS = frozenset({"residential", "living_street"})
_NO_WITNESS = frozenset({"motorway", "motorway_link", "service"})


def has_speed_tag(tags: Mapping[str, str]) -> bool:
    """Whether a tag states the limit, or where the way lies: any ``maxspeed`` key, a speed limit sign (274 in Germany and
    its neighbours), or a ``zone:traffic`` outside towns."""
    return (any("maxspeed" in key for key in tags) or re.search(r"\b274\b", tags.get("traffic_sign", "")) is not None
            or tags.get("zone:traffic", "").endswith((":rural", ":motorway")))


def speed_by_word(tags: Mapping[str, str]) -> int | None:
    """The limit in km/h that a word in the speed tags of a way stands for, where no number is stated; None for a word without a known one."""
    if _limit(tags) is not None or "maxspeed" in tags and not _WORD.fullmatch(tags["maxspeed"]):
        return None
    for country, zone, area in (found.groups() for key in _WORDED if (found := _WORD.fullmatch(tags.get(key, "")))):
        number = int(zone) if zone else URBAN_SPEED_KMH if area == "urban" else _RURAL_KMH.get(country)
        if number and country not in _MILES:
            return number
    return None


def _limit(tags: Mapping[str, str]) -> int | None:
    """The highest numeric limit in km/h that the tags of a way state."""
    values = [int(value) for key, value in tags.items() if key.startswith("maxspeed") and re.fullmatch(r"\d+", value)]
    return max(values) if values else None


def _points(line: Sequence[tuple[float, float]], step: float) -> list[tuple[float, float, float]]:
    """The middle of each piece of at most ``step`` metres of a line, with the length of the piece."""
    pieces = []
    for (x1, y1), (x2, y2) in zip(line, line[1:]):
        length = math.dist((x1, y1), (x2, y2))
        count = max(1, math.ceil(length / step))
        pieces += [(x1 + (x2 - x1) * (i + .5) / count, y1 + (y2 - y1) * (i + .5) / count, length / count)
                   for i in range(count)]
    return pieces


def urban_speeds(ways: Mapping[str, tuple[Mapping[str, str], Sequence[str]]],
                 positions: Mapping[str, tuple[float, float]]) -> tuple[dict[str, float], dict[str, float]]:
    """Way ids that get ``URBAN_SPEED_KMH``, and those without a speed tag that keep the speed of their class; each with
    its length in metres.

    ``ways`` maps a way id to its tags and node ids; ``positions`` maps a node id to (lon, lat).
    """
    untagged = {way_id for way_id, (tags, _nodes) in ways.items()
                if tags.get("highway") in FAST_BY_DEFAULT and not has_speed_tag(tags)}
    if not untagged or not positions:
        return {}, {}
    latitude = sum(lat for _lon, lat in positions.values()) / len(positions)
    east, north = 111_320.0 * math.cos(math.radians(latitude)), 110_574.0

    def line(nodes: Sequence[str]) -> list[tuple[float, float]]:
        return [(positions[node][0] * east, positions[node][1] * north) for node in nodes if node in positions]

    # Pieces of the witnesses by cell: x, y, length, whether a street, whether a limit is stated and whether it is 50 or less.
    cells: dict[tuple[int, int], list[tuple[float, float, float, bool, bool, bool]]] = defaultdict(list)
    for tags, nodes in ways.values():
        street, limit = tags.get("highway") in _STREETS, _limit(tags)
        stated = limit is not None and "highway" in tags and tags["highway"] not in _NO_WITNESS
        if street or stated:
            for x, y, length in _points(line(nodes), _STEP_M):
                cells[int(x // RADIUS_M), int(y // RADIUS_M)].append(
                    (x, y, length, street, stated, stated and limit <= URBAN_SPEED_KMH))

    def built_up(x: float, y: float) -> bool:
        column, row = int(x // RADIUS_M), int(y // RADIUS_M)
        near = [piece for i in (-1, 0, 1) for j in (-1, 0, 1) for piece in cells.get((column + i, row + j), ())
                if math.dist((x, y), piece[:2]) <= RADIUS_M]
        streets, stated, slow = (sum(piece[2] for piece in near if piece[kind]) for kind in (3, 4, 5))
        return streets >= WITNESS_M or (stated >= WITNESS_M and slow > stated / 2)

    urban, kept = {}, {}
    for way_id in sorted(untagged):
        samples = _points(line(ways[way_id][1]), _SAMPLE_M)
        length = sum(piece[2] for piece in samples)
        inside = sum(piece[2] for piece in samples if built_up(piece[0], piece[1]))
        (urban if length and inside >= length / 2 else kept)[way_id] = length
    return urban, kept
