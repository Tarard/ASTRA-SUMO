"""Properties of the main-road selection, drawn from the bugs fixed in ``core/road/road_hierarchy.py``."""
from __future__ import annotations

from collections import deque
import math
from pathlib import Path
import tempfile
from unittest import mock
import xml.etree.ElementTree as ET

from hypothesis import assume, given, settings, strategies as st
import pytest

from astra_sumo.core.candidate_contracts import file_sha256
from astra_sumo.core.command_runner import CommandResult
from astra_sumo.core.road import road_hierarchy
from astra_sumo.core.road.road_hierarchy import (
    _paths,
    _signal_scope_changes,
    materialize_road_selection,
    select_road_hierarchy,
)
from astra_sumo.core.road.road_scope import ROAD_HIERARCHY_TIERS, road_hierarchy_tier

_TYPES = ("highway.primary", "highway.secondary", "highway.tertiary", "highway.residential", "highway.service",
          "highway.primary_link", "railway.tram", "")
_CORE_REASONS = {"class_threshold", "protected_road", "unclassified_source_type_review"}


@st.composite
def road_networks(draw, *, way_ids: bool = False):
    """A small directed road graph as a SUMO network tree: one lane per road, some roads closed to cars."""
    node_count = draw(st.integers(2, 6))
    pairs = draw(st.lists(st.tuples(st.integers(0, node_count - 1), st.integers(0, node_count - 1))
                          .filter(lambda pair: pair[0] != pair[1]), min_size=1, max_size=10))
    root = ET.Element("net", version="1.20")
    for index in range(node_count):
        ET.SubElement(root, "junction", id=f"n{index}", type="priority", x=str(index), y="0")
    ends = {}
    for index, (first, last) in enumerate(pairs):
        if way_ids:
            # OSM-derived ids: way, optional reverse sign and split suffix.
            way = draw(st.integers(1, 4))
            key = f"{draw(st.sampled_from(['', '-']))}{way}#{index}"
        else:
            key = f"e{index}"
        edge = ET.SubElement(root, "edge", id=key, **{"from": f"n{first}", "to": f"n{last}"},
                             type=draw(st.sampled_from(_TYPES)), priority="7")
        length = draw(st.sampled_from([0.2, 0.35, 5.0, 8.0, 20.0, 100.0]))
        ET.SubElement(edge, "lane", id=f"{key}_0", index="0", length=str(length),
                      allow=draw(st.sampled_from(["passenger", "passenger", "passenger bus", "pedestrian"])))
        ends[key] = (first, last)
    for first, (start, middle) in ends.items():
        for last, (other_start, other_end) in ends.items():
            if middle == other_start and first != last and draw(st.booleans()):
                attributes = {"from": first, "to": last, "fromLane": "0", "toLane": "0"}
                if other_end == start:
                    attributes["dir"] = "t"
                ET.SubElement(root, "connection", **attributes)
    return root


def _passenger_graph(root):
    """Roads a car may use and the turns between them, read directly from the tree."""
    active = {edge.get("id") for edge in root.findall("edge") if "passenger" in edge.find("lane").get("allow").split()}
    graph = {key: set() for key in active}
    for row in root.findall("connection"):
        if row.get("from") in active and row.get("to") in active:
            graph[row.get("from")].add(row.get("to"))
    lengths = {edge.get("id"): float(edge.find("lane").get("length")) for edge in root.findall("edge")}
    return graph, lengths


def _reachable(graph, start, allowed):
    seen, pending = {start}, deque([start])
    while pending:
        for target in graph[pending.popleft()] & allowed:
            if target not in seen:
                seen.add(target)
                pending.append(target)
    return seen


def _slow_distances(graph, lengths, start, allowed, costs):
    """Bellman-Ford over road lengths plus turn costs: the reference for ``_paths``."""
    distances = {start: lengths[start]}
    for _ in range(len(graph) + 1):
        for key in list(distances):
            for target in graph[key] & allowed:
                candidate = distances[key] + lengths[target] + costs.get((key, target), 0.0)
                if candidate < distances.get(target, math.inf):
                    distances[target] = candidate
    return distances


