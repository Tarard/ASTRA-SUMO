"""Invariants of the junction join grouping (``core/split_junctions.py``).

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (the whole finite domain is enumerated),
TESTED (hypothesis, evidence only) or REFUTED (a counterexample exists and is pinned).
"""
from __future__ import annotations

import itertools
import math

import pytest
from hypothesis import given, strategies as st

from astra_sumo.core import split_junctions as sj
from astra_sumo.core.split_junctions import (
    NetView, cluster_groups, cluster_id, merge_with_earlier_joins, pocket_nodes, split_junction_groups,
)

NODES = [f"n{index}" for index in range(9)]
_LENGTHS = st.sampled_from([0.2, 0.7, 2.0, 4.0, 7.0, 7.5, 9.0, 15.0, 19.0, 30.0])
_REASONS = {"excluded_after_check", "roundabout_ring_join", "controller_closure_too_wide", "group_too_wide",
            "controller_group_too_wide", "median_group_too_wide", "road_linked_group_too_wide",
            "geometry_chain_too_wide", "geometry_group_too_wide"}


@st.composite
def _views(draw, *, step_m: float = 6.0):
    """A small network: up to nine junctions on a coarse grid, short and long edges, signals and controllers."""
    count = draw(st.integers(3, len(NODES)))
    nodes = NODES[:count]
    view = NetView()
    for node_id in nodes:
        view.junctions[node_id] = (draw(st.sampled_from(["priority", "traffic_light", "priority"])),
                                   draw(st.integers(0, 20)) * step_m, draw(st.integers(0, 3)) * step_m)
    pairs = draw(st.lists(st.tuples(st.sampled_from(nodes), st.sampled_from(nodes)), min_size=2, max_size=22))
    for index, (start, end) in enumerate(pairs):
        lanes = draw(st.lists(_LENGTHS, min_size=1, max_size=2))
        vehicle = draw(st.sampled_from([True, True, True, False]))
        view.edges[f"e{index}"] = (start, end, lanes, vehicle, vehicle)
    for index in range(draw(st.integers(0, 3))):
        view.controller_nodes[f"tl{index}"] = set(draw(st.lists(st.sampled_from(nodes), min_size=1, max_size=3)))
    view.yielding_edges = set(draw(st.lists(st.sampled_from(sorted(view.edges)), max_size=6)))
    view.road_edges = set(draw(st.lists(st.sampled_from(sorted(view.edges)), max_size=6)))
    if draw(st.booleans()):
        view.roundabouts = [frozenset(draw(st.lists(st.sampled_from(nodes), min_size=2, max_size=4)))]
    excluded = set(draw(st.lists(st.sampled_from(nodes), max_size=2)))
    geometry = draw(st.lists(st.lists(st.sampled_from(nodes + ["elsewhere"]), min_size=1, max_size=4), max_size=3))
    return view, excluded, geometry


def _span(view: NetView, nodes) -> float:
    points = [view.junctions[node_id][1:] for node_id in nodes]
    return max((math.dist(a, b) for a in points for b in points), default=0.0)


# split_junction_groups ----------------------------------------------------------------------------------------

@given(case=_views())
def test_joins_are_disjoint_bounded_and_keep_out_what_is_excluded(case):
    """TESTED: no junction is in two joins; every join has two or more sorted nodes of the network; none holds an
    excluded node; a join spans at most 75 m, or 110 m once it took in an approach split; the reported span is
    the real one; a join that took in no approach split holds at most one node of a roundabout ring; every
    skipped group gives one of the nine known reasons."""
    view, excluded, geometry = case
    found = split_junction_groups(view, excluded=excluded, geometry_groups=geometry)
    seen: set[str] = set()
    for row in found["groups"]:
        nodes = row["nodes"]
        assert len(nodes) >= 2 and nodes == sorted(set(nodes)) and set(nodes) <= set(view.junctions)
        assert not seen & set(nodes), "a junction in two joins"
        seen |= set(nodes)
        assert not set(nodes) & excluded
        assert row["span_m"] == round(_span(view, nodes), 2)
        absorbed = row.get("approach_split_nodes", [])
        assert row["span_m"] <= (sj.APPROACH_SPLIT_SPAN_M if absorbed else max(sj.SPLIT_SPAN_M, sj.JOIN_SPAN_M))
        if not absorbed:
            assert all(len(ring & set(nodes)) <= 1 for ring in view.roundabouts)
    assert {row["reason"] for row in found["skipped"]} <= _REASONS
    assert (found["edge_m"], found["controller_edge_m"], found["span_m"]) == (7.5, 7.5, 75.0)


