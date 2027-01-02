from __future__ import annotations

import itertools
import math
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from .model import CAR_M, EXAMPLES, Link, Net, Roads, heading_change, line_of, set_line
from .roads import merge_roads
from .surface import never_apart

# Two lights with less road than this between them stand at one junction. Held against the stop lines of Hamburg's real controllers
# (January 2027): of 23 such gaps the 13 whose two ends are known belong to one controller, and 3 have a stop line of their own.
GAP_M = 15.0
# The widest joined junction, as split_junctions.SPLIT_SPAN_M.
SPAN_M = 75.0
# A longer road between two nodes of one group is a road of its own (a loop, a service road): the two are not joined.
INNER_M = 25.0
# Two roads from one node that still lie on each other at the end of the shorter one are one surface if it is shorter than this.
ONE_SURFACE_M = 30.0
# SUMO does not load a junction with more links (split_junctions.JUNCTION_LINK_LIMIT).
LINK_LIMIT = 256
ROUNDS = 6
_PIECES_IN_A_ROW = 8  # inner pieces one after the other on a way through a junction
_BACK_DEG = 135.0  # a piece that bends this far from the road a car came on leads back


def _lit_places(roads: Roads, around: dict[str, set[str]], group: dict[str, set[str]], limit: dict[str, float]) -> set[str]:
    """Nodes with a light, and the junctions that have theirs just before or just behind them on the map:

    - a junction whose every entry passes a light, a stop line among them: the lights stand at the stop lines only;
    - a fork whose every branch ends at a light: a road with turning lanes that the map draws as several roads.

    ``group``: what is already known to be one place; a light anywhere in it counts. ``limit``: how long a piece may be.
    """
    def ends_at_lights(node: str, names: list[str], other_end: Callable[[str], str]) -> list[set[str]]:
        outside = [name for name in names if other_end(name) not in group[node]]
        ends = [group[other_end(name)] for name in outside]
        near = len(ends) > 1 and all(end & roads.lights for end in ends) and all(
            roads.length(name) < limit.get(name, GAP_M) for name in outside)
        return ends if near else []

    lit = set(roads.lights)
    for node in around:
        if node in lit or len(around[node]) < 3:
            continue
        before = ends_at_lights(node, roads.incoming.get(node, []), roads.start)
        stop_line = any(all(len(around[other]) == 2 for other in end & roads.lights) for end in before)
        if (stop_line and len({id(end) for end in before}) > 1) or ends_at_lights(node, roads.outgoing.get(node, []), roads.end):
            lit.add(node)
    return lit


def _light_behind(roads: Roads, name: str, lights: set[str]) -> bool:
    """Whether a road goes straight on to a light, and nowhere else: it has this light already, only further on. A side street
    that turns into the road in front of a light has none."""
    onward = list(roads.ways.get(name, {}))
    return bool(onward) and all(roads.end(other) in lights for other in onward) and any(
        heading_change(line_of(roads, name), line_of(roads, other)) < 45.0 for other in onward)


def _road_ends(roads: Roads, around: dict[str, set[str]], node: str) -> bool:
    """Whether a street ends at this node. A node between two pieces of one and the same junction is a hole in it, no end."""
    return len(around[node]) < 2 and not any(roads.ways.get(name) for name in roads.incoming[node])


def _reason_to_stay_apart(roads: Roads, around: dict[str, set[str]], lights: set[str], limit: dict[str, float],
                          spread: dict[str, list[tuple[float, float]]], first: str, second: str, together: set[str]) -> str:
    points = [point for node in together for point in spread.get(node, [roads.place[node]])]
    if any(not roads.incoming.get(node) or not roads.outgoing.get(node) or _road_ends(roads, around, node) for node in (first, second)):
        return "the network or the road ends there"
    if together & roads.tracks:
        return "a railway crossing"
    if any(len(ring & together) > 1 for ring in roads.rings):
        return "a roundabout"
    if together & lights:
        for name in (name for node in together - lights if len(around[node]) > 2 for name in roads.incoming[node]):
            start = roads.start(name)
            light_before = start in lights and roads.length(name) < limit.get(name, GAP_M)
            if start not in together and not light_before and not _light_behind(roads, name, together & lights):
                return "a road without a light would get one"
    if max(math.dist(a, b) for a in points for b in points) > SPAN_M:
        return "too wide"
    if any(roads.length(name) >= limit.get(name, INNER_M) for node in together for name in roads.outgoing[node]
           if roads.end(name) in together):
        return "a longer road joins the same two places"
    return ""