@given(root=road_networks(), keep_tier=st.sampled_from(ROAD_HIERARCHY_TIERS), data=st.data())
def test_selection_partitions_every_road_and_keeps_the_tier_and_the_protected_roads(root, keep_tier, data):
    """145c30f7: every source road is selected or excluded exactly once, every road at or above the kept tier and
    every protected road is selected, and the source tree is not changed."""
    ids = sorted(edge.get("id") for edge in root.findall("edge"))
    protected = data.draw(st.lists(st.sampled_from(ids), unique=True, max_size=2))
    before = ET.tostring(root)
    report = select_road_hierarchy(root, keep_tier=keep_tier, protected_edge_ids=protected)

    selected, excluded = report["selected_edge_ids"], report["excluded_edge_ids"]
    assert sorted(selected + excluded) == ids and not set(selected) & set(excluded)
    assert (report["source_road_count"], report["selected_road_count"]) == (len(ids), len(selected))
    assert [row["edge_id"] for row in report["roads"]] == ids
    kept_tiers = ROAD_HIERARCHY_TIERS[:ROAD_HIERARCHY_TIERS.index(keep_tier) + 1]
    for row, edge in zip(report["roads"], sorted(root.findall("edge"), key=lambda item: item.get("id"))):
        tier = road_hierarchy_tier(edge.get("type"))
        assert row["tier"] == tier and row["selected"] == (row["edge_id"] in selected)
        assert ("class_threshold" in row["reasons"]) == (tier in kept_tiers)
        assert ("unclassified_source_type_review" in row["reasons"]) == (tier == "unknown")
        assert ("protected_road" in row["reasons"]) == (row["edge_id"] in protected)
        if set(row["reasons"]) & _CORE_REASONS:
            assert row["selected"]
        assert row["reasons"] == ["below_selected_tier"] or row["selected"]
    assert ET.tostring(root) == before


@given(root=road_networks())
def test_selection_before_repairs_grows_with_the_kept_tier(root):
    """145c30f7: lowering the tier threshold never drops a road kept by class, protection or as a boundary approach."""
    previous: set[str] = set()
    for tier in ROAD_HIERARCHY_TIERS:
        report = select_road_hierarchy(root, keep_tier=tier)
        seeded = {row["edge_id"] for row in report["roads"]
                  if set(row["reasons"]) & (_CORE_REASONS | {"boundary_approach"})}
        assert previous <= seeded
        previous = seeded


@given(root=road_networks())
def test_default_movements_repair_main_roads_only_and_boundaries_stay_at_the_first_cut(root):
    """83ee56b2: without declared movements a connection repair joins two main roads and never a side approach, a
    side approach without retained access to a main road is listed instead, and the traffic boundaries are those of
    the cut before any repair."""
    graph, _ = _passenger_graph(root)
    report = select_road_hierarchy(root)
    reasons = {row["edge_id"]: row["reasons"] for row in report["roads"]}
    core = {key for key, values in reasons.items() if set(values) & _CORE_REASONS} & graph.keys()

    for repair in report["connection_repairs"]:
        assert repair["from"] in core and repair["to"] in core
        assert all(reasons[key] == ["required_connection"] for key in repair["added_edges"])
        assert all(last in graph[first] for first, last in zip(repair["source_path"], repair["source_path"][1:]))
    for zone in report["boundaries"]:
        for key in zone["entry_edges"] + zone["exit_edges"]:
            assert reasons[key] != ["required_connection"]
    first_cut = {key for key, values in reasons.items() if values not in (["required_connection"], ["below_selected_tier"])}
    reverse = {key: {other for other in graph if key in graph[other]} for key in graph}
    for row in report["unserved_source_boundaries"]:
        network = graph if row["direction"] == "entry" else reverse
        assert row["edge_id"] not in core
        assert not _reachable(network, row["edge_id"], first_cut) & core


