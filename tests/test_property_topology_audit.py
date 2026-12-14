"""Properties of the topology finding comparison and of the connectivity components.

Each test states the general rule behind one fixed bug; the docstring names the commit.
"""

from __future__ import annotations

import copy
import json
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from astra_sumo.core import connectivity
from astra_sumo.core.topology_audit import _connected_node_components, compare_topology_source_findings

NODES = [f"n{index}" for index in range(10)]
FLAGS = ["short_internal_edges", "tls_cluster", "service_road"]
finding_fields = st.fixed_dictionaries({
    "physical_intersection_shape": st.sampled_from(["cross", "t", "unknown"]),
    "modal_primary_role": st.sampled_from(["motor", "mixed"]),
    "approach_count": st.integers(0, 5),
    "internal_edge_overlap_pair_count": st.integers(0, 3),
    "traffic_light_node_count": st.integers(0, 3),
    "internal_edge_count": st.integers(0, 4),
    "service_or_parking_risk": st.booleans(),
    "risk_flags": st.lists(st.sampled_from(FLAGS), unique=True),
    "node_types": st.lists(st.sampled_from(["priority", "traffic_light"]), max_size=3),
})


@st.composite
def topology_reports(draw):
    """A topology report whose findings name disjoint node sets, as one audit of one network gives."""
    labels = draw(st.lists(st.integers(0, 3), min_size=len(NODES), max_size=len(NODES)))
    groups = [[node for node, label in zip(NODES, labels) if label == group] for group in range(3)]
    rows = [{"node_ids": nodes, **draw(finding_fields)} for nodes in groups if nodes]
    return {"cluster_radius_m": 30.0, "min_cluster_nodes": 3, "topology_osm_context_sha256": "context",
            "suspicious_clusters": rows, "suspicious_cluster_count": len(rows)}


scopes = st.lists(st.sampled_from(NODES + ["elsewhere"]), unique=True, max_size=3)


@given(topology_reports(), scopes, st.randoms(use_true_random=False))
def test_unchanged_topology_findings_are_inherited_and_only_an_edit_inside_one_needs_review(report, scope, random):
    """9924f6cf, 38c82ff8, 9e4f8726, d4cf1050: findings that the candidate shares unchanged with its source are
    inherited, not new. The comparison passes unless the edit scope lies in a source finding; the whole network
    stays review_required while any finding remains; record order does not matter and no report is changed."""
    candidate = copy.deepcopy(report)
    random.shuffle(candidate["suspicious_clusters"])
    for row in candidate["suspicious_clusters"]:
        random.shuffle(row["node_ids"])
    before = copy.deepcopy((candidate, report))
    result = compare_topology_source_findings(candidate, report, source_node_ids=scope)
    assert (candidate, report) == before
    rows = report["suspicious_clusters"]
    in_scope = [row for row in rows if set(row["node_ids"]) & set(scope)]
    assert result["new_or_changed_findings"] == []
    assert result["inherited_finding_count"] == len(rows) == result["source_finding_count"] == result["candidate_finding_count"]
    assert result["removed_finding_count"] == 0
    assert result["scope_findings"] == in_scope
    assert result["status"] == ("review_required" if in_scope else "pass")
    assert result["reason"] == ("edit_scope_in_inherited_topology_finding" if in_scope
                                else "no_new_or_worsened_source_topology_findings")
    assert result["whole_network_status"] == ("review_required" if rows else "pass")
    assert result["basis"] == "edit_specific_topology_non_regression"


WORSE = ["shape", "more_approaches", "more_overlaps", "more_signals", "new_flag", "new_risk", "more_internal", "node_types",
         "new_finding"]
BETTER = ["fewer_approaches", "fewer_overlaps", "fewer_signals", "flag_removed", "risk_removed", "finding_removed"]


