"""Property tests of the junction-join rules (core/split_junctions.py): one property per bug the rules fixed."""
from __future__ import annotations

import math
import tempfile
from pathlib import Path

from hypothesis import assume, given, settings, strategies as st

from astra_sumo.core import split_junctions
from astra_sumo.core.split_junctions import (
    APPROACH_SPLIT_M,
    APPROACH_SPLIT_SPAN_M,
    JOIN_SPAN_M,
    SPLIT_EDGE_M,
    SPLIT_SPAN_M,
    WIDE_GROUP_LINK_STEPS_M,
    NetView,
    cluster_groups,
    cluster_id,
    merge_with_earlier_joins,
    osm_turn_restrictions,
    pocket_nodes,
    read_net,
    restriction_changes,
    split_junction_groups,
)

_LENGTHS = (0.2, 0.5, 1.0, 2.0, 4.0, 6.0, 7.4, 7.5, 12.0, 19.0, 50.0)
_TYPES = ("priority", "traffic_light", "right_before_left")


def _view(junctions: dict, edges: dict, **fields) -> NetView:
    """A NetView with the incoming and outgoing edge lists read_net derives."""
    view = NetView(edges=dict(edges), junctions=dict(junctions), **fields)
    for edge_id, (start, end, *_) in edges.items():
        view.incoming.setdefault(end, []).append(edge_id)
        view.outgoing.setdefault(start, []).append(edge_id)
    return view


@st.composite
def _net_views(draw, *, controllers: bool = True, geometry: bool = True):
    """Up to nine inner nodes on a 10 m grid, each with long arms to nodes of its own, and random edges between the
    inner nodes; optionally controllers over several nodes, a roundabout ring, geometry clusters and excluded nodes."""
    nodes = [f"n{index}" for index in range(draw(st.integers(2, 9)))]
    junctions, edges = {}, {}
    for node in nodes:
        x, y = draw(st.integers(0, 12)) * 10.0, draw(st.integers(0, 12)) * 10.0
        junctions[node] = (draw(st.sampled_from(_TYPES)), x, y)
        for arm in range(draw(st.integers(0, 3))):
            outer = f"{node}arm{arm}"
            junctions[outer] = ("priority", x + 300.0 + arm, y + 300.0)
            edges[f"{outer}in"] = (outer, node, [50.0], True, True)
    for index in range(draw(st.integers(1, 20))):
        start, end = draw(st.sampled_from(nodes)), draw(st.sampled_from(nodes))
        vehicle = draw(st.integers(0, 5)) > 0
        edges[f"e{index}"] = (start, end, [draw(st.sampled_from(_LENGTHS))], vehicle, vehicle)
    fields: dict = {"yielding_edges": set(draw(st.lists(st.sampled_from(sorted(edges)), max_size=6)))}
    if controllers:
        fields["controller_nodes"] = {
            f"tl{index}": set(draw(st.lists(st.sampled_from(nodes), min_size=1, max_size=3)))
            for index in range(draw(st.integers(0, 2)))}
        fields["roundabouts"] = [frozenset(draw(st.lists(st.sampled_from(nodes), min_size=2, max_size=4)))
                                 for _ in range(draw(st.integers(0, 1)))]
    groups = (draw(st.lists(st.lists(st.sampled_from(nodes), min_size=2, max_size=3), max_size=2)) if geometry else [])
    excluded = set(draw(st.lists(st.sampled_from(nodes), max_size=2)))
    return _view(junctions, edges, **fields), groups, excluded


def _span(view: NetView, nodes) -> float:
    points = [view.junctions[node][1:] for node in nodes]
    return max((math.dist(a, b) for a in points for b in points), default=0.0)