@given(root=road_networks())
def test_every_reported_movement_is_drivable_in_the_selection_and_never_shorter_than_in_the_source(root):
    """83ee56b2, 7ad97367: each movement can be driven over selected roads only, its source length is the shortest
    source path, and the selected path is never shorter than that."""
    graph, lengths = _passenger_graph(root)
    report = select_road_hierarchy(root)
    selected = set(report["selected_edge_ids"])
    for row in report["movements"]:
        assert row["to"] in _reachable(graph, row["from"], selected)
        source = _slow_distances(graph, lengths, row["from"], set(graph), {})[row["to"]]
        chosen = _slow_distances(graph, lengths, row["from"], selected, {})[row["to"]]
        assert row["source_length_m"] == pytest.approx(source) and row["selected_length_m"] == pytest.approx(chosen)
        assert row["added_length_m"] == pytest.approx(chosen - source) and row["added_length_m"] >= -1e-9
    worst = report["worst_detour"]
    assert worst is None or worst in report["movements"]


@given(root=road_networks(), data=st.data())
def test_a_declared_movement_is_kept_through_source_roads_or_refused(root, data):
    """83ee56b2: a declared movement between two retained roads is either drivable in the final selection or, when
    the source network has no path for it, refused; it is never dropped silently."""
    graph, _ = _passenger_graph(root)
    baseline = set(select_road_hierarchy(root)["selected_edge_ids"]) & graph.keys()
    assume(len(baseline) >= 2)
    pairs = data.draw(st.lists(st.tuples(st.sampled_from(sorted(baseline)), st.sampled_from(sorted(baseline)))
                               .filter(lambda pair: pair[0] != pair[1]), min_size=1, max_size=3, unique=True))
    supported = all(last in _reachable(graph, first, set(graph)) for first, last in pairs)
    if not supported:
        with pytest.raises(ValueError, match="not supported by the source network"):
            select_road_hierarchy(root, required_movements=pairs)
        return
    report = select_road_hierarchy(root, required_movements=pairs)
    selected = set(report["selected_edge_ids"])
    assert baseline <= selected and report["movement_basis"] == "explicit"
    assert sorted((row["from"], row["to"]) for row in report["movements"]) == sorted(pairs)
    for first, last in pairs:
        assert last in _reachable(graph, first, selected)


@given(root=road_networks(), minimum=st.sampled_from([0.3, 1.0, 7.5, 50.0]))
def test_entry_context_adds_real_upstream_roads_and_names_every_entry_it_could_not_lengthen(root, minimum):
    """1874d902: an entry shorter than the requested length is extended along source turns that are not turnarounds,
    the selection only grows, the added roads are marked as context, and every entry still too short is listed."""
    graph, _ = _passenger_graph(root)
    turnarounds = {(row.get("from"), row.get("to")) for row in root.findall("connection") if row.get("dir") == "t"}
    lane_length = {edge.get("id"): float(edge.find("lane").get("length")) for edge in root.findall("edge")}
    baseline = select_road_hierarchy(root)
    report = select_road_hierarchy(root, entry_min_lane_length_m=minimum)
    context = report["entry_insertion_context"]
    reasons = {row["edge_id"]: row["reasons"] for row in report["roads"]}

    assert set(baseline["selected_edge_ids"]) <= set(report["selected_edge_ids"])
    assert baseline["entry_insertion_context"] is None and context["minimum_lane_length_m"] == minimum
    added = set()
    for extension in context["extensions"]:
        path = extension["source_path"]
        assert path[-1] == extension["entry_edge"] and path[:-1] == extension["added_edges"]
        for first, last in zip(path, path[1:]):
            assert last in graph[first] and (first, last) not in turnarounds
        assert not any(key.startswith("-") and key[1:] in path for key in path)
        assert lane_length[path[0]] >= minimum == context["minimum_lane_length_m"]
        assert extension["new_entry_lane_length_m"] == lane_length[path[0]]
        added.update(extension["added_edges"])
    assert set(report["selected_edge_ids"]) - set(baseline["selected_edge_ids"]) == added
    assert all(reasons[key] == ["entry_insertion_context"] for key in added)
    final_entries = {key for zone in report["boundaries"] for key in zone["entry_edges"]}
    assert report["boundaries"] == report["final_cut_attachments"]
    assert [row["edge_id"] for row in context["unresolved_entries"]] == sorted(
        key for key in final_entries if lane_length[key] < minimum)