def _places_that_are_one(roads: Roads, spread: dict[str, list[tuple[float, float]]]) -> tuple[list[set[str]], Counter[str]]:
    """Groups of nodes that only pieces shorter than a car, or short gaps between lights, keep apart, and why others stay.

    ``spread``: where the nodes were that a junction of this network was joined from.
    """
    stays: Counter[str] = Counter()
    nodes = set(roads.incoming) | set(roads.outgoing)
    around = {node: roads.neighbours(node) for node in nodes}
    limit = dict.fromkeys(never_apart(roads, ONE_SURFACE_M), ONE_SURFACE_M)  # of a piece that belongs to a junction; else CAR_M or GAP_M
    between: dict[frozenset[str], list[str]] = defaultdict(list)
    for name in roads.edges:
        between[frozenset((roads.start(name), roads.end(name)))].append(name)
    group = {node: {node} for node in nodes}
    short = sorted((min(roads.length(name) for name in names), sorted(pair), any(name in limit for name in names))
                   for pair, names in between.items() if len(pair) == 2)
    short = [row for row in short if row[0] < GAP_M or row[2]]
    grown = True
    while grown:  # a side street may turn out to be part of the place once its stop line is
        grown = False
        stays.clear()
        lights = _lit_places(roads, around, group, limit)
        for length, (first, second), one_surface in short:
            together = group[first] | group[second]
            one_place = length < CAR_M or one_surface or (group[first] & lights and group[second] & lights)
            if group[first] is group[second] or not one_place:
                continue
            reason = _reason_to_stay_apart(roads, around, lights, limit, spread, first, second, together)
            if reason:
                stays[reason] += 1
                continue
            grown = True
            for node in together:
                group[node] = together
    groups = {id(members): members for members in group.values() if len(members) > 1}
    return sorted(groups.values(), key=sorted), stays


def _ways_through(roads: Roads, members: set[str]) -> tuple[dict[Link, frozenset[str]], set[str]]:
    """The links a joined junction needs: from every lane that enters to every lane it reaches through the inner pieces.

    - A lane reaches what the links between the pieces give it. A way never passes a place twice by driving back: a turn that is
      forbidden at one node is not made legal by driving on to the next node and back.
    - On an inner piece a car could also change lanes. Lanes side by side count together here, and lanes that a class cannot change
      between (a bus lane lies between them) each for themselves: whatever such a group of lanes could reach, and whatever group of
      lanes of a road that leaves, it reaches after the join too, by the links with the fewest lane changes. A lane that led on only
      by a lane change does so still.
    - Nothing is cut off. A lane, and a group of lanes of a road that leaves, that had a way only past a place that is passed twice
      (a place can be an older join) keeps it.
    """
    inner = {name for node in members for name in roads.outgoing.get(node, ()) if roads.end(name) in members}
    entries = sorted({name for node in members for name in roads.incoming.get(node, ())} - inner)
    links: dict[Link, set[str]] = defaultdict(set)
    last_resort: list[tuple[tuple[int, int], str, int, str, int, str]] = []
    for entry in entries:
        paths = list(_paths(roads, entry, inner))
        for path in paths:
            for _changes, lane, to, name in _lanes_along(roads, path, change=False):
                links[entry, lane, path[-1], to].add(name)
        reached = {_groups_of_lanes(roads, entry, lane, road, to, name) for (start, lane, road, to), classes in links.items()
                   if start == entry for name in classes}
        led_on = {(lane, name) for (start, lane, _road, _to), classes in links.items() if start == entry for name in classes}
        others: dict[tuple, list[tuple[int, int, str, int, str]]] = defaultdict(list)
        for path in paths:
            for changes, lane, to, name in _lanes_along(roads, path, change=True):
                groups = _groups_of_lanes(roads, entry, lane, path[-1], to, name)
                if groups not in reached:
                    others[groups].append((changes, lane, path[-1], to, name))
                if (lane, name) not in led_on:
                    others[lane, name].append((changes, lane, path[-1], to, name))
        for rows in others.values():
            for changes, lane, road, to, name in rows:
                if changes == min(rows)[0]:
                    links[entry, lane, road, to].add(name)
        for path in _paths_round_about(roads, entry, inner):
            last_resort += [((changes, len(path)), entry, lane, path[-1], to, name)
                            for changes, lane, to, name in _lanes_along(roads, path, change=True)]
    left = {(start, lane, name) for (start, lane, _road, _to), classes in links.items() for name in classes}
    entered = {(road, to, name) for (_start, _lane, road, to), classes in links.items() for name in classes}
    for cost, entry, lane, road, to, name in sorted(last_resort):
        alive = (entry, lane, name) in left if cost[0] == 0 else any(
            (entry, beside, name) in left for beside in _lanes_side_by_side(roads, entry, lane, name))
        if not alive or not any((road, beside, name) in entered for beside in _lanes_side_by_side(roads, road, to, name)):
            links[entry, lane, road, to].add(name)
            left.add((entry, lane, name))
            entered.add((road, to, name))
    return _side_by_side_through(roads, {link: frozenset(classes) for link, classes in links.items()}), inner