@given(case=_views(), random=st.randoms(use_true_random=False))
def test_joins_do_not_depend_on_the_order_the_network_was_read_in(case, random):
    """TESTED: the same network with its edges, junctions, controllers and geometry groups in another order gives
    the same joins and the same skipped groups."""
    view, excluded, geometry = case
    expected = split_junction_groups(view, excluded=excluded, geometry_groups=geometry)

    def shuffled(mapping):
        items = list(mapping.items())
        random.shuffle(items)
        return dict(items)

    other = NetView(edges=shuffled(view.edges), junctions=shuffled(view.junctions),
                    controller_nodes=shuffled(view.controller_nodes), yielding_edges=set(view.yielding_edges),
                    road_edges=set(view.road_edges), roundabouts=list(view.roundabouts))
    again = split_junction_groups(other, excluded=sorted(excluded, reverse=True), geometry_groups=geometry)
    assert again["groups"] == expected["groups"]
    assert sorted(map(repr, again["skipped"])) == sorted(map(repr, expected["skipped"]))


@given(case=_views())
def test_a_join_that_is_no_part_of_a_wide_group_never_splits_a_controller(case):
    """TESTED: a join holds every junction of a controller of several junctions that has a junction in it, unless
    the join is a part cut out of a group that was too wide or the junction came in as an approach split."""
    view, excluded, geometry = case
    found = split_junction_groups(view, excluded=excluded, geometry_groups=geometry)
    for row in found["groups"]:
        if row.get("part_of_wide_group"):
            continue
        core = set(row["nodes"]) - set(row.get("approach_split_nodes", []))
        if not row.get("approach_split_nodes") or len(core) > 1:
            for controlled in view.controller_nodes.values():
                if len(controlled) > 1 and controlled & core:
                    assert controlled <= set(row["nodes"]), (row, controlled)


def _cross(length_m: float, *, signal_stub: bool, junction_signal: bool) -> NetView:
    """A four-arm junction ``j`` and a two-neighbour node ``s`` on one arm, ``length_m`` away."""
    view = NetView()
    view.junctions = {"j": ("traffic_light" if junction_signal else "priority", 0.0, 0.0),
                      "s": ("traffic_light" if signal_stub else "priority", length_m, 0.0),
                      "a": ("priority", 100.0, 0.0), "b": ("priority", -100.0, 0.0), "c": ("priority", 0.0, 100.0),
                      "d": ("priority", 0.0, -100.0)}
    for index, (start, end, length) in enumerate([("j", "s", length_m), ("s", "j", length_m), ("s", "a", 90.0),
                                                  ("a", "s", 90.0), ("j", "b", 100.0), ("b", "j", 100.0),
                                                  ("j", "c", 100.0), ("c", "j", 100.0), ("j", "d", 100.0),
                                                  ("d", "j", 100.0)]):
        view.edges[f"e{index}"] = (start, end, [length], True, True)
    return view