@given(root=road_networks(way_ids=True), data=st.data())
def test_protected_ways_and_edges_carry_their_declared_evidence_and_unknown_ones_fail(root, data):
    """95ccd333: every road of a protected OSM way and every protected edge is selected with the evidence declared
    for it, evidence for an unprotected edge is refused, and a protected way absent from the network fails."""
    ids = sorted(edge.get("id") for edge in root.findall("edge"))
    ways = sorted({key.lstrip("-").split("#")[0] for key in ids})
    chosen_ways = data.draw(st.lists(st.sampled_from(ways), unique=True, max_size=2))
    chosen_edges = data.draw(st.lists(st.sampled_from(ids), unique=True, max_size=2))
    evidence = {key: {"basis": f"count station on {key}"} for key in chosen_edges if data.draw(st.booleans())}
    report = select_road_hierarchy(root, protected_way_ids=chosen_ways, protected_edge_ids=chosen_edges,
                                   protected_edge_evidence=evidence)
    of_ways = {key for key in ids if key.lstrip("-").split("#")[0] in chosen_ways}
    assert report["protected_edge_ids"] == sorted(of_ways | set(chosen_edges))
    for row in report["roads"]:
        key = row["edge_id"]
        expected = [{"basis": "declared_OSM_way", "way_id": key.lstrip("-").split("#")[0]}] if key in of_ways else []
        if key in chosen_edges:
            expected.append(evidence.get(key, {"basis": "declared_edge"}))
        assert row.get("protection_evidence", []) == expected
        assert row["selected"] or not expected

    outsiders = [key for key in ids if key not in chosen_edges]
    if outsiders:
        with pytest.raises(ValueError, match="explicitly protected"):
            select_road_hierarchy(root, protected_edge_ids=chosen_edges,
                                  protected_edge_evidence={outsiders[0]: {"basis": "guess"}})
    with pytest.raises(ValueError, match="absent from the source network"):
        select_road_hierarchy(root, protected_way_ids=[*chosen_ways, "999"])
    with pytest.raises(ValueError, match="absent from the source network"):
        select_road_hierarchy(root, protected_edge_ids=[*chosen_edges, "no-such-road"])


@given(root=road_networks(), data=st.data())
def test_shortest_paths_agree_with_a_slow_reference_under_turn_costs(root, data):
    """41b78028: path lengths count every road once plus the cost of each turn taken, as a Bellman-Ford pass does,
    and the recorded predecessors rebuild a path of exactly that length."""
    graph, lengths = _passenger_graph(root)
    assume(graph)
    start = data.draw(st.sampled_from(sorted(graph)))
    allowed = set(data.draw(st.lists(st.sampled_from(sorted(graph)), unique=True))) | {start}
    turns = sorted((first, last) for first, targets in graph.items() for last in targets)
    costs = {turn: data.draw(st.sampled_from([0.0, 0.5, 12.0])) for turn in turns if data.draw(st.booleans())}
    distances, previous = _paths(graph, lengths, start, allowed, transition_costs=costs)
    expected = _slow_distances(graph, lengths, start, allowed, costs)
    assert distances.keys() == expected.keys()
    for target, distance in distances.items():
        assert distance == pytest.approx(expected[target])
        path = road_hierarchy._path(previous, start, target)
        assert set(path) <= allowed and path[0] == start
        assert distance == pytest.approx(sum(lengths[key] for key in path)
                                         + sum(costs.get(turn, 0.0) for turn in zip(path, path[1:])))