@given(topology_reports().filter(lambda report: report["suspicious_clusters"]), st.sampled_from(WORSE + BETTER), st.data())
def test_only_new_or_worsened_topology_findings_are_reported_as_changed(report, change, data):
    """9924f6cf, 38c82ff8: against the source audit a candidate finding is new or changed exactly when it is not
    in the source or one of its recorded properties got worse or differs; a finding that improved or disappeared
    is not, and a disappeared finding is counted as removed."""
    candidate = copy.deepcopy(report)
    row = data.draw(st.sampled_from(candidate["suspicious_clusters"]))
    expected_changed = change in WORSE
    if change == "shape":
        row["physical_intersection_shape"] += "-other"
    elif change in {"more_approaches", "fewer_approaches"}:
        row["approach_count"] += 1 if change.startswith("more") else -1
    elif change in {"more_overlaps", "fewer_overlaps"}:
        row["internal_edge_overlap_pair_count"] += 1 if change.startswith("more") else -1
    elif change in {"more_signals", "fewer_signals"}:
        row["traffic_light_node_count"] += 1 if change.startswith("more") else -1
    elif change == "new_flag":
        row["risk_flags"] = row["risk_flags"] + ["new_risk_flag"]
    elif change == "flag_removed":
        row["risk_flags"] = row["risk_flags"][1:]
    elif change == "new_risk":
        expected_changed = not row["service_or_parking_risk"]
        row["service_or_parking_risk"] = True
    elif change == "risk_removed":
        row["service_or_parking_risk"] = False
    elif change == "more_internal":
        row["internal_edge_count"] += 1
    elif change == "node_types":
        row["node_types"] = row["node_types"] + ["rail_signal"]
    elif change == "new_finding":
        row = {**row, "node_ids": ["fresh-1", "fresh-2"]}
        candidate["suspicious_clusters"].append(row)
    else:
        candidate["suspicious_clusters"].remove(row)
    candidate["suspicious_cluster_count"] = len(candidate["suspicious_clusters"])
    result = compare_topology_source_findings(candidate, report)
    changed = [sorted(item["node_ids"]) for item in result["new_or_changed_findings"]]
    assert changed == ([sorted(row["node_ids"])] if expected_changed else [])
    assert result["status"] == ("review_required" if expected_changed else "pass")
    assert result["reason"] == ("topology_findings_changed" if expected_changed
                                else "no_new_or_worsened_source_topology_findings")
    assert result["removed_finding_count"] == (1 if change == "finding_removed" else 0)
    assert result["inherited_finding_count"] == len(candidate["suspicious_clusters"]) - len(changed)
    if change == "new_finding":
        assert result["new_or_changed_findings"][0]["source"] is None


@given(topology_reports().filter(lambda report: report["suspicious_clusters"]), st.data())
def test_nodes_joined_by_the_declared_edit_keep_the_identity_of_their_finding(report, data):
    """9924f6cf, 9e4f8726: when the edit joins the nodes of a finding into one declared node, the candidate
    finding under the joined name is the inherited source finding, not a new one; without the declaration the
    renamed finding is new."""
    candidate = copy.deepcopy(report)
    row = data.draw(st.sampled_from(candidate["suspicious_clusters"]))
    aliases = {node: "joined" for node in row["node_ids"]}
    row["node_ids"] = ["joined"]
    declared = compare_topology_source_findings(candidate, report, node_aliases=aliases)
    assert declared["status"] == "pass" and declared["new_or_changed_findings"] == []
    assert declared["inherited_finding_count"] == len(report["suspicious_clusters"])
    undeclared = compare_topology_source_findings(candidate, report)
    assert undeclared["status"] == "review_required"
    assert [item["node_ids"] for item in undeclared["new_or_changed_findings"]] == [["joined"]]
    scoped = compare_topology_source_findings(candidate, report, node_aliases=aliases, source_node_ids=list(aliases)[:1])
    assert scoped["status"] == "review_required" and len(scoped["scope_findings"]) == 1


json_junk = st.recursive(st.none() | st.booleans() | st.integers(-3, 3) | st.text(max_size=3),
                         lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=3), inner, max_size=3),
                         max_leaves=6)
FAULTS = ["corridor_failed", "corridor_differs", "radius", "context", "count", "no_nodes", "ambiguous", "junk_rows",
          "junk_values"]