def _side_by_side_through(roads: Roads, links: dict[Link, frozenset[str]]) -> dict[Link, frozenset[str]]:
    """Two lanes of one road that lead into one road never change sides inside the junction, where nobody yields to the lane beside.

    Over the pieces they could: one lane went left round an island and the other right. The targets are exchanged when a car can
    change between the two lanes before and between the two after; a bus lane that crosses a car lane stays as the map has it.
    """
    def may_change(name: str, lanes: tuple[int, int], kinds: frozenset[str]) -> bool:
        return all(kind in roads.lanes[name][lanes[0]] and lanes[1] in _lanes_side_by_side(roads, name, lanes[0], kind) for kind in kinds)

    def crossing(rows: list[Link]) -> tuple[Link, Link] | None:
        return next(((a, b) for a, b in itertools.combinations(sorted(rows), 2)
                     if a[1] < b[1] and a[3] > b[3] and may_change(a[0], (a[1], b[1]), links[a] | links[b])
                     and may_change(a[2], (a[3], b[3]), links[a] | links[b])), None)

    ways: dict[tuple[str, str], list[Link]] = defaultdict(list)
    for link in links:
        ways[link[0], link[2]].append(link)
    for (entry, road), rows in ways.items():
        while pair := crossing(rows):
            (a, b), classes = pair, links[pair[0]] | links[pair[1]]
            for link in pair:
                rows.remove(link)
                del links[link]
            for link in ((entry, a[1], road, b[3]), (entry, b[1], road, a[3])):
                links[link] = links.get(link, frozenset()) | classes
                if link not in rows:
                    rows.append(link)
    return links


def _groups_of_lanes(roads: Roads, entry: str, lane: int, road: str, to: int, kind: str) -> tuple[int, str, int, str]:
    """A way by what matters to a car of this class: the lanes it can change between before it, and after it."""
    return _lanes_side_by_side(roads, entry, lane, kind)[0], road, _lanes_side_by_side(roads, road, to, kind)[0], kind


def _lanes_side_by_side(roads: Roads, name: str, lane: int, kind: str) -> range:
    """The lanes around ``lane`` that a vehicle of this class can change between."""
    low = high = lane
    while low > 0 and kind in roads.lanes[name][low - 1]:
        low -= 1
    while high + 1 < len(roads.lanes[name]) and kind in roads.lanes[name][high + 1]:
        high += 1
    return range(low, high + 1)


def _paths(roads: Roads, entry: str, inner: set[str]) -> Iterator[list[str]]:
    """Every way from ``entry`` over inner pieces to a road that leaves. A place is passed again only by going on: two older
    joins can lie in each other, and the way then leads from the first to the second and through the first again."""
    stack = [([entry], frozenset((roads.end(entry),)))]
    while stack:
        path, passed = stack.pop()
        for following in sorted(roads.ways.get(path[-1], {})):
            if following not in inner:
                yield [*path, following]
            elif following not in path and len(path) <= _PIECES_IN_A_ROW and (
                    roads.end(following) not in passed
                    or heading_change(line_of(roads, entry), line_of(roads, following)) < _BACK_DEG):
                stack.append(([*path, following], passed | {roads.end(following)}))


