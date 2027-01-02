"""A light stops those the map names, and nobody else on its road.

On a two-way road a mapper puts the light on the stop line of those who come to the junction, and ``traffic_signals:direction`` says so.
netconvert makes a node with a light of it, and the light stops both directions. Where the node has become one with its junction that does
not matter: nobody leaves a junction over an entry. Where it has not, because the stop line lies too far out or only a yard is behind it,
a car that leaves the junction waits a second time, at the stop line of the others.

``leave_the_other_direction_free``: a road is set free of the light at its end when

- the map has no stop line for it there, neither its own nor one of a light that is for both directions, and
- the map has the stop line of those who come against it there, and
- at that node it meets nobody: no other road crosses its way or joins it. Where roads meet, the light of the junction is for all of them,
  whatever the map has left out.

``stop_at_the_own_light``: the mirror of it. Where signals are put together into controllers one of them can be left out, and its road then
runs free through a junction at which all others have a light. Such a road gets the light when the map has its stop line there. In Hamburg,
Zurich and Ingolstadt (January 2027) there are two, one of them with three lanes.

Roads, lanes and links stay what they are; only the light is taken from links or given to them. A node that is left without any link at
its light loses it. A place where more than that would change stays as it was and is named in the report with the reason.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

from .map_lights import _ALONG_DEG, _BESIDE_M, _BEYOND_M, _CELL_M, MapLights
from .model import EXAMPLES, Link, Net, Roads, line_of, width_of
from .places import _link_element

# The stop line of the others lies where the road ends or behind it: 0 to 10 m on at the 16 roads that are freed in Hamburg, Zurich and
# Ingolstadt (January 2027). A stop line further back than this on the road itself belongs to the light before.
_BEFORE_M = 5.0


def _stop_line_of_the_others(roads: Roads, map_lights: MapLights, name: str) -> float | None:
    """Metres from the end of a road on to the stop line of those who come against it, on the line of the map; None without one."""
    (ax, ay), (x, y) = line_of(roads, name)[-2:]
    heading = math.atan2(y - ay, x - ax)
    cos, sin, beside = math.cos(heading), math.sin(heading), width_of(roads.edges[name]) / 2 + _BESIDE_M
    cell, found = (int(x // _CELL_M), int(y // _CELL_M)), []
    for (u, v), way in (light for i in (-1, 0, 1) for j in (-1, 0, 1) for light in map_lights.cells.get((cell[0] + i, cell[1] + j), ())):
        along, away = (u - x) * cos + (v - y) * sin, abs((u - x) * sin - (v - y) * cos)
        against = abs((math.degrees(heading) - way) % 360.0 - 180.0)
        if -_BEFORE_M < along < _BEYOND_M and away < beside and against < _ALONG_DEG:
            found.append(along)
    return min(found, key=abs, default=None)


def _meets(net: Net, roads: Roads) -> dict[Link, set[str]]:
    """For every link the other roads whose links cross or join it at the junction, as netconvert has worked it out. Cars that turn round
    there do not count: at a light nobody does (``turns``), and elsewhere they wait for everybody."""
    at: dict[tuple[str, int], Link] = {}
    for element in net.root.findall("connection"):
        inner = element.get("via", "")
        if element.get("from") in roads.edges and inner.startswith(":"):
            node, edge, lane = inner[1:].rsplit("_", 2)
            at[node, int(edge) + int(lane)] = (element.get("from", ""), int(element.get("fromLane", "0")), element.get("to", ""),
                                               int(element.get("toLane", "0")))
    meets: dict[Link, set[str]] = defaultdict(set)
    for junction in roads.junctions:
        node = junction.get("id", "")
        for request in junction.findall("request"):
            link = at.get((node, int(request.get("index", "0"))))
            others = (at.get((node, number)) for number, bit in enumerate(reversed(request.get("foes", ""))) if bit == "1")
            if link:
                meets[link] |= {start for start, a, end, b in filter(None, others)
                                if start != link[0] and (a, b) not in roads.turn_arounds.get(start, {}).get(end, ())}
    return meets


def _roads_to_free(net: Net, roads: Roads, map_lights: MapLights) -> tuple[dict[str, float], list[list[Any]]]:
    """Roads that wait at a light which the map has for the other direction only, with the metres on to that stop line, and those that
    keep the light all the same."""
    free: dict[str, float] = {}
    kept: list[list[Any]] = []
    meets = _meets(net, roads)
    lit: dict[str, list[Link]] = defaultdict(list)
    for link in sorted(roads.lit):
        lit[link[0]].append(link)
    for name, links in lit.items():
        if map_lights.own_stop_line(roads, name) is not None:
            continue
        metres = _stop_line_of_the_others(roads, map_lights, name)
        if metres is None:
            continue
        others = sorted(set().union(*(meets[link] for link in links)))
        if others:
            kept.append([roads.end(name), name, "other roads cross its way or join it", others[:4]])
        else:
            free[name] = metres
    return free, kept


def _change(net: Net, roads: Roads, free: set[str], stop: set[str]) -> tuple[set[str], set[str]] | None:
    """Take the light from all links of the roads in ``free`` and give it to all links of those in ``stop``. Returns the nodes where
    something else has changed, and those that have lost their light; with any of the first the network stays as it was. None when
    netconvert fails."""
    lit = {link for link in roads.links if link[0] in stop or (link in roads.lit and link[0] not in free)}
    dark = {roads.end(name) for name in free} - {roads.end(link[0]) for link in lit}
    patch = ET.Element("connections")
    for link in sorted(lit ^ roads.lit):
        whole = roads.links[link] == roads.lanes[link[0]][link[1]] & roads.lanes[link[2]][link[3]]
        patch.append(_link_element("delete", link))
        patch.append(_link_element("connection", link, uncontrolled=str(link not in lit).lower(),
                                   **({} if whole else {"allow": " ".join(sorted(roads.links[link]))})))
    kinds = dict.fromkeys(dark, "priority") | dict.fromkeys(
        {roads.end(name) for name in stop} - {roads.end(link[0]) for link in roads.lit}, "traffic_light")  # a light that stopped nobody has no program
    nodes = net.work.with_suffix(".nodes.xml")
    if kinds:
        rows = "".join(f"<node id={quoteattr(node)} type=\"{kind}\"/>" for node, kind in sorted(kinds.items()))
        nodes.write_text(f"<nodes>{rows}</nodes>", encoding="utf-8")
    tree = net.convert(*(("--node-files", str(nodes)) if kinds else ()), patch=patch, patch_option="--connection-files")
    nodes.unlink(missing_ok=True)
    if tree is None:
        return None
    after = Roads(tree.getroot())
    other = {link for link in roads.links.keys() | after.links.keys()
             if roads.links.get(link) != after.links.get(link) or (link in lit) != (link in after.lit)}
    wrong = {roads.end(link[0]) if link[0] in roads.edges else after.end(link[0]) for link in other} | {
        roads.end(name) for name, lanes in roads.lanes.items() if after.lanes.get(name) != lanes} | (dark & after.lights)
    if not wrong:
        net.take(tree)
    return wrong, dark


def _change_what_can_be(net: Net, roads: Roads, free: dict[str, float], stop: dict[str, float]) -> tuple[dict[str, float], set[str], list[list[Any]]] | None:
    """Every place by itself: the roads that were changed, the nodes that lost their light, and the roads that had to stay."""
    names, stay = free | stop, []
    while names:
        done = _change(net, roads, names.keys() & free.keys(), names.keys() & stop.keys())
        if done is None:
            return None
        wrong, dark = done
        if not wrong:
            return names, dark, stay
        spoiled = {name for name in names if roads.end(name) in wrong} or set(names)
        stay += [[roads.end(name), name, "another link or lane would change"] for name in sorted(spoiled)]
        names = {name: metres for name, metres in names.items() if name not in spoiled}
    return {}, set(), stay


def _places(roads: Roads, names: dict[str, float]) -> list[list[Any]]:
    return [[roads.end(name), name, round(metres, 1)] for name, metres in sorted(names.items())][:EXAMPLES]


def leave_the_other_direction_free(net: Net, osm_file: Path | None) -> dict[str, Any]:
    """Take the light from every road that the map has no stop line for, where the light is that of the traffic against it.

    ``freed``: node, road, and the metres from its end on to the stop line of the others. ``kept``: node, road, and why it keeps the light.
    """
    if osm_file is None:
        return {"status": "no_effect", "reason": "no_osm_file", "roads_freed": 0, "freed": [], "kept": []}
    roads = Roads(net.root)
    free, kept = _roads_to_free(net, roads, MapLights(Path(osm_file), net.root))
    done = _change_what_can_be(net, roads, free, {})
    if done is None:
        return {"status": "blocked", "reason": "netconvert_could_not_set_the_links", "error": net.error, "roads_freed": 0, "freed": [], "kept": kept}
    free, dark, stay = done
    return {"status": "measured" if free else "no_effect", "roads_freed": len(free), "lights_gone": sorted(dark)[:EXAMPLES],
            "freed": _places(roads, free), "roads_kept": len(kept + stay), "kept": (kept + stay)[:EXAMPLES]}


def stop_at_the_own_light(net: Net, osm_file: Path | None) -> dict[str, Any]:
    """Give the light of a junction to every road that runs free into it although the map has its stop line there.

    ``stopped``: node, road, and the metres from its end to its stop line, before it negative. ``kept``: node, road, and why it stays free.
    """
    if osm_file is None:
        return {"status": "no_effect", "reason": "no_osm_file", "roads_stopped": 0, "stopped": [], "kept": []}
    roads, map_lights = Roads(net.root), MapLights(Path(osm_file), net.root)
    with_light = {link[0] for link in roads.lit}
    found = {name: map_lights.own_stop_line(roads, name) for node in sorted(roads.lights) for name in roads.incoming.get(node, ())
             if name not in with_light and roads.ways.get(name)}
    stop = {name: metres for name, metres in found.items() if metres is not None and metres > -_BEYOND_M}
    done = _change_what_can_be(net, roads, {}, stop)
    if done is None:
        return {"status": "blocked", "reason": "netconvert_could_not_set_the_links", "error": net.error, "roads_stopped": 0, "stopped": [], "kept": []}
    stop, _dark, stay = done
    return {"status": "measured" if stop else "no_effect", "roads_stopped": len(stop), "stopped": _places(roads, stop), "kept": stay[:EXAMPLES]}
