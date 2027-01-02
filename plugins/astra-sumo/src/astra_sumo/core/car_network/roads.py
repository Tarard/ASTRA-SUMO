from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from typing import Any, NamedTuple

from .model import CAR_M, EXAMPLES, LANE_WIDTH_M, Net, Roads, centre_line, line_of, set_line

_LANE_KEYS = ("speed", "allow", "disallow", "changeLeft", "changeRight")
_EDGE_KEYS = ("name", "type", "priority", "spreadType", "routingType")
_CLASS_KEYS = ("type", "priority")
# Tags that say on which level a road runs. They stay true on every edge: a road is not merged across the end of a bridge, unless its
# lanes part behind it before a car had room to change them (``_lanes_part_soon``). It then has the tags of the bridge, and ``levels``
# says from where to where it runs on which level.
_LEVEL_KEYS, _ON_THE_GROUND = ("layer", "bridge", "tunnel"), ("0", "no", "no")
_ALL_LEVELS = "levels"
# Far below the two decimals of a speed in a net file; some 40 roads may meet at one node.
_SPEED_MARK = 0.0001
# Two centre lines that end less than this apart are left as they are; otherwise both end in the middle.
_JOG_M = 0.5
_TRIES = 8


def _signature(edge: ET.Element) -> list[tuple[Any, ...]]:
    return [tuple(lane.get(key) for key in _LANE_KEYS) for lane in edge.findall("lane")]


class Stretch(NamedTuple):
    """A part of a road on one level, up to ``end``, a share of the length of the road."""

    end: float
    level: tuple[str, ...]  # layer, bridge and tunnel as the map has them; ("0", "no", "no") on the ground


def levels_of(edge: ET.Element) -> list[Stretch]:
    """The levels of a road from its begin to its end: one, but for a road that was made one over the end of a bridge."""
    tags = {param.get("key"): param.get("value", "") for param in edge.findall("param")}
    if tags.get(_ALL_LEVELS):
        return [Stretch(float(end), tuple(level.split("/"))) for level, end in (row.rsplit(":", 1) for row in tags[_ALL_LEVELS].split())]
    return [Stretch(1.0, tuple(tags.get(key) or plain for key, plain in zip(_LEVEL_KEYS, _ON_THE_GROUND)))]


def _write_levels(edge: ET.Element, levels: list[Stretch]) -> None:
    for param in [param for param in edge.findall("param") if param.get("key") in {*_LEVEL_KEYS, _ALL_LEVELS}]:
        edge.remove(param)
    # The tags of the bridge for whoever asks for one level only: what runs under it does not touch this road.
    main = min((stretch.level for stretch in levels), key=lambda level: (level[1:] == _ON_THE_GROUND[1:], level))
    tags = {key: value for key, value, plain in zip(_LEVEL_KEYS, main, _ON_THE_GROUND) if value != plain}
    if len(levels) > 1:
        tags[_ALL_LEVELS] = " ".join(f"{'/'.join(level)}:{end:.4f}" for end, level in levels)
    for key, value in tags.items():
        ET.SubElement(edge, "param", {"key": key, "value": value})


def _one_behind_the_other(pieces: list[tuple[float, list[Stretch]]]) -> list[Stretch]:
    """The levels of a road made of pieces, each with its length and its own levels."""
    whole, at, levels = sum(length for length, _levels in pieces) or 1.0, 0.0, []
    for length, parts in pieces:
        for end, level in parts:
            if levels and levels[-1].level == level:
                levels.pop()
            levels.append(Stretch((at + end * length) / whole, level))
        at += length
    return levels