@given(_net_views(), st.sampled_from([None, 30.0, 50.0, 75.0]))
def test_every_join_stays_within_its_span_limit(case, span_m) -> None:
    """6b76cd3d, 1078c14b, 82a284d7, log 2026-12-11: whatever links a group (short edges, controllers, medians,
    geometry clusters), a join is at most JOIN_SPAN_M across, or APPROACH_SPLIT_SPAN_M once it took in the nodes
    where its approaches split, and the span it reports is the widest distance between its nodes."""
    view, geometry, excluded = case
    found = split_junction_groups(view, span_m=span_m, excluded=excluded, geometry_groups=geometry)
    for row in found["groups"]:
        width = _span(view, row["nodes"])
        assert row["span_m"] == round(width, 2)
        limit = APPROACH_SPLIT_SPAN_M if row.get("approach_split_nodes") else max(span_m or SPLIT_SPAN_M, JOIN_SPAN_M)
        assert width <= limit
        assert len(row["nodes"]) >= 2 and row["nodes"] == sorted(row["nodes"])


@given(_net_views())
def test_no_node_is_in_two_joins_and_no_join_holds_an_excluded_node(case) -> None:
    """967624e1, 6b76cd3d, da6f4ae5: the joins of one round are disjoint (the fallback parts of a group that is too
    wide and the approach splits included), and a node the caller excluded is in none of them."""
    view, geometry, excluded = case
    found = split_junction_groups(view, excluded=excluded, geometry_groups=geometry)
    seen: set[str] = set()
    for row in found["groups"]:
        assert not seen & set(row["nodes"])
        seen |= set(row["nodes"])
    assert not seen & excluded
    assert {row["reason"] for row in found["skipped"]} <= {
        "excluded_after_check", "roundabout_ring_join", "controller_closure_too_wide", "group_too_wide",
        "controller_group_too_wide", "median_group_too_wide", "road_linked_group_too_wide",
        "geometry_chain_too_wide", "geometry_group_too_wide"}


@given(_net_views())
def test_no_join_holds_two_junctions_of_one_roundabout_ring(case) -> None:
    """1078c14b: netconvert 1.27.1 crashes on a <join> row that merges nodes of a roundabout ring, so no join the
    rules return holds two junctions of one ring."""
    view, geometry, excluded = case
    found = split_junction_groups(view, excluded=excluded, geometry_groups=geometry)
    for row in found["groups"]:
        linked = set(row["nodes"]) - set(row.get("approach_split_nodes", ()))
        assert all(len(ring & linked) <= 1 for ring in view.roundabouts)


@given(_net_views(), st.randoms(use_true_random=False))
def test_joins_do_not_depend_on_edge_names_or_edge_order(case, random) -> None:
    """967624e1, 6b76cd3d: the joins are a function of the network, not of the ids of its edges or of the order
    they were read in (netconvert's own join gave 12 different signal sets in 38 runs of one input, log
    2026-12-03). The node ids are kept: they decide a tie, see the next test."""
    view, geometry, excluded = case
    edge_ids = sorted(view.edges)
    random.shuffle(edge_ids)
    renamed = _view(
        dict(view.junctions),
        {f"x{position}": view.edges[edge_id] for position, edge_id in enumerate(edge_ids)},
        yielding_edges={f"x{position}" for position, edge_id in enumerate(edge_ids) if edge_id in view.yielding_edges},
        controller_nodes={tl: set(nodes) for tl, nodes in view.controller_nodes.items()},
        roundabouts=list(view.roundabouts))
    before = split_junction_groups(view, excluded=excluded, geometry_groups=geometry)
    after = split_junction_groups(renamed, excluded=set(excluded), geometry_groups=[list(group) for group in geometry])
    assert {frozenset(row["nodes"]) for row in before["groups"]} == {frozenset(row["nodes"]) for row in after["groups"]}


