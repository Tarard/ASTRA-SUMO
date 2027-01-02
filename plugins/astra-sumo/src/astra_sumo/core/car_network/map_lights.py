"""The lights as the map shows them: signal nodes on roads for cars, each with the direction it is for, and crossings with a light.

A mapper puts ``highway=traffic_signals`` on the stop line. In Hamburg these nodes stand within 8 m of the city's own stop line at 318 of
334 approaches (January 2027). Cars stop at a crossing with a light, too, but near a junction its light goes with that of the junction.
"""
from __future__ import annotations

import gzip
import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

from pyproj import Proj

from ..lane_joins import MAIN_ROADS
from .model import Point, Roads, line_of, width_of

_CAR_ROADS = MAIN_ROADS | {"unclassified", "residential", "living_street", "road"}
_CELL_M = 50.0
_ALONG_DEG = 40.0  # a light is for a road that runs in its direction
_BESIDE_M = 5.0  # of the edge of the road: the map draws a road by one line
_BEYOND_M = 20.0  # a join draws the junction over the stop line
_BEGIN_M = 4.0  # a light at the beginning of a road belongs to the junction there


class MapLights:
    """Every stop line of the map, in the coordinates of the net."""

    def __init__(self, osm_file: Path, root: ET.Element) -> None:
        location = root.find("location")
        offset = [float(value) for value in (location.get("netOffset", "0,0") if location is not None else "0,0").split(",")]
        project = Proj(location.get("projParameter", "")) if location is not None and location.get("projParameter", "!") != "!" else None
        self.cells: dict[tuple[int, int], list[tuple[Point, float]]] = defaultdict(list)
        self.crossings: dict[tuple[int, int], list[tuple[Point, float]]] = defaultdict(list)
        place: dict[str, tuple[float, float]] = {}
        direction: dict[str, str] = {}
        crossings: set[str] = set()

        def at(node: str) -> Point:
            x, y = project(*place[node]) if project else place[node]
            return x + offset[0], y + offset[1]

        with (gzip.open(osm_file) if Path(osm_file).suffix == ".gz" else Path(osm_file).open("rb")) as stream:
            for _event, element in ET.iterparse(stream):
                if element.tag not in {"node", "way", "relation"}:
                    continue
                tags = {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag")}
                if element.tag == "node":
                    place[element.get("id", "")] = float(element.get("lon", "0")), float(element.get("lat", "0"))
                    lit_crossing = tags.get("highway") == "crossing" and (tags.get("crossing") == "traffic_signals" or tags.get("crossing:signals") == "yes")
                    if tags.get("highway") == "traffic_signals" or lit_crossing:
                        direction[element.get("id", "")] = tags.get("traffic_signals:direction") or tags.get("direction") or "both"
                    if lit_crossing:
                        crossings.add(element.get("id", ""))
                elif element.tag == "way" and tags.get("highway") in _CAR_ROADS:
                    # an extract that is cut at a box names nodes it does not hold
                    nodes = [node.get("ref", "") for node in element.findall("nd") if node.get("ref", "") in place]
                    for number, node in enumerate(nodes):
                        if node not in direction or len(nodes) < 2:
                            continue
                        (ax, ay), (bx, by) = at(nodes[max(number - 1, 0)]), at(nodes[min(number + 1, len(nodes) - 1)])
                        heading = math.degrees(math.atan2(by - ay, bx - ax))
                        for turned, side in ((0.0, "forward"), (180.0, "backward")):
                            if direction[node] in {side, "both"}:
                                x, y = at(node)
                                cells = self.crossings if node in crossings else self.cells
                                cells[int(x // _CELL_M), int(y // _CELL_M)].append(((x, y), heading + turned))
                element.clear()

    def own_stop_line(self, roads: Roads, name: str, beyond_m: float = _BEYOND_M, crossings: bool = False, line: list[Point] | None = None) -> float | None:
        """Metres from the end of the line of a road to its stop line on the map, negative before it; None without one. ``beyond_m``: how
        far beyond its end it is looked for. ``crossings``: to a crossing with a light instead. ``line``: of the road, where it has another
        one now."""
        line = line or line_of(roads, name)
        (ax, ay), (x, y) = line[-2:]
        length = sum(math.dist(a, b) for a, b in zip(line, line[1:]))
        heading = math.atan2(y - ay, x - ax)
        cos, sin, beside = math.cos(heading), math.sin(heading), width_of(roads.edges[name]) / 2 + _BESIDE_M
        cell, found = (int(x // _CELL_M), int(y // _CELL_M)), []
        for (u, v), way in (light for i in (-1, 0, 1) for j in (-1, 0, 1) for light in (
                self.crossings if crossings else self.cells).get((cell[0] + i, cell[1] + j), ())):
            along, away = (u - x) * cos + (v - y) * sin, abs((u - x) * sin - (v - y) * cos)
            turned = abs((math.degrees(heading) - way + 180.0) % 360.0 - 180.0)
            if _BEGIN_M - length < along < beyond_m and away < beside and turned < _ALONG_DEG:
                found.append(along)
        return min(found, key=abs, default=None)