def _even_out_short_pieces(roads: Roads) -> int:
    """Give every piece shorter than a car the speed, lines, classes and road class of the road it leads into, else of the one before.

    Both directions of a road take them from the same side, otherwise they could be merged with neither. A piece that is closed to
    somebody who may use the road beside it (a low bridge) stays as it is.
    """
    onward = {name: other for name in roads.edges if (other := roads.next_road(name))}
    backward = {other: name for name, other in onward.items()}

    def beyond(name: str, step: dict[str, str]) -> str:
        seen, other = {name}, step.get(name, "")
        while other and other not in seen and roads.length(other) < CAR_M:
            seen.add(other)
            other = step.get(other, "")
        return other if other not in seen else ""

    def unlike(name: str, model: str, before: bool) -> int:
        """In how many ways a piece differs from the road that lies ``before`` it, or behind it."""
        one, other = roads.edges[name], roads.edges[model]
        return ((_signature(one) != _signature(other)) + (levels_of(one)[-1].level != levels_of(other)[-1 if before else 0].level)
                + any(one.get(key) != other.get(key) for key in _CLASS_KEYS))

    plan: dict[str, tuple[bool, str]] = {}
    for name in roads.edges:
        if roads.length(name) >= CAR_M:
            continue
        back = next((other for other in roads.outgoing.get(roads.end(name), ()) if roads.end(other) == roads.start(name)), "")
        sides = []
        for before, node, mine, its in ((False, roads.end(name), beyond(name, onward), beyond(back, backward) if back else ""),
                                        (True, roads.start(name), beyond(name, backward), beyond(back, onward) if back else "")):
            if mine:
                both = its if back and roads.length(back) < CAR_M else ""
                longest = max(roads.length(other) for other in (mine, its) if other)  # of both directions, or each could choose its own side
                sides.append((unlike(name, mine, before) + (unlike(back, both, not before) if both else 0), -longest, node, before, mine))
        if sides:
            plan[name] = min(sides)[-2:]
    changed = 0
    for name, (before, other) in plan.items():
        edge, model = roads.edges[name], roads.edges[other]
        if not unlike(name, other, before) or any(theirs - mine for mine, theirs in zip(roads.lanes[name], roads.lanes[other])):
            continue
        _write_levels(edge, [Stretch(1.0, levels_of(model)[-1 if before else 0].level)])
        for target, source, keys in ((edge, model, _CLASS_KEYS), *((lane, its, _LANE_KEYS) for lane, its in zip(
                edge.findall("lane"), model.findall("lane")))):
            for key in keys:
                target.attrib.pop(key, None)
                if source.get(key) is not None:
                    target.set(key, source.get(key, ""))
        changed += 1
    return changed


def _lanes_part_soon(roads: Roads, name: str) -> bool:
    """Whether the lanes of a road lead to different roads and it is too short to change lanes on: two cars behind each other on both
    lanes for every lane to cross. In SUMO a car plans over such a cut, but at the end of the last piece the cars that have to pass
    each other stand in each other's way for good. Measured in January 2027 on a motorway in Ingolstadt with an entry and an exit 158 m
    apart, cut by the end of a bridge 19 m before the exit: in 7 of 9 runs; as one road in none."""
    lanes = {number for number, classes in enumerate(roads.lanes[name]) if "passenger" in classes}
    leads = [{a for a, _b in pairs} & lanes for pairs in roads.ways.get(name, {}).values()]
    return any(mine and mine != lanes for mine in leads) and roads.length(name) < 4 * CAR_M * (len(lanes) - 1)


def _passed_nodes(roads: Roads) -> tuple[dict[str, str], Counter[str]]:
    """Nodes that do nothing for a car, as old edge to next edge, and why the other nodes on a plain road stay."""
    joined: dict[str, str] = {}
    stays: Counter[str] = Counter()
    for node in roads.incoming.keys() & roads.outgoing.keys():
        incoming, outgoing = roads.incoming[node], roads.outgoing[node]
        if len(roads.neighbours(node)) != 2 or len(incoming) > 2 or len(outgoing) > 2:
            continue
        following = {name: roads.next_road(name) for name in incoming}
        if node in roads.lights or node in roads.tracks:
            stays["a light or a track"] += 1
        elif len(incoming) != len(outgoing) or None in following.values():
            stays["lanes begin, end or do not lead on one by one"] += 1
        elif any(_signature(roads.edges[name]) != _signature(roads.edges[other]) for name, other in following.items() if other):
            stays["speed, classes or lane-change lines change"] += 1
        elif any(levels_of(roads.edges[name])[-1].level != levels_of(roads.edges[other])[0].level for name, other in following.items() if other) \
                and not any(_lanes_part_soon(roads, other) for other in following.values() if other):
            stays["a bridge or a tunnel begins"] += 1
        elif any(roads.edges[name].get("priority") != roads.edges[other].get("priority") for name, other in following.items() if other):
            stays["the class of the road changes, and with it who has to yield at the next junction"] += 1
        else:
            joined.update({name: other for name, other in following.items() if other})
    return joined, stays