def test_a_node_between_two_junctions_goes_to_the_one_whose_id_sorts_first() -> None:
    """What the joins do depend on: a node linked to two junctions by parallel edges of 0.2 m, as far from one as
    from the other, is taken in by one of them as the place where its approach splits. Which one is decided by
    the ids, so the same network with two names swapped gives the other join (found under the search profile,
    where the general statement over node names failed)."""
    def joins(first: str, second: str) -> list[list[str]]:
        junctions = {first: ("priority", 0.0, 0.0), "m": ("priority", 0.0, 10.0), second: ("priority", 0.0, 20.0)}
        edges = {"e0": (first, "m", [0.2], True, True), "e1": (first, "m", [0.2], True, True),
                 "e2": ("m", second, [0.2], True, True), "e3": ("m", second, [0.2], True, True)}
        for end in (first, second):
            for arm in range(2):
                junctions[f"{end}arm{arm}"] = ("priority", 300.0 + arm, junctions[end][2] + 300.0)
                edges[f"{end}arm{arm}in"] = (f"{end}arm{arm}", end, [50.0], True, True)
        return [row["nodes"] for row in split_junction_groups(_view(junctions, edges))["groups"]]

    assert joins("a", "b") == [["a", "m"]]
    assert joins("b", "a") == [["a", "m"]]  # the junction now called a is the other one


@given(_net_views(controllers=False, geometry=False))
def test_joined_nodes_are_linked_by_edges_that_hold_no_car(case) -> None:
    """82a284d7, ebecea41, 9c8b45ff, da6f4ae5, log 2026-12-11: without controllers and geometry clusters, the nodes
    of a join are connected by vehicle edges under SPLIT_EDGE_M (a too-wide group is cut at links, never regrouped),
    and a node taken in as an approach split is linked to the join by an edge under APPROACH_SPLIT_M."""
    view, _, excluded = case
    found = split_junction_groups(view, excluded=excluded)

    def connected(nodes: set[str], limit_m: float) -> bool:
        reached, stack = set(), [min(nodes)]
        while stack:
            node = stack.pop()
            if node in reached:
                continue
            reached.add(node)
            for start, end, lengths, _, vehicle in view.edges.values():
                if vehicle and node in (start, end) and max(lengths) < limit_m and {start, end} <= nodes:
                    stack.extend({start, end} - reached)
        return reached == nodes

    for row in found["groups"]:
        added = set(row.get("approach_split_nodes", ()))
        core = set(row["nodes"]) - added
        assert len(core) == 1 or connected(core, SPLIT_EDGE_M)
        assert connected(set(row["nodes"]), max(APPROACH_SPLIT_M, SPLIT_EDGE_M))


@given(st.lists(st.tuples(st.integers(5, 40), st.sampled_from((0.2, 0.5, 1.0, 2.0, 4.0, 6.0))), min_size=1, max_size=9))
def test_a_chain_wider_than_the_span_is_cut_at_its_longest_links(links) -> None:
    """da6f4ae5, log 2026-12-11: a chain of junctions linked by short edges that is wider than the span is not left
    apart as a whole; it is cut at the largest link length at which every part fits, as a slow search finds it."""
    positions = [0.0]
    for gap, _ in links:
        positions.append(positions[-1] + gap)
    nodes = [f"c{index}" for index in range(len(positions))]
    junctions = {node: ("priority", x, 0.0) for node, x in zip(nodes, positions)}
    edges = {f"link{index}": (nodes[index], nodes[index + 1], [length], True, True)
             for index, (_, length) in enumerate(links)}
    for node, x in zip(nodes, positions):
        for arm, dy in enumerate((200.0, -200.0)):
            junctions[f"{node}arm{arm}"] = ("priority", x, dy)
            edges[f"{node}arm{arm}in"] = (f"{node}arm{arm}", node, [150.0], True, True)
    found = split_junction_groups(_view(junctions, edges))

    def runs(limit_m: float) -> list[list[str]]:
        parts, current = [], [nodes[0]]
        for index, (_, length) in enumerate(links):
            if length < limit_m:
                current.append(nodes[index + 1])
            else:
                parts.append(current)
                current = [nodes[index + 1]]
        return [part for part in [*parts, current] if len(part) > 1]

    def fits(part: list[str]) -> bool:
        return junctions[part[-1]][1] - junctions[part[0]][1] <= JOIN_SPAN_M

    if positions[-1] <= JOIN_SPAN_M:
        expected = [nodes]
    else:
        expected = next((runs(limit) for limit in WIDE_GROUP_LINK_STEPS_M
                         if runs(limit) and all(map(fits, runs(limit)))), [])
        assert [row["nodes"] for row in found["skipped"]] == [nodes]
        assert found["skipped"][0]["reason"] == "group_too_wide"
    assert sorted(row["nodes"] for row in found["groups"]) == sorted(expected)