def test_a_signal_next_to_an_unsignalised_junction_stays_apart_at_every_length():
    """PROVED-EXHAUSTIVE over the four signal combinations of a junction and a two-neighbour node beside it x
    eleven edge lengths from 0.1 m to 30 m: the two are joined exactly when both are signalised and the edge is
    shorter than 7.5 m; a signal is never joined to an unsignalised junction, and an unsignalised two-neighbour
    node (a way split) is never joined either."""
    for length_m, signal_stub, junction_signal in itertools.product(
            [0.1, 0.5, 1.0, 3.0, 7.0, 7.49, 7.5, 7.51, 10.0, 20.0, 30.0], [False, True], [False, True]):
        found = split_junction_groups(_cross(length_m, signal_stub=signal_stub, junction_signal=junction_signal))
        joined = [row["nodes"] for row in found["groups"]]
        expected = [["j", "s"]] if signal_stub and junction_signal and length_m < 7.5 else []
        assert joined == expected, (length_m, signal_stub, junction_signal)


def _pair(length_m: float, apart_m: float) -> NetView:
    """Two four-arm junctions ``p`` and ``q`` linked by an edge each way of ``length_m``, ``apart_m`` apart."""
    view = NetView()
    view.junctions = {"p": ("priority", 0.0, 0.0), "q": ("priority", apart_m, 0.0)}
    edges = [("p", "q", length_m), ("q", "p", length_m)]
    for junction, x in (("p", 0.0), ("q", apart_m)):
        for arm, (dx, dy) in enumerate([(0.0, 200.0), (0.0, -200.0), (-200.0 if junction == "p" else 200.0, 0.0)]):
            far = f"{junction}{arm}"
            view.junctions[far] = ("priority", x + dx, dy)
            edges += [(junction, far, 200.0), (far, junction, 200.0)]
    for index, (start, end, length) in enumerate(edges):
        view.edges[f"e{index}"] = (start, end, [length], True, True)
    return view


def test_two_junctions_join_exactly_under_the_edge_and_span_limits():
    """PROVED-EXHAUSTIVE over nine edge lengths x seven distances between two four-arm junctions: they are joined
    exactly when the edge between them is shorter than 7.5 m on every lane and they lie at most 75 m apart; a
    pair that is too far apart is reported as ``group_too_wide``."""
    for length_m, apart_m in itertools.product([0.1, 1.0, 5.0, 7.4, 7.5, 7.6, 10.0, 50.0, 80.0],
                                               [1.0, 7.0, 40.0, 74.9, 75.0, 75.1, 120.0]):
        found = split_junction_groups(_pair(length_m, apart_m))
        joined = [row["nodes"] for row in found["groups"]]
        assert joined == ([["p", "q"]] if length_m < 7.5 and apart_m <= 75.0 else []), (length_m, apart_m)
        if length_m < 7.5 and apart_m > 75.0:
            assert [row["reason"] for row in found["skipped"]] == ["group_too_wide"]
    longest_lane_counts = _pair(1.0, 5.0)
    longest_lane_counts.edges["e0"] = ("p", "q", [1.0, 9.0], True, True)
    longest_lane_counts.edges["e1"] = ("q", "p", [1.0, 9.0], True, True)
    assert split_junction_groups(longest_lane_counts)["groups"] == []


def test_an_approach_split_can_put_two_nodes_of_a_roundabout_into_one_join():
    """REFUTED: "a join never holds two nodes of one roundabout ring" (SKIP_ROUNDABOUT_RING_JOINS) holds for the
    groups the links make but not after ``_absorb_approach_splits``: a ring node whose only edges are a short
    pair to and from a junction of the same ring is taken into that junction as an approach split. It takes a
    two-node ring with a dead-end node, which no real roundabout was found to be; left as it is."""
    view = _pair(50.0, 150.0)
    view.junctions["r"] = ("priority", 3.0, 3.0)
    view.edges["ring_out"] = ("p", "r", [4.0], True, True)
    view.edges["ring_back"] = ("r", "p", [4.0], True, True)
    view.roundabouts = [frozenset({"p", "r"})]
    found = split_junction_groups(view)
    assert [row["nodes"] for row in found["groups"]] == [["p", "r"]]
    assert found["groups"][0]["approach_split_nodes"] == ["r"]


# cluster ids --------------------------------------------------------------------------------------------------