def _paths_round_about(roads: Roads, entry: str, inner: set[str]) -> list[list[str]]:
    """The shortest way to every road that leaves when a place may be passed again, but no piece of road, or a car turns back.

    Two older joins can lie in each other, and a road then goes from the first to the second and back: that is no turning round.
    """
    found: dict[str, list[str]] = {}
    seen, queue = {entry}, [[entry]]
    while queue:
        path = queue.pop(0)
        for following in sorted({**roads.ways.get(path[-1], {}), **roads.turn_arounds.get(path[-1], {})}):
            if following not in inner:
                found.setdefault(following, [*path, following])
            elif following not in seen:
                seen.add(following)
                queue.append([*path, following])
    return [path for path in found.values() if len({roads.end(name) for name in path[:-1]}) < len(path) - 1
            or path[-1] in roads.turn_arounds.get(path[-2], {})]


def _lanes_along(roads: Roads, path: list[str], *, change: bool) -> Iterator[tuple[int, int, int, str]]:
    """How the lanes of the first road of ``path`` come to lanes of its last: lane changes, first lane, last lane, class.

    Without ``change`` a class only follows the links; with it, it may change lanes on the pieces in between.
    """
    for lane, allowed in enumerate(roads.lanes[path[0]]):
        here = {(lane, name): 0 for name in allowed}
        for start, end in zip(path, path[1:]):
            there: dict[tuple[int, str], int] = {}
            for a, b in roads.ways.get(start, {}).get(end) or roads.turn_arounds[start][end]:
                for name in roads.links[start, a, end, b]:
                    if (a, name) in here:
                        there[b, name] = min(here[a, name], there.get((b, name), here[a, name]))
            if change and end != path[-1]:
                for (at, name), changes in list(there.items()):
                    for other, classes in enumerate(roads.lanes[end]):
                        if name in classes:
                            there[other, name] = min(changes + abs(other - at), there.get((other, name), 1 << 20))
            here = there
        for (to, name), changes in here.items():
            yield changes, lane, to, name


def _fork_lights(roads: Roads, members: set[str]) -> tuple[float, float] | None:
    """Where the road parts when a group is a fork and the lights of its branches: at the lights, not at the fork of the map."""
    lit = members & roads.lights
    forks = members - lit
    if len(forks) != 1 or len(lit) < 2 or {roads.end(name) for name in roads.outgoing[next(iter(forks))]} != lit:
        return None
    return sum(roads.place[node][0] for node in lit) / len(lit), sum(roads.place[node][1] for node in lit) / len(lit)


def _link_element(kind: str, link: Link, **more: str) -> ET.Element:
    a, i, b, j = link
    return ET.Element(kind, {"from": a, "to": b, "fromLane": str(i), "toLane": str(j), **more})