@given(st.floats(0.1, 30.0), st.sampled_from(_TYPES), st.integers(3, 5), st.booleans())
def test_a_signal_joins_only_a_signalised_junction_closer_than_a_car(gap_m, junction_type, arms, both_ways) -> None:
    """82a284d7, 967624e1: a stop-line or crossing signal (two neighbours) joins the junction beside it exactly when
    that junction is signalised and the edge between them holds no car; a join never signalises a junction."""
    junctions = {"J": (junction_type, 0.0, 0.0), "S": ("traffic_light", gap_m, 0.0), "far": ("priority", 200.0, 0.0)}
    edges = {"sj": ("S", "J", [gap_m], True, True), "fs": ("far", "S", [150.0], True, True)}
    if both_ways:
        edges.update(js=("J", "S", [gap_m], True, True), sf=("S", "far", [150.0], True, True))
    for arm in range(arms - 1):
        junctions[f"a{arm}"] = ("priority", -100.0, 50.0 * arm)
        edges[f"a{arm}in"] = (f"a{arm}", "J", [90.0], True, True)
    found = split_junction_groups(_view(junctions, edges, controller_nodes={"S": {"S"}}))
    joined = any({"S", "J"} <= set(row["nodes"]) for row in found["groups"])
    assert joined == (junction_type == "traffic_light" and gap_m < SPLIT_EDGE_M)


@given(st.floats(0.1, 30.0), st.floats(0.1, 30.0), st.floats(0.0, 60.0))
def test_a_node_only_the_join_reaches_is_taken_in_when_an_edge_to_it_holds_no_car(out_m, back_m, offset_m) -> None:
    """941c5174, log 2026-12-12: a node whose every edge runs to or from the join (a road that leaves the junction and
    comes straight back) is inside the junction as soon as one of those edges is shorter than a car with its gap."""
    junctions = {"A": ("priority", 0.0, 0.0), "B": ("priority", 12.0, 0.0), "N": ("priority", 6.0, offset_m)}
    edges = {"ab": ("A", "B", [0.3], True, True), "ba": ("B", "A", [0.3], True, True),
             "an": ("A", "N", [out_m], True, True), "nb": ("N", "B", [back_m], True, True)}
    for node, x in (("A", -150.0), ("B", 150.0)):
        for arm, y in enumerate((120.0, -120.0)):
            junctions[f"{node}{arm}"] = ("priority", x, y)
            edges[f"{node}{arm}in"] = (f"{node}{arm}", node, [140.0], True, True)
    found = split_junction_groups(_view(junctions, edges))
    assert [row["nodes"] for row in found["groups"]] == (
        [["A", "B", "N"]] if min(out_m, back_m) < SPLIT_EDGE_M else [["A", "B"]])


_SHORT_LINKS = st.sampled_from((0.2, 0.5, 1.0, 2.0, 4.0, 6.0))


@given(st.lists(st.tuples(st.integers(5, 40), _SHORT_LINKS, st.none() | _SHORT_LINKS), min_size=2, max_size=8),
       st.booleans())