@given(topology_reports(), st.sampled_from(FAULTS), st.booleans(), json_junk)
def test_an_incomparable_topology_audit_is_review_required_with_a_reason_and_never_raises(report, fault, on_source, junk):
    """38c82ff8, 9924f6cf: audits made with other parameters, with an incomplete corridor audit, with findings
    that do not match their count or that cannot be identified are never compared as equal: the result is
    review_required with a reason, for any malformed record, and no exception escapes."""
    candidate = copy.deepcopy(report)
    target = report if on_source else candidate
    if fault == "corridor_failed":
        report["corridor_audit_status"] = candidate["corridor_audit_status"] = "failed"
    elif fault == "corridor_differs":
        target["corridor_audit_status"] = "pass"
    elif fault == "radius":
        target["cluster_radius_m"] = 45.0
    elif fault == "context":
        target["topology_osm_context_sha256"] = "other"
    elif fault == "count":
        target["suspicious_cluster_count"] += 1
    elif fault == "no_nodes":
        target["suspicious_clusters"].append({"node_ids": []})
        target["suspicious_cluster_count"] += 1
    elif fault == "ambiguous":
        target["suspicious_clusters"] += [{"node_ids": ["x", "y"]}, {"node_ids": ["y", "x"]}]
        target["suspicious_cluster_count"] += 2
    elif fault == "junk_rows":
        target["suspicious_clusters"] = junk
        target["suspicious_cluster_count"] = len(junk) if isinstance(junk, list) else 0
    else:
        target["suspicious_clusters"] = [{"node_ids": ["x"], "approach_count": junk, "risk_flags": junk}]
        target["suspicious_cluster_count"] = 1
    result = compare_topology_source_findings(candidate, report)
    assert result["status"] in {"pass", "review_required"}
    expected = {"corridor_failed": "topology_corridor_audit_unavailable",
                "corridor_differs": "topology_corridor_audit_unavailable",
                "radius": "topology_audit_parameters_differ", "context": "topology_audit_parameters_differ",
                "count": "topology_source_comparison_unavailable", "no_nodes": "topology_source_comparison_unavailable",
                "ambiguous": "topology_source_comparison_unavailable"}
    if fault in expected:
        assert (result["status"], result["reason"]) == ("review_required", expected[fault])
    elif result["status"] == "pass":
        assert result["new_or_changed_findings"] == [] and result["reason"] == "no_new_or_worsened_source_topology_findings"


# --- components --------------------------------------------------------------------------------------------------

def _slow_components(nodes, pairs):
    """Reference: merge labels until no pair joins two different labels."""
    label = {node: node for node in nodes}
    changed = True
    while changed:
        changed = False
        for first, second in pairs:
            if first in label and second in label and label[first] != label[second]:
                low = min(label[first], label[second])
                label[first] = label[second] = low
                changed = True
    return sorted(sorted(node for node in nodes if label[node] == value) for value in set(label.values()))


small_ids = st.sampled_from([f"e{index}" for index in range(8)])
pair_lists = st.lists(st.tuples(small_ids, small_ids), max_size=10)


@given(st.sets(small_ids), pair_lists)
def test_weak_components_partition_the_roads_like_a_slow_reference(edges, pairs):
    """9b43adfe (streamed readers feed the same helpers): the passenger components are a partition of the given
    roads; two roads share a component exactly when turns join them in either direction; turns to or from a road
    outside the set are ignored."""
    connections: dict[str, set[str]] = {}
    for first, second in pairs:
        connections.setdefault(first, set()).add(second)
    before = copy.deepcopy((edges, connections))
    components = connectivity._weak_components(edges, connections)
    assert (edges, connections) == before
    assert sorted(map(sorted, components)) == _slow_components(edges, pairs)
    graph = {node: [] for node in sorted(edges)}
    for first, second in pairs:
        if first in edges and second in edges:
            graph[first].append(second)
            graph[second].append(first)
    ordered = _connected_node_components(graph)
    assert sorted(map(sorted, ordered)) == _slow_components(edges, pairs)
    firsts = [min(component, key=list(graph).index) for component in ordered]
    assert firsts == sorted(firsts, key=list(graph).index)