def test_cluster_ids_over_every_group_of_up_to_six_plain_ids():
    """PROVED-EXHAUSTIVE over every group of one to six ids out of seven (119 groups) in every one of two orders:
    the id does not depend on the order, names the first four sorted ids and counts the rest; a group of two to
    four reads back from its id, a larger one (cut to ``_#Nmore``) and a single id name no group."""
    ids = ["10", "9", "-12", "100", "7a", "A", "b"]
    for size in range(1, 7):
        for nodes in itertools.combinations(ids, size):
            name = cluster_id(nodes)
            assert name == cluster_id(reversed(nodes)) == cluster_id(set(nodes))
            ordered = sorted(nodes)
            assert name == "cluster_" + "_".join(ordered[:4]) + (f"_#{size - 4}more" if size > 4 else "")
            assert cluster_groups([name]) == ([ordered] if 2 <= size <= 4 else [])
    assert cluster_groups(["12", "cluster_", "cluster__1", "cluster_1", "joined_1_2", "cluster_1_#2more", ""]) == []
    assert cluster_groups(["cluster_b_a", "cluster_2_1"]) == [["1", "2"], ["a", "b"]]


def test_an_underscore_in_a_node_id_makes_cluster_names_ambiguous():
    """REFUTED assumption: a cluster id names its nodes. Two different joins get one id when a node id holds an
    underscore, and the id reads back as other nodes. OSM node ids are digits, so a build from OSM is not
    affected; ``split_junction_groups`` leaves out a geometry group that names a node the network lacks."""
    assert cluster_id(["a_b", "c"]) == cluster_id(["a", "b_c"]) == "cluster_a_b_c"
    assert cluster_groups(["cluster_a_b_c"]) == [["a", "b", "c"]]
    view = _pair(50.0, 150.0)
    found = split_junction_groups(view, geometry_groups=[["p", "not_a_node"]])
    assert found["geometry_groups_not_in_net"] == 1 and found["groups"] == []


# merging later joins ------------------------------------------------------------------------------------------

_PLAIN = st.sampled_from([f"{index}" for index in range(1, 25)])


@st.composite
def _rounds(draw):
    """Earlier joins (disjoint), and later groups that name some of them by cluster id beside new nodes."""
    nodes = draw(st.lists(_PLAIN, min_size=4, max_size=20, unique=True))
    joins, cursor = [], 0
    while cursor + 2 <= len(nodes) and len(joins) < 4:
        size = draw(st.integers(2, 3))
        joins.append(nodes[cursor:cursor + size])
        cursor += size
    joins = [join for join in joins if len(join) >= 2]
    loose = nodes[cursor:]
    names = [cluster_id(join) for join in joins]
    groups = []
    for _ in range(draw(st.integers(0, 4))):
        members = draw(st.lists(st.sampled_from(names + loose + ["cluster_77_78"]), min_size=1, max_size=3, unique=True))
        groups.append(members)
    return joins, groups


@given(data=_rounds(), dropped=st.booleans())
def test_merging_later_joins_keeps_every_earlier_join_exactly_once(data, dropped):
    """TESTED: after the merge every earlier join is either still a join or a part of exactly one merged join;
    a merged join is the sorted union of the new nodes of its group and the joins it took; a group without a
    cluster, with a cluster nobody made or with a join already taken is left out; the inputs are not changed; a
    merged join that was dropped before does not come back."""
    joins, groups = data
    joins_before, groups_before = [list(join) for join in joins], [list(group) for group in groups]
    plain = merge_with_earlier_joins(groups, joins)
    dropped_groups = {frozenset(whole) for whole in plain[1]} if dropped else set()
    left, wholes, parts = merge_with_earlier_joins(groups, joins, dropped_groups)
    assert joins == joins_before and groups == groups_before
    assert not any(frozenset(whole) in dropped_groups for whole in wholes)
    taken = [join for replaced in parts.values() for join in replaced]
    assert sorted(left + taken) == sorted(joins)
    assert len(parts) == len(wholes) and set(parts) == {cluster_id(whole) for whole in wholes}
    for whole in wholes:
        replaced = parts[cluster_id(whole)]
        assert whole == sorted(set(whole)) and replaced
        assert {node for join in replaced for node in join} <= set(whole)
        assert not any(node.startswith("cluster_") for node in whole)
    names = {cluster_id(join): join for join in joins}
    used: set[str] = set()
    expected = []
    for group in groups:
        clusters = [node for node in group if node.startswith("cluster_")]
        if clusters and all(cluster in names and cluster not in used for cluster in clusters):
            whole = sorted({node for node in group if node not in clusters}.union(
                *(names[cluster] for cluster in clusters)))
            if frozenset(whole) not in dropped_groups:
                used.update(clusters)
                expected.append(whole)
    assert wholes == expected