def test_two_edges_between_the_same_junctions_link_them_by_the_shorter_whatever_they_are_called(links, swap) -> None:
    """da6f4ae5, 967624e1, log 2026-12-03: where two edges run between the same two junctions, the joins do not
    depend on which edge has which id: the junctions are linked at the length of the shorter edge, so the cut of a
    chain wider than the span is the cut of the chain with only the shorter edge of each pair."""
    positions = [0.0]
    for gap, _, _ in links:
        positions.append(positions[-1] + gap)
    nodes = [f"c{index}" for index in range(len(positions))]
    junctions = {node: ("priority", x, 0.0) for node, x in zip(nodes, positions)}
    arms = {}
    for node, x in zip(nodes, positions):
        for arm, dy in enumerate((200.0, -200.0)):
            junctions[f"{node}arm{arm}"] = ("priority", x, dy)
            arms[f"{node}arm{arm}in"] = (f"{node}arm{arm}", node, [150.0], True, True)
            # With a long way out as well, no chain node is the place where an approach of its neighbour splits.
            arms[f"{node}arm{arm}out"] = (node, f"{node}arm{arm}", [150.0], True, True)

    def groups(named: dict) -> list[list[str]]:
        return sorted(row["nodes"] for row in split_junction_groups(_view(junctions, {**named, **arms}))["groups"])

    both, shorter = {}, {}
    for index, (_, first, second) in enumerate(links):
        lengths = [first] if second is None else [first, second]
        for name, length in zip(("a", "b") if not swap else ("b", "a"), lengths):
            both[f"{name}{index}"] = (nodes[index], nodes[index + 1], [length], True, True)
        shorter[f"a{index}"] = (nodes[index], nodes[index + 1], [min(lengths)], True, True)
    assert groups(both) == groups(shorter)


_NODE_NAMES = st.integers(1, 10 ** 10).map(str)


@given(st.lists(_NODE_NAMES, min_size=2, max_size=4, unique=True), st.lists(_NODE_NAMES, min_size=5, max_size=9, unique=True),
       st.lists(st.sampled_from(["12", "cluster", "cluster_7", "joinedS_1_2", "cluster_1_#2more"]), max_size=3))
def test_cluster_ids_name_their_members_until_netconvert_cuts_them(small, large, others) -> None:
    """1544d585, 1078c14b: the id of a joined node names its members, so cluster_groups reads back exactly the groups
    cluster_id wrote, whatever their order; an id cut to '#Nmore' and every other node id name no group."""
    for permutation in (small, small[::-1]):
        assert cluster_id(permutation) == cluster_id(sorted(small))
    assert cluster_groups([cluster_id(small), *others]) == [sorted(small)]
    assert cluster_groups([cluster_id(large)]) == []
    assert cluster_id(large).endswith(f"_#{len(large) - 4}more")
    assert cluster_id(large).split("_")[1:5] == sorted(large)[:4]


@st.composite
def _join_rounds(draw):
    """Disjoint earlier joins, and later groups that name some of them by cluster id beside fresh nodes."""
    names = [str(number) for number in range(100, 140)]
    joins, position = [], 0
    for size in draw(st.lists(st.integers(2, 6), min_size=1, max_size=6)):
        joins.append(names[position:position + size])
        position += size
    fresh = iter(str(number) for number in range(900, 999))
    clusters = [cluster_id(nodes) for nodes in joins]
    groups = []
    for _ in range(draw(st.integers(0, 5))):
        picked = draw(st.lists(st.sampled_from([*clusters, "cluster_1_2"]), max_size=3, unique=True))
        groups.append(picked + [next(fresh) for _ in range(draw(st.integers(0, 3)))])
    return joins, [group for group in groups if group]