@given(data=st.data())
def test_every_changed_signal_program_falls_into_exactly_one_scope_group(data):
    """7ad97367: a signal program change is reported once, as removed with its junction, removed at a dead end,
    removed at a retained junction, changed, added or of unknown owner, by where its source junctions are now."""
    programs = [f"tl{index}" for index in range(data.draw(st.integers(0, 6)))]
    nodes = [f"n{index}" for index in range(4)]
    source, candidate = ET.Element("net"), ET.Element("net")
    owners: dict[str, set[str]] = {key: set() for key in programs}
    for index, key in enumerate(programs):
        for position, node in enumerate(data.draw(st.lists(st.sampled_from(nodes), unique=True, max_size=2))):
            edge = f"e{index}_{position}"
            ET.SubElement(source, "edge", id=edge, to=node)
            ET.SubElement(source, "connection", **{"from": edge}, tl=key)
            owners[key].add(node)
    kept = {node: data.draw(st.sampled_from(["dead_end", "priority", "traffic_light"]))
            for node in nodes if data.draw(st.booleans())}
    for node, kind in kept.items():
        ET.SubElement(candidate, "junction", id=node, type=kind)
    changes = {key: {"source": data.draw(st.sampled_from([None, {"program": "0"}])),
                     "candidate": data.draw(st.sampled_from([None, {"program": "1"}]))} for key in programs}

    groups = _signal_scope_changes(source, candidate, {"unexpected_changes": changes})

    assert sorted(key for values in groups.values() for key in values) == sorted(programs)
    for kind, values in groups.items():
        assert values == sorted(values)
        for key in values:
            change, here = changes[key], owners[key] & kept.keys()
            if change["candidate"]:
                expected = "changed_retained" if change["source"] else "added"
            elif not owners[key]:
                expected = "unresolved_removed_owner"
            elif not here:
                expected = "removed_with_junction"
            elif all(kept[node] == "dead_end" for node in here):
                expected = "removed_at_dead_end"
            else:
                expected = "removed_at_retained_junction"
            assert kind == expected


@settings(max_examples=25)
@given(root=road_networks(), data=st.data())
def test_a_selection_that_is_not_a_partition_of_the_source_roads_is_refused_before_anything_is_written(root, data):
    """8fcbde9e: a road selection is materialised only when it lists every source road exactly once with matching
    counts; anything else is refused, writes nothing and leaves the source file as it was."""
    plan = select_road_hierarchy(root, keep_tier="local")
    mutation = data.draw(st.sampled_from(["duplicate", "drop", "unknown", "both_sides", "count"]))
    selected, excluded = list(plan["selected_edge_ids"]), list(plan["excluded_edge_ids"])
    assume(selected)
    if mutation == "duplicate":
        selected.append(selected[0])
    elif mutation == "drop":
        selected.pop()
    elif mutation == "unknown":
        excluded.append("no-such-road")
    elif mutation == "both_sides":
        excluded.append(selected[0])
    broken = {**plan, "selected_edge_ids": selected, "excluded_edge_ids": excluded,
              "selected_road_count": plan["selected_road_count"] + (mutation == "count")}
    with tempfile.TemporaryDirectory() as directory:
        source, output = Path(directory) / "source.net.xml", Path(directory) / "out"
        ET.ElementTree(root).write(source, encoding="utf-8")
        digest = file_sha256(source)
        with pytest.raises(ValueError, match="Partition the complete source road inventory"):
            materialize_road_selection(net_file=source, output_dir=output, selection=broken)
        assert not output.exists() and file_sha256(source) == digest