def _chains(joined: dict[str, str]) -> list[list[str]]:
    chains = []
    for first in sorted(joined.keys() - set(joined.values())):
        chain = [first]
        while chain[-1] in joined:
            chain.append(joined[chain[-1]])
        chains.append(chain)
    return chains


def _draw_by_centre_lines(roads: Roads, chain: list[str]) -> None:
    """Describe the pieces of a road by the centre line of their lanes; the lanes stay where they are.

    Where two one-way carriageways become one two-way road the map goes from a line for each direction to one line for both. The
    pieces can only be one edge when they are described in one way, and a two-way road described as if it had a line of its
    own for each direction would have both directions on top of each other.
    """
    moved = [roads.edges[name].get("spreadType", "right") != "center" for name in chain]
    lines = [centre_line(roads, name) if away else line_of(roads, name) for name, away in zip(chain, moved)]
    for number in range(len(chain) - 1):
        before, after = lines[number], lines[number + 1]
        if math.dist(before[-1], after[0]) <= _JOG_M:
            continue
        # The two carriageways of the map run together into the one line of the two-way road; its lanes lie beside that line.
        if moved[number] != moved[number + 1]:
            before[-1] = after[0] = after[0] if moved[number + 1] else before[-1]
        else:
            before[-1] = after[0] = ((before[-1][0] + after[0][0]) / 2, (before[-1][1] + after[0][1]) / 2)
    for name, line in zip(chain, lines):
        set_line(roads.edges[name], line)
        roads.edges[name].set("spreadType", "center")


def _name_of(edge: ET.Element) -> str:
    """The street name: an attribute where netconvert was asked for it, else a param of the map."""
    return edge.get("name") or next((param.get("value", "") for param in edge.findall("param") if param.get("key") == "name"), "")


def _one_look(roads: Roads, chain: list[str]) -> list[str]:
    """Give the pieces of one road the description of the longest; returns their street names.

    Both directions of a road must take it from the same piece: how an edge lies beside its line on the map (``spreadType``) is
    part of it, and two directions that disagree lie on top of each other.
    """
    def rank(name: str) -> tuple[float, str]:
        back = [other for other in roads.outgoing.get(roads.end(name), ()) if roads.end(other) == roads.start(name)]
        return max(roads.length(piece) for piece in (name, *back)), min((name, *back), key=lambda piece: (piece.lstrip("-"), piece))

    model = roads.edges[max(chain, key=rank)]
    names = sorted({_name_of(roads.edges[name]) for name in chain} - {""})
    params = [dict(param.attrib) for param in model.findall("param")]
    if len({roads.edges[name].get("spreadType", "right") for name in chain}) > 1:
        _draw_by_centre_lines(roads, chain)
    values = {key: model.get(key) for key in _EDGE_KEYS}
    # The narrowest piece: a lane that is drawn too wide lies on the lane beside it, one that is drawn too narrow holds the same cars.
    widths = [min(float(lane.get("width") or LANE_WIDTH_M) for lane in lanes)
              for lanes in zip(*(roads.edges[name].findall("lane") for name in chain))]
    for name in chain:
        edge = roads.edges[name]
        for key, value in values.items():
            edge.attrib.pop(key, None)
            if value is not None:
                edge.set(key, value)
        for lane, width in zip(edge.findall("lane"), widths):
            lane.set("width", f"{width:.2f}")
        for param in edge.findall("param"):
            edge.remove(param)
        for param in params:
            ET.SubElement(edge, "param", param)
    return names