@given(_join_rounds(), st.data())
def test_a_later_group_becomes_one_join_with_the_earlier_joins_and_loses_none(rounds, data) -> None:
    """ce3d3609, 681fcb08, log 2026-12-12: a later-round group that holds earlier joins becomes one join with them
    (it used to wait for good). No earlier join is lost or used twice, a merged join is the union of its group and
    the joins it replaces, and a merged join that was dropped before leaves the earlier joins as they were."""
    joins, groups = rounds
    kept, wholes, parts = merge_with_earlier_joins(groups, [list(nodes) for nodes in joins])
    replaced = [nodes for rows in parts.values() for nodes in rows]
    assert sorted(kept + replaced) == sorted(joins)
    assert sorted(parts) == sorted(cluster_id(whole) for whole in wholes)
    known = {cluster_id(nodes) for nodes in joins}
    for whole in wholes:
        taken = parts[cluster_id(whole)]
        source = next(group for group in groups
                      if {cluster_id(nodes) for nodes in taken} == {node for node in group if node.startswith("cluster_")})
        assert set(whole) == {node for node in source if not node.startswith("cluster_")}.union(*taken)
        assert whole == sorted(whole) and not any(node.startswith("cluster_") for node in whole)
    final = kept + wholes
    assert sum(len(nodes) for nodes in final) == len({node for nodes in final for node in nodes})
    # A group with a cluster no earlier join made, and a group without any cluster, merge nothing.
    mergeable = [group for group in groups if {node for node in group if node.startswith("cluster_")}
                 and {node for node in group if node.startswith("cluster_")} <= known]
    assert len(wholes) <= len(mergeable)
    merged_nodes = {node for whole in wholes for node in whole}
    assert not any(node in merged_nodes for group in groups if "cluster_1_2" in group
                   for node in group if not node.startswith("cluster_"))
    dropped = {frozenset(whole) for whole in data.draw(st.lists(st.sampled_from(wholes), unique_by=tuple))} if wholes else set()
    kept_after, wholes_after, _ = merge_with_earlier_joins(groups, [list(nodes) for nodes in joins], dropped)
    assert not {frozenset(whole) for whole in wholes_after} & dropped
    if dropped == {frozenset(whole) for whole in wholes}:
        # Every merge fell back; a later group may now take a join an earlier dropped group no longer holds.
        assert sorted(kept_after + [nodes for whole in wholes_after for nodes in joins if set(nodes) <= set(whole)]) \
            == sorted(joins)
    assert merge_with_earlier_joins([[node for node in group if not node.startswith("cluster_")] for group in groups],
                                    [list(nodes) for nodes in joins]) == ([list(nodes) for nodes in joins], [], {})


@given(_net_views(controllers=False, geometry=False), st.sampled_from([0.3, 1.0, 5.0, 8.0, 60.0]))
def test_pocket_nodes_are_exactly_the_nodes_only_the_junction_reaches_over_a_cut_edge(case, edge_m) -> None:
    """b9598075: after a join, a node whose every edge runs to or from the joined junction, with one each way and one
    of them cut to under POCKET_EDGE_M, is a U-turn pocket; pocket_nodes agrees with that definition read slowly."""
    view, _, _ = case
    for junction in sorted(view.junctions):
        expected = set()
        for node in view.junctions:
            touching = [row for row in view.edges.values() if node in row[:2]]
            entering = [row for row in touching if row[1] == node]
            leaving = [row for row in touching if row[0] == node]
            if node != junction and entering and leaving \
                    and all(row[0] == junction for row in entering) and all(row[1] == junction for row in leaving) \
                    and any(max(row[2]) < edge_m for row in touching):
                expected.add(node)
        assert pocket_nodes(view, junction, edge_m) == expected


_WAYS = ("10", "20", "30", "40")


@st.composite
def _restriction_cases(draw):
    """Two halves A and B of one junction with inner edges, entries and exits on four OSM ways, the turns of the
    base net through the inner edges, and one turn restriction with its via node in the group."""
    edges = {"ab": ("A", "B", [0.4], True, True), "ba": ("B", "A", [0.4], True, True)}
    entries, exits = [], []
    for node in "AB":
        for way in draw(st.lists(st.sampled_from(_WAYS), min_size=1, max_size=3, unique=True)):
            edges[f"{way}#{node}in"] = (f"out{way}{node}", node, [80.0], True, True)
            entries.append(f"{way}#{node}in")
        for way in draw(st.lists(st.sampled_from(_WAYS), min_size=1, max_size=3, unique=True)):
            edges[f"-{way}#{node}out"] = (node, f"out{way}{node}", [80.0], True, True)
            exits.append(f"-{way}#{node}out")
    targets = {edge: sorted(other for other, row in edges.items() if row[0] == edges[edge][1] and other != edge)
               for edge in [*entries, "ab", "ba"]}
    links = {edge: set(draw(st.lists(st.sampled_from(rows), unique=True))) for edge, rows in targets.items() if rows}
    base = _view({node: ("priority", 0.0, 0.0) for row in edges.values() for node in row[:2]}, edges,
                 passenger_links={edge: rows for edge, rows in links.items() if rows})
    via = draw(st.sampled_from("AB"))
    row = {"id": "r1", "restriction": draw(st.sampled_from(["no_left_turn", "no_u_turn", "only_straight_on"])),
           "from": draw(st.sampled_from(_WAYS)), "via": via, "to": draw(st.sampled_from(_WAYS))}
    return base, entries, exits, row