@given(data=_rounds(), random=st.randoms(use_true_random=False))
def test_merging_groups_that_share_no_join_does_not_depend_on_their_order(data, random):
    """TESTED: when no two later groups name the same earlier join, the merged joins and the joins left are the
    same sets for any order of the groups and of the earlier joins."""
    joins, groups = data
    named = [node for group in groups for node in group if node.startswith("cluster_")]
    if len(named) != len(set(named)):
        return
    left, wholes, parts = merge_with_earlier_joins(groups, joins)
    shuffled_groups, shuffled_joins = list(groups), list(joins)
    random.shuffle(shuffled_groups)
    random.shuffle(shuffled_joins)
    other_left, other_wholes, other_parts = merge_with_earlier_joins(shuffled_groups, shuffled_joins)
    assert sorted(other_left) == sorted(left) and sorted(other_wholes) == sorted(wholes)
    assert {key: sorted(value) for key, value in other_parts.items()} == \
        {key: sorted(value) for key, value in parts.items()}


def test_two_later_groups_that_name_one_join_are_merged_first_come_first_served():
    """REFUTED assumption: merging later joins never depends on the order of the groups. When two groups of one
    round name the same earlier join, the first takes it and the second stays out, as the docstring says; the
    groups of ``split_junction_groups`` are disjoint, so a round never has such a pair."""
    joins = [["1", "2"]]
    first, second = ["cluster_1_2", "3"], ["cluster_1_2", "4"]
    assert merge_with_earlier_joins([first, second], joins)[1] == [["1", "2", "3"]]
    assert merge_with_earlier_joins([second, first], joins)[1] == [["1", "2", "4"]]


def test_a_group_that_names_one_join_twice_is_an_error():
    """REFUTED assumption: ``merge_with_earlier_joins`` takes any group. A group listing the same cluster twice
    raises KeyError on the second take; the groups it is given hold each node once."""
    with pytest.raises(KeyError):
        merge_with_earlier_joins([["cluster_1_2", "cluster_1_2"]], [["1", "2"]])


# pockets ------------------------------------------------------------------------------------------------------

@given(case=_views(), edge_m=st.sampled_from([0.5, 1.0, 7.5, 20.0]))
def test_a_pocket_node_hangs_on_one_junction_only(case, edge_m):
    """TESTED: every pocket node of a junction is another node whose edges all run to or from that junction, has
    an edge each way and one of them shorter than the limit on every lane; no other neighbour qualifies."""
    view = case[0]
    for edge_id, (start, end, *_rest) in view.edges.items():
        view.outgoing.setdefault(start, []).append(edge_id)
        view.incoming.setdefault(end, []).append(edge_id)
    for junction in view.junctions:
        found = pocket_nodes(view, junction, edge_m)
        for node_id in view.junctions:
            incoming, outgoing = view.incoming.get(node_id, []), view.outgoing.get(node_id, [])
            expected = (node_id != junction and bool(incoming) and bool(outgoing)
                        and all(view.edges[edge][0] == junction for edge in incoming)
                        and all(view.edges[edge][1] == junction for edge in outgoing)
                        and any(max(view.edges[edge][2]) < edge_m for edge in incoming + outgoing))
            assert (node_id in found) == expected