@settings(max_examples=25)
@given(root=road_networks(), everything=st.booleans())
def test_a_selection_that_removes_nothing_or_everything_runs_no_conversion_and_reports_no_effect(root, everything):
    """8fcbde9e, AGENTS rule 1 and 5: a selection with nothing to remove or nothing to keep reports ``no_effect``
    without a native conversion or a candidate, and the source bytes are unchanged."""
    ids = sorted(edge.get("id") for edge in root.findall("edge"))
    plan = select_road_hierarchy(root, keep_tier="local")
    plan.update(selected_edge_ids=ids if everything else [], excluded_edge_ids=[] if everything else ids,
                selected_road_count=len(ids) if everything else 0)
    with tempfile.TemporaryDirectory() as directory:
        source, output = Path(directory) / "source.net.xml", Path(directory) / "out"
        ET.ElementTree(root).write(source, encoding="utf-8")
        digest = file_sha256(source)
        with mock.patch.object(road_hierarchy, "run_command", side_effect=AssertionError("no conversion is needed")):
            report = materialize_road_selection(net_file=source, output_dir=output, selection=plan)
        assert (report["status"], report["native_conversion_count"]) == ("no_effect", 0)
        assert report["reason"] == ("all_roads_retained" if everything else "no_roads_selected")
        assert "candidate" not in report and not (output / "selected.net.xml").exists()
        assert report["source_unchanged"] and file_sha256(source) == digest
        with pytest.raises(ValueError, match="new output directory"):
            materialize_road_selection(net_file=source, output_dir=output, selection=plan)


_XML_NAMES = st.sampled_from(["net", "routes", "edge", "nets", "additional"])


@st.composite
def native_outputs(draw):
    """What a conversion may leave behind: a document with any root, possibly cut short or followed by a second root."""
    root = ET.Element(draw(_XML_NAMES), version="1.20")
    for index in range(draw(st.integers(0, 4))):
        child = ET.SubElement(root, draw(_XML_NAMES), id=f"c{index}")
        if draw(st.booleans()):
            ET.SubElement(child, "lane", id=f"c{index}_0")
    document = ET.tostring(root)
    shape = draw(st.sampled_from(["whole", "whole", "cut", "doubled", "empty"]))
    if shape == "cut":
        return document[:draw(st.integers(0, len(document) - 1))]
    if shape == "doubled":
        return document + document
    return b"" if shape == "empty" else document


@settings(max_examples=40)
@given(output=native_outputs(), returncode=st.sampled_from([0, 0, 1]))
def test_native_output_counts_only_when_it_parses_as_a_whole_network_document(output, returncode):
    """7e33525f, 83ee56b2: the streamed check of a native output accepts exactly the files a whole-document parse
    reads as a ``net`` after a successful run, reports the same parse error otherwise, and releases the file."""
    def native(command, **kwargs):
        Path(command[command.index("--output-file") + 1]).write_bytes(output)
        return CommandResult(command=command, cwd=str(kwargs["cwd"]), status="pass" if returncode == 0 else "fail",
                             returncode=returncode)

    try:
        expected = None if ET.fromstring(output).tag == "net" else "Native output root is not a SUMO network."
    except ET.ParseError as error:
        expected = str(error)
    with tempfile.TemporaryDirectory() as directory:
        proposal = Path(directory) / "proposal.net.xml"
        with mock.patch.object(road_hierarchy, "run_command", native):
            _, attempt, successful = road_hierarchy.run_native_keep(Path(directory) / "in.net.xml",
                                                                    Path(directory) / "keep.txt", proposal)
        assert successful == (returncode == 0 and expected is None)
        assert attempt["output"]["sha256"] == file_sha256(proposal)
        if returncode != 0:
            assert attempt["output"]["status"] == "incomplete_native_output"
        elif expected is None:
            assert attempt["output"]["status"] == "complete"
        else:
            assert (attempt["output"]["status"], attempt["output"]["error"]) == ("invalid_native_output", expected)
        proposal.unlink()