def _through_exits(base: NetView, entry: str) -> set[str]:
    """The exits a car entering on ``entry`` reaches through the inner edges of the group A, B."""
    seen, stack, found = {entry}, [entry], set()
    while stack:
        for following in base.passenger_links.get(stack.pop(), ()):
            if following in ("ab", "ba"):
                if following not in seen:
                    seen.add(following)
                    stack.append(following)
            else:
                found.add(following)
    return found


@given(_restriction_cases(), st.data())
def test_a_join_that_changes_no_turn_changes_no_restriction_and_named_links_restore_it(case, data) -> None:
    """967624e1, ebecea41, 9c8b45ff, 9e31a4c8: a joined junction that connects every entry to the exits it reached
    before breaks no turn restriction; when a join opens forbidden turns only, taking the connections named in
    ``links`` out of the joined junction restores the restriction; a lost mandatory turn is reported without links."""
    base, entries, exits, row = case
    same = NetView(passenger_links={entry: _through_exits(base, entry) for entry in entries})
    assert restriction_changes(base, same, [["A", "B"]], [row]) == []
    assert restriction_changes(base, same, [["A", "B"]], [{**row, "via": "elsewhere"}]) == []

    joined_links = {entry: set(data.draw(st.lists(st.sampled_from(exits), unique=True))) for entry in entries}
    joined = NetView(passenger_links=joined_links)
    changes = restriction_changes(base, joined, [["A", "B"]], [row])
    assert len(changes) <= 1
    for change in changes:
        assert change["status"] in {"newly_allowed", "mandatory_turn_lost"}
        assert change["group"] == ["A", "B"] and change["id"] == "r1"
        for start, end in change["links"]:
            assert end in joined_links[start] and end not in _through_exits(base, start)
        if change["status"] == "mandatory_turn_lost":
            assert change["links"] == [] and row["restriction"].startswith("only_")
        if change["links"]:
            repaired = NetView(passenger_links={
                entry: {end for end in ends if [entry, end] not in change["links"]}
                for entry, ends in joined_links.items()})
            assert restriction_changes(base, repaired, [["A", "B"]], [row]) == []


_CLASSES = ("passenger", "bus", "bicycle", "pedestrian", "delivery")


@settings(max_examples=40)
@given(st.lists(st.tuples(st.sampled_from(["in1", "in2"]), st.sampled_from(["out1", "out2"]),
                          st.sampled_from(["", "allow", "disallow"]),
                          st.lists(st.sampled_from(_CLASSES), min_size=1, max_size=3, unique=True)), max_size=8),
       st.sampled_from(["", "bus", "pedestrian bicycle"]))