def _join_places(net: Net, groups: list[set[str]]) -> dict[str, Any]:
    roads = Roads(net.root)
    report: dict[str, Any] = {"junctions_joined": len(groups), "nodes_joined": sum(map(len, groups))}
    wanted: dict[Link, frozenset[str]] = {}
    gone: set[str] = set()
    entries: set[str] = set()
    for members in groups:
        links, inner = _ways_through(roads, members)
        wanted.update(links)
        gone |= inner
        entries |= {name for node in members for name in roads.incoming.get(node, ())} - inner
    wanted.update({link: classes for link, classes in roads.links.items() if link[0] not in entries and link[0] not in gone})
    joins = ET.Element("nodes")
    for members in groups:
        row = ET.SubElement(joins, "join", nodes=" ".join(sorted(members)))
        where = _fork_lights(roads, members)
        if where:
            row.set("x", f"{where[0]:.2f}")
            row.set("y", f"{where[1]:.2f}")
            for name in roads.incoming[next(iter(members - roads.lights))]:  # the road in front of the fork goes on to the lights
                set_line(roads.edges[name], [*line_of(roads, name), where])
    tree = net.convert(patch=joins, patch_option="--node-files")
    if tree is None:
        return {"status": "blocked", "reason": "netconvert_could_not_join_the_junctions", "error": net.error, **report}

    def compare(roads_now: Roads) -> tuple[set[Link], set[Link], set[Link]]:
        have = roads_now.links
        return wanted.keys() - have.keys(), have.keys() - wanted.keys(), {link for link in wanted.keys() & have.keys()
                                                                          if wanted[link] != have[link]}

    after = Roads(tree.getroot())
    lost, new, other = compare(after)
    report["links_set_by_hand"] = len(lost | new | other)
    if lost or new or other:
        patch = ET.Element("connections")
        for link in sorted(new | other):
            patch.append(_link_element("delete", link))
        for link in sorted(lost | other):
            whole = after.lanes[link[0]][link[1]] & after.lanes[link[2]][link[3]] if link[0] in after.edges and link[2] in after.edges \
                else wanted[link]
            patch.append(_link_element("connection", link, **({} if whole == wanted[link] else {"allow": " ".join(sorted(wanted[link]))})))
        before, net.tree = net.tree, tree
        mended = net.convert(patch=patch, patch_option="--connection-files")
        net.tree = before
        if mended is None:
            return {"status": "blocked", "reason": "netconvert_could_not_set_the_links", "error": net.error, **report}
        tree = mended
        after = Roads(tree.getroot())
        lost, new, other = compare(after)
    sizes = {junction.get("id"): len(junction.findall("request")) for junction in tree.getroot().findall("junction")}
    report.update(links_lost=len(lost), links_new=len(new), links_with_other_classes=len(other),
                  largest_junction_links=max(sizes.values(), default=0))
    at = {name: number for number, members in enumerate(groups) for node in members
          for name in (*roads.incoming.get(node, ()), *roads.outgoing.get(node, ()))}
    large = {name for name, size in sizes.items() if size > LINK_LIMIT}
    wrong = {at[name] for link in lost | new | other for name in (link[0], link[2]) if name in at} | {
        at[name] for name in after.edges if name in at and {after.end(name), after.start(name)} & large}
    if lost or new or other or large:
        return {"status": "blocked", "reason": "junction_too_large" if large else "a_link_between_two_roads_changed", **report,
                "wrong_groups": [sorted(groups[number]) for number in sorted(wrong)],
                "examples": {"lost": sorted(lost)[:EXAMPLES], "new": sorted(new)[:EXAMPLES], "other": sorted(other)[:EXAMPLES]}}
    for members in groups:
        entry = next(name for node in sorted(members) for name in roads.incoming.get(node, ()) if name not in gone)
        net.made_of[after.end(entry)] = set(members)
    net.moved({name: None for name in gone})
    net.take(tree)
    return {"status": "measured", **report}


def _united(groups: list[set[str]], found: Iterable[set[str]]) -> list[set[str]]:
    """The groups of both lists; those that share a node are one."""
    united: list[set[str]] = []
    for members in (*groups, *found):
        touching = [other for other in united if other & members]
        united = [other for other in united if other not in touching] + [set().union(members, *touching)]
    return sorted(united, key=sorted)


def join_all_places(net: Net) -> tuple[Net, dict[str, Any]]:
    """Join what is one place, look again, and start over with the larger groups until nothing is left to join.

    Every round starts from the network as it was before any join. A junction that was joined in an earlier round would count as
    one point, and a way straight across it could no longer be told from a way that turns back.
    """
    base = Roads(net.root)
    spread = {node: [point] for node, point in base.place.items()}
    groups: list[set[str]] = []
    left: list[list[str]] = []
    rounds: list[dict[str, Any]] = []
    now, last = net, {"status": "no_effect"}
    for _number in range(ROUNDS):
        trial = net.copy()
        if groups:
            last = _join_places(trial, groups)
            if last["status"] == "blocked" and last.get("wrong_groups"):
                left += last["wrong_groups"]
                groups = [members for members in groups if sorted(members) not in last["wrong_groups"]]
                rounds.append({"junctions_joined": last["junctions_joined"], "left_apart": last["wrong_groups"]})
                continue
            if last["status"] == "blocked":
                return net, last
            merged = merge_roads(trial)
            if merged["status"] == "blocked":
                return net, merged
        now = trial
        where = {node: [point for old in members for point in spread[old]] for node, members in trial.made_of.items()}
        found, stays = _places_that_are_one(Roads(trial.root), where)
        rounds.append({"junctions_joined": len(groups), "nodes_joined": sum(map(len, groups)), "pieces_kept": dict(stays)})
        larger = _united(groups, ({old for node in members for old in trial.made_of.get(node, {node})} for members in found))
        larger = [members for members in larger if not any(members & set(other) for other in left)]
        if larger == groups:
            break
        groups = larger
    return now, {**last, "rounds": rounds, "junctions_left_apart": left,
                 "widest_m": round(max((max(math.dist(base.place[a], base.place[b]) for a in members for b in members)
                                        for members in groups), default=0.0), 1)}