def _tell_apart(roads: Roads, chains: list[list[str]]) -> None:
    """Give neighbouring roads speeds that differ by less than netconvert writes, so that it merges inside a road only."""
    road = {name: number for number, chain in enumerate(chains) for name in chain}
    for name in roads.edges:
        road.setdefault(name, len(road) + len(chains))
    members: dict[int, list[str]] = defaultdict(list)
    for name, number in road.items():
        members[number].append(name)
    mark: dict[int, int] = {}
    for number, names in members.items():
        around = {road[other] for name in names for node in (roads.start(name), roads.end(name))
                  for other in (*roads.incoming[node], *roads.outgoing[node])}
        taken = {mark[other] for other in around if other in mark}
        mark[number] = next(value for value in range(len(taken) + 1) if value not in taken)
        for name in names:
            for lane in roads.edges[name].findall("lane"):
                lane.set("speed", f"{float(lane.get('speed', '0')) + mark[number] * _SPEED_MARK:.6f}")


def merge_roads(net: Net) -> dict[str, Any]:
    """Make every road one edge. A road whose merge changed a link stays in its pieces, and the others are merged without it."""
    for _try in range(_TRIES):
        trial = net.copy()
        report = _merge_once(trial)
        if report["status"] == "measured":
            net.take(trial.tree)
            net.places = trial.places
        elif report.get("wrong_roads"):
            net.in_pieces |= set(report["wrong_roads"])
            continue
        break
    report["roads_left_in_pieces"] = sorted(net.in_pieces)[:EXAMPLES]
    return report


def _merge_once(net: Net) -> dict[str, Any]:
    roads = Roads(net.root)
    evened = _even_out_short_pieces(roads)
    roads = Roads(net.root)
    joined, stays = _passed_nodes(roads)
    chains = [chain for chain in _chains(joined) if not net.in_pieces & set(chain)]
    report: dict[str, Any] = {"roads_merged": len(chains), "pieces_evened_out": evened, "nodes_kept": dict(stays)}
    if not chains:
        return {"status": "no_effect", **report}
    levels = {name: levels_of(roads.edges[name]) for chain in chains for name in chain}
    several = [{"edges": chain, "names": names} for chain in chains if len(names := _one_look(roads, chain)) > 1]
    _tell_apart(roads, chains)
    tree = net.convert("--geometry.remove", "true")
    if tree is None:
        return {"status": "blocked", "reason": "netconvert_could_not_merge_the_roads", "error": net.error, **report}
    after = Roads(tree.getroot())
    place: dict[str, tuple[str, float] | None] = {}
    for chain in chains:
        part: list[str] = []
        for name in chain:
            part.append(name)
            if name != chain[-1] and roads.end(name) not in after.place:
                continue
            new = next((other for other in part if other in after.edges), "")
            if new:
                _write_levels(after.edges[new], _one_behind_the_other([(roads.length(other), levels[other]) for other in part]))
            at = 0.0
            for other in part:
                place[other] = new, at
                at += roads.length(other)
            part = []

    def now(name: str) -> str:
        found = place.get(name)
        return found[0] if found else name

    before = {(now(a), i, now(b), j): classes for (a, i, b, j), classes in roads.links.items() if now(a) != now(b)}
    # netconvert adds a turning round at a node, or leaves it out. Those are only looked up, never asked for.
    turning = {(now(a), i, now(b), j) for a, i, b, j in roads.links if roads.turns_back(a, b)}
    lost = before.keys() - after.links.keys() - turning
    new = {link for link in after.links.keys() - before.keys() if not after.turns_back(link[0], link[2])}
    other = {link for link in before.keys() & after.links.keys() if before[link] != after.links[link]}
    report.update(links_lost=len(lost), links_new=len(new), links_with_other_classes=len(other),
                  roads_with_several_names=len(several), several_names=several[:EXAMPLES])
    if lost or new or other:
        odd = {name for link in lost | new | other for name in (link[0], link[2])}
        wrong = {name for chain in chains if odd & ({now(name) for name in chain} | set(chain)) for name in chain}
        return {"status": "blocked", "reason": "a_link_between_two_roads_changed", **report, "wrong_roads": sorted(wrong),
                "examples": {"lost": sorted(lost)[:EXAMPLES], "new": sorted(new)[:EXAMPLES], "other": sorted(other)[:EXAMPLES]}}
    net.moved(place)
    net.take(tree)
    return {"status": "measured", **report}