def test_only_connections_open_to_passenger_cars_count_as_passenger_turns(connections, closed_lane_allow) -> None:
    """97697378: the turn-restriction check reads a connection with its own allow or disallow as a passenger turn
    only when it admits passenger cars (a join that only adds a bus turn is kept), and never over a lane closed to them."""
    lanes = {"in1": "", "in2": "", "out1": "", "out2": closed_lane_allow}
    text = "".join(
        f'<edge id="{edge}" from="{"a" if edge.startswith("in") else "J"}" to="{"J" if edge.startswith("in") else "b"}">'
        f'<lane id="{edge}_0" index="0" length="40"{f" allow={chr(34)}{allow}{chr(34)}" if allow else ""}/></edge>'
        for edge, allow in lanes.items())
    expected: dict[str, set[str]] = {}
    for start, end, key, classes in connections:
        attribute = f' {key}="{" ".join(classes)}"' if key else ""
        text += f'<connection from="{start}" to="{end}" fromLane="0" toLane="0"{attribute}/>'
        own = ("passenger" in classes) if key == "allow" else ("passenger" not in classes) if key == "disallow" else True
        if own and not lanes[end]:
            expected.setdefault(start, set()).add(end)
    with tempfile.TemporaryDirectory() as directory:
        net = Path(directory) / "net.xml"
        net.write_text(f"<net>{text}</net>", encoding="utf-8")
        before = net.read_bytes()
        assert read_net(net).passenger_links == expected
        assert net.read_bytes() == before


@settings(max_examples=40)
@given(st.lists(st.tuples(
    st.sampled_from(["restriction", "multipolygon", "route"]),
    st.sampled_from(["no_left_turn", "only_straight_on", "no_entry", "give_way", ""]),
    st.lists(st.tuples(st.sampled_from(["way", "node"]), st.sampled_from(["from", "to", "via", "location_hint"]),
                       st.integers(1, 9)), max_size=5)), max_size=6))
def test_turn_restrictions_are_the_relations_with_one_from_way_one_via_node_and_one_to_way(relations) -> None:
    """967624e1: the join guard reads exactly the no_* and only_* restriction relations with one from way, one via
    node and one to way, in file order, and leaves the OSM file as it was."""
    text, expected = "", []
    for number, (kind, value, members) in enumerate(relations):
        rows = "".join(f'<member type="{member}" ref="{ref}" role="{role}"/>' for member, role, ref in members)
        tags = f'<tag k="type" v="{kind}"/>' + (f'<tag k="restriction" v="{value}"/>' if value else "")
        text += f'<relation id="{number}">{rows}{tags}</relation>'
        ways = {role: [str(ref) for member, found, ref in members if member == "way" and found == role]
                for role in ("from", "to")}
        via = [str(ref) for member, role, ref in members if member == "node" and role == "via"]
        if kind == "restriction" and value.split("_")[0] in {"no", "only"} \
                and len(ways["from"]) == len(ways["to"]) == len(via) == 1:
            expected.append({"id": str(number), "restriction": value, "from": ways["from"][0], "via": via[0],
                             "to": ways["to"][0]})
    with tempfile.TemporaryDirectory() as directory:
        osm = Path(directory) / "area.osm.xml"
        osm.write_text(f'<osm><node id="1" lat="0" lon="0"/><way id="2"><nd ref="1"/></way>{text}</osm>', encoding="utf-8")
        before = osm.read_bytes()
        assert osm_turn_restrictions(osm) == expected
        assert osm.read_bytes() == before


@given(_net_views())
def test_default_limits_follow_the_module_constants(case) -> None:
    """f7324290, b9598075: the trial rules stay behind named constants; a call without limits uses the module's
    SPLIT_EDGE_M, CONTROLLER_SPLIT_EDGE_M and SPLIT_SPAN_M and returns what the same explicit limits return."""
    view, geometry, excluded = case
    assume(view.edges)
    default = split_junction_groups(view, excluded=excluded, geometry_groups=geometry)
    explicit = split_junction_groups(view, excluded=excluded, geometry_groups=geometry,
                                     edge_m=split_junctions.SPLIT_EDGE_M, span_m=split_junctions.SPLIT_SPAN_M,
                                     controller_edge_m=split_junctions.CONTROLLER_SPLIT_EDGE_M)
    assert default == explicit
    assert (default["edge_m"], default["span_m"]) == (split_junctions.SPLIT_EDGE_M, split_junctions.SPLIT_SPAN_M)