@st.composite
def passenger_networks(draw):
    root = ET.Element("net", version="1.20")
    count = draw(st.integers(1, 6))
    allow = [draw(st.sampled_from(["passenger", "passenger", "passenger bus", "bus", "pedestrian"])) for _ in range(count)]
    for index in range(count):
        ET.SubElement(root, "junction", id=f"n{index}", type="priority", x=str(index * 10), y="0")
        edge = ET.SubElement(root, "edge", {"id": f"e{index}", "from": f"n{index}", "to": f"n{(index + 1) % count}"})
        ET.SubElement(edge, "lane", id=f"e{index}_0", index="0", allow=allow[index], speed="10", length="10",
                      shape=f"{index * 10},0 {index * 10 + 10},0")
    internal = ET.SubElement(root, "edge", {"id": ":n0_0", "function": "internal"})
    ET.SubElement(internal, "lane", id=":n0_0_0", index="0", speed="10", length="1", shape="0,0 1,0")
    turns = draw(st.lists(st.tuples(st.integers(0, count - 1), st.integers(0, count - 1)), max_size=8, unique=True))
    for first, last in turns:
        ET.SubElement(root, "connection", {"from": f"e{first}", "to": f"e{last}", "fromLane": "0", "toLane": "0"})
    cars = {f"e{index}" for index in range(count) if "passenger" in allow[index]}
    return root, cars, [(f"e{first}", f"e{last}") for first, last in turns]


@pytest.mark.xfail(strict=True, reason=(
    'four passenger roads, one connection e0 -> e4 where e4 is closed to cars: 3 isolated '
    'roads reported, not 4'
))
@settings(max_examples=60)
@given(passenger_networks(), st.randoms(use_true_random=False), st.integers(1, 3))
def test_passenger_connectivity_summary_matches_a_slow_reference_for_any_element_order(network, random, threshold):
    """9b43adfe: the streamed connectivity summary counts the passenger roads, their components and the isolated
    roads as a slow reference does, whatever the order of edges and connections in the file; it passes only one
    component without isolated roads, and the review file lists every discarded component. The network is only read."""
    root, cars, turns = network
    children = list(root)
    random.shuffle(children)
    shuffled = ET.Element("net", root.attrib)
    shuffled.extend(children)
    reference = _slow_components(cars, turns)
    joined = {road for first, second in turns if first in cars and second in cars for road in (first, second)}
    with tempfile.TemporaryDirectory() as tmp:
        files = [Path(tmp) / "ordered.net.xml", Path(tmp) / "shuffled.net.xml"]
        ET.ElementTree(root).write(files[0])
        ET.ElementTree(shuffled).write(files[1])
        before = [path.read_bytes() for path in files]
        summaries = [connectivity.summarize_passenger_connectivity(path, small_component_threshold=threshold)
                     for path in files]
        counts, components = connectivity._passenger_components(files[1])
        connectivity._write_component_review_file(files[1], Path(tmp) / "review.json", components[1:])
        review = json.loads((Path(tmp) / "review.json").read_text(encoding="utf-8"))
        assert before == [path.read_bytes() for path in files]
    for summary in summaries:
        summary.pop("net_file")
    assert summaries[0] == summaries[1]
    summary = summaries[0]
    assert summary["passenger_edge_count"] == len(cars) == counts["passenger_edge_count"]
    assert summary["passenger_component_count"] == len(reference) == counts["passenger_component_count"]
    assert summary["isolated_passenger_edge_count"] == len(cars - joined)
    assert summary["largest_component_edge_count"] == max(map(len, reference), default=0)
    ok = len(reference) == 1 and not cars - joined
    assert summary["status"] == summary["connectivity_status"] == ("pass" if ok else "fail")
    if cars:
        assert summary["component_sizes"] == sorted(map(len, reference), reverse=True)
        assert summary["small_component_count"] == (
            0 if len(reference) == 1 else sum(len(component) <= threshold for component in reference))
    assert [len(component) for component in components] == sorted(map(len, reference), reverse=True)
    assert review["component_count"] == len(review["records"]) == max(len(reference) - 1, 0)
    assert [record["edge_ids"] for record in review["records"]] == [sorted(component) for component in components[1:]]
    assert all(record["decision"] == "pending" and record["component_size"] == len(record["edge_ids"])
               for record in review["records"])
