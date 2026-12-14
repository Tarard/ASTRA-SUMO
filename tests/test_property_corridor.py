"""Properties of the corridor edit ledger, the candidate contracts and the corridor simplification helpers.

Each test states the general rule behind one fixed bug; the docstring names the commit.
"""

from __future__ import annotations

import copy
import json
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import pytest
from hypothesis import assume, given, settings, strategies as st
from sumolib.net.lane import get_allowed

from astra_sumo.core import corridor_edit_ledger as ledger
from astra_sumo.core import corridor_simplification as simplification
from astra_sumo.core.candidate_contracts import (
    _compare_persisted_fields,
    _normalize_semantic_allowances,
    REVIEWABLE_SEMANTIC_DELTA_KEYS,
    build_artifact_identity,
    file_sha256,
    validate_materialization_evidence,
    validate_routeability_evidence,
    validate_topology_evidence,
)

RELEASE_STATUS = {"pass", "review_required", "blocked"}
STATUS_WORDS = ["pass", "review_required", "blocked", "fail", "not_run", "needs_review", "unverified_endpoints",
                "completed", "partial", "measured", ""]

json_scalars = (st.none() | st.booleans() | st.integers(-10**9, 10**9)
                | st.floats(allow_nan=False, allow_infinity=False) | st.text(max_size=6))
# Coordinates reach the validators as tuples; the persisted file can only hold lists.
tuple_values = st.recursive(
    json_scalars,
    lambda inner: (st.lists(inner, max_size=3) | st.lists(inner, max_size=3).map(tuple)
                   | st.dictionaries(st.text(max_size=4), inner, max_size=3)),
    max_leaves=10)
field_names = st.lists(st.sampled_from(["a", "b", "c", "d", "e"]), min_size=1, max_size=5, unique=True)


@given(st.dictionaries(st.sampled_from(["a", "b", "c", "d", "e"]), tuple_values, max_size=5), field_names, st.data())
def test_persisted_comparison_ignores_tuple_serialisation_and_reports_every_changed_field(supplied, fields, data):
    """bc2efd80: a supplied report equals its own JSON file whether sequences are tuples or lists, and exactly the
    fields whose persisted value differs are reported."""
    persisted = json.loads(json.dumps(supplied))
    errors: list[dict] = []
    _compare_persisted_fields(supplied, persisted, tuple(fields), "role", errors)
    assert errors == []
    changed = data.draw(st.lists(st.sampled_from(fields), unique=True, min_size=1))
    for field in changed:
        persisted[field] = {"changed": persisted.get(field)}
    _compare_persisted_fields(supplied, persisted, tuple(fields), "role", errors)
    assert errors == [{"code": "role_evidence_content_mismatch", "fields": [f for f in fields if f in changed]}]


@given(st.sampled_from([float("nan"), float("inf"), {1, 2}, object(), {"x": float("-inf")}, b"bytes"]), tuple_values)
def test_persisted_comparison_reports_values_json_cannot_hold(value, other):
    """bc2efd80: a supplied value that JSON cannot represent is a mismatch, never an exception and never equal."""
    errors: list[dict] = []
    _compare_persisted_fields({"a": value, "b": other}, {"a": None, "b": json.loads(json.dumps(other))},
                              ("a", "b"), "role", errors)
    assert errors == [{"code": "role_evidence_content_mismatch", "fields": ["a"]}]


def _write_evidence(folder: Path, report: dict, manifest_schema: str, manifest_extra: dict | None = None) -> dict:
    """Persist a report and its manifest beside a candidate network, as the audits do."""
    net = folder / "candidate.net.xml"
    net.write_text("<net/>", encoding="utf-8")
    report = {**report, "net_file": str(net), "net_sha256": file_sha256(net),
              "report_file": str(folder / "report.json"), "manifest_file": str(folder / "manifest.json")}
    (folder / "report.json").write_text(json.dumps(report), encoding="utf-8")
    (folder / "manifest.json").write_text(json.dumps({
        "schema": manifest_schema, "status": report.get("status"), "net_file": str(net),
        "net_sha256": report["net_sha256"], **(manifest_extra or {})}), encoding="utf-8")
    return report


counts = st.integers(0, 4)
coverages = st.none() | st.fixed_dictionaries({
    "requested_count": counts, "routing_count": counts, "physical_count": counts, "logical_only_count": counts,
    "removed_endpoint_count": counts, "removed_endpoint_vehicle_ids": st.lists(st.sampled_from(["v0", "v1", "v2", "v3"]),
                                                                              max_size=4)},
    optional={"road_relative_count": counts})
routeability_reports = st.fixed_dictionaries({
    "schema": st.just("torii.routeability_audit.v2"),
    "status": st.sampled_from(["pass", "review_required", "blocked", "fail"]),
    "routeability_status": st.sampled_from(["pass", "not_run", "unverified_endpoints", "incomplete"]),
    "execution_status": st.sampled_from(["not_run", "completed", "partial"]),
    "reason": st.sampled_from(["no_diagnostic_od_pool", "unresolved_endpoint_mapping", "all_source_endpoints_removed",
                               "other"]),
    "attempts": st.sampled_from([[], [{"end": 60}]]),
    "route_generation": st.sampled_from([{"status": "not_run"}, {"status": "pass", "returncode": 0},
                                         {"status": "fail", "returncode": 1}]),
    "final_attempt": st.sampled_from([{}, {"inspection": {"status": "pass"},
                                           "vehicle_routes": {"status": "pass", "planned_count": 2, "complete_count": 2}}]),
    "od_policy": st.sampled_from([{}, {"endpoint_mapping": {"status": "review_required"}}]),
    "vehicle_count": counts, "routing_vehicle_count": counts, "cohort_coverage": coverages,
    "sampling": st.just({"points": ((0.5, 1.5), (2.0, 3.0))}),
})


@settings(max_examples=60)
@given(routeability_reports)
def test_routeability_evidence_never_promotes_an_unchecked_or_partial_run(report):
    """6cdc45d5, b2810d51, ddedffb2, 642b2f84, 32734fd8, bc2efd80: the routeability gate passes only a report that
    passed with no removed endpoint; a run that did not execute or left endpoints unverified is at most
    review_required and only without contradicting execution results; cohort counts must partition the requests."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        report = _write_evidence(folder, report, "torii.routeability_manifest.v2")
        before = {path.name: path.read_bytes() for path in folder.iterdir()}
        result = validate_routeability_evidence(report, candidate_net_file=folder / "candidate.net.xml")
        assert before == {path.name: path.read_bytes() for path in folder.iterdir()}
    assert result["status"] in RELEASE_STATUS
    coverage = report["cohort_coverage"]
    passed = report["status"] == "pass" and report["routeability_status"] == "pass"
    if result["status"] == "pass":
        assert passed and not (coverage or {}).get("removed_endpoint_count")
    if result["status"] == "review_required":
        assert report["status"] == "review_required"
        assert report["routeability_status"] in {"not_run", "unverified_endpoints"}
        if report["routeability_status"] == "not_run":
            assert report["attempts"] == [] and report["route_generation"] == {"status": "not_run"}
            assert result["execution_status"] == "not_run"
        else:
            assert report["route_generation"]["status"] == "pass" and report["final_attempt"]
            assert report["od_policy"] == {"endpoint_mapping": {"status": "review_required"}}
    if coverage is not None and result["status"] != "blocked":
        relative = coverage.get("road_relative_count", 0)
        assert coverage["requested_count"] == report["vehicle_count"] == (
            coverage["physical_count"] + relative + coverage["logical_only_count"] + coverage["removed_endpoint_count"])
        assert coverage["routing_count"] == report["routing_vehicle_count"] == (
            coverage["requested_count"] - coverage["removed_endpoint_count"])
        assert len(set(coverage["removed_endpoint_vehicle_ids"])) == coverage["removed_endpoint_count"]
    if passed and coverage is None:
        assert result["status"] == "pass", result["errors"]


COMPARED_ROUTEABILITY_FIELDS = ["status", "routeability_status", "vehicle_count", "attempts", "final_attempt",
                                "execution_status", "reason", "od_policy", "sampling", "route_generation"]


@settings(max_examples=40)
@given(st.sampled_from(COMPARED_ROUTEABILITY_FIELDS), st.sampled_from(["report", "manifest_net", "net_bytes"]))
def test_routeability_evidence_is_bound_to_its_persisted_file_and_network(field, fault):
    """6cdc45d5, bc2efd80: a passing report is accepted only while it equals its persisted file and the candidate
    network still has the recorded hash; any other supplied value or a changed network blocks."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        report = _write_evidence(folder, {
            "schema": "torii.routeability_audit.v2", "status": "pass", "routeability_status": "pass",
            "vehicle_count": 3, "attempts": [{"end": 60}], "final_attempt": {"end": 60},
            "sampling": {"points": ((0.5, 1.5),)}}, "torii.routeability_manifest.v2")
        net = folder / "candidate.net.xml"
        assert validate_routeability_evidence(report, candidate_net_file=net)["status"] == "pass"
        if fault == "report":
            report[field] = {"tampered": report.get(field)}
        elif fault == "manifest_net":
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            manifest["net_sha256"] = "0" * 64
            (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        else:
            net.write_text("<net><edge id='new'/></net>", encoding="utf-8")
        result = validate_routeability_evidence(report, candidate_net_file=net)
    assert result["status"] == "blocked" and result["errors"]


topology_reports = st.fixed_dictionaries({
    "schema": st.just("torii.topology_audit.v2"),
    "status": st.sampled_from(["pass", "review_required", "blocked", "fail"]),
    "topology_fragmentation_status": st.sampled_from(["pass", "needs_review", "blocked"]),
    "suspicious_cluster_count": st.integers(0, 2),
    "suspicious_clusters": st.just([{"node_ids": ["a", "b"], "centroid": (1.0, 2.0)}]),
}, optional={"corridor_audit_status": st.sampled_from(["pass", "not_run", "failed", "incomplete"])})


@settings(max_examples=60)
@given(topology_reports, st.booleans())
def test_topology_evidence_keeps_fragment_findings_and_incomplete_corridor_audits_for_review(report, manifest_agrees):
    """9924f6cf, 38c82ff8: topology evidence passes only when the audit passed and its corridor audit ran or was
    not asked for; findings that need review stay review_required, and the manifest must repeat both statuses."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        extra = {"topology_fragmentation_status": report["topology_fragmentation_status"] if manifest_agrees else "other"}
        report = _write_evidence(folder, report, "torii.topology_manifest.v2", extra)
        result = validate_topology_evidence(report, candidate_net_file=folder / "candidate.net.xml")
    assert result["status"] in RELEASE_STATUS
    fragments = (report["status"] in {"blocked", "review_required"}
                 and report["topology_fragmentation_status"] == "needs_review")
    passed = report["status"] == "pass" and report["topology_fragmentation_status"] == "pass"
    corridor_complete = report.get("corridor_audit_status", "not_run") in {"pass", "not_run"}
    expected = ("blocked" if not manifest_agrees or not (passed or fragments) else
                "review_required" if fragments or not corridor_complete else "pass")
    assert result["status"] == expected, result["errors"]


method_names = st.sampled_from(["stop_line_geometry_only", "permission_attributes", "speed", "netconvert2", "",
                                "direct"]) | st.text("abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=20)


@settings(max_examples=40)
@given(method_names)
def test_materialization_evidence_blocks_unknown_and_legacy_methods(method):
    """4b79bc41, 5d633492: only the known materialization methods can be verified; the retired stop-line length
    convention and any unknown method name block the candidate with a code that names the reason."""
    assume(method not in {"netconvert", "permission_attributes_only", "speed_attributes_only", "stop_line_edge_mean_3d"})
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        source, candidate = folder / "source.net.xml", folder / "candidate.net.xml"
        source.write_text("<net/>", encoding="utf-8")
        candidate.write_text("<net><edge id='a'/></net>", encoding="utf-8")
        report = {"schema": "torii.corridor_materialization.v1", "status": "pass",
                  "materialization_status": "variant_created_for_review", "candidate_variant_status": "review_only",
                  "command_result": {"status": "pass", "returncode": 0}, "command": [],
                  "materialization_method": method, "source_net_file": str(source),
                  "candidate_net_file": str(candidate), "source_sha256": file_sha256(source),
                  "candidate_sha256": file_sha256(candidate)}
        result = validate_materialization_evidence(report, source_net_file=source, candidate_net_file=candidate)
    codes = [error["code"] for error in result["errors"]]
    assert result["status"] == "blocked"
    assert ("legacy_stop_line_length_convention_requires_rebuild" if method == "stop_line_geometry_only"
            else "unknown_materialization_method") in codes


@settings(max_examples=40)
@given(st.binary(max_size=40), st.binary(max_size=40), st.booleans())
def test_artifact_identity_passes_only_for_two_distinct_existing_files(first, second, same_path):
    """f761f8f9 (contract kept since the first release): a candidate is identified only when source and candidate
    are different paths with different bytes; the hashes are those of the bytes and no file is changed."""
    with tempfile.TemporaryDirectory() as tmp:
        source, candidate = Path(tmp) / "source.net.xml", Path(tmp) / "candidate.net.xml"
        source.write_bytes(first)
        candidate.write_bytes(second)
        identity = build_artifact_identity(source, source if same_path else candidate)
        missing = build_artifact_identity(source, Path(tmp) / "absent.net.xml")
        assert (source.read_bytes(), candidate.read_bytes()) == (first, second)
        assert identity["source_sha256"] == file_sha256(source)
    assert identity["status"] == ("pass" if not same_path and first != second else "blocked")
    assert missing["status"] == "blocked" and missing["candidate_sha256"] == ""


@given(st.dictionaries(st.sampled_from(sorted(REVIEWABLE_SEMANTIC_DELTA_KEYS) + ["tls_count", "other"]),
                       st.integers(-3, 5) | st.sampled_from(["2", "x", None, 1.9, True]), max_size=5))
def test_semantic_allowances_keep_only_reviewable_nonnegative_integers(values):
    """f761f8f9 (contract kept since the first release): an allowance is kept only for a reviewable count and a
    nonnegative integer value, and normalising twice changes nothing."""
    normalized = _normalize_semantic_allowances(values)
    assert set(normalized) <= REVIEWABLE_SEMANTIC_DELTA_KEYS & set(values)
    assert all(type(value) is int and value >= 0 for value in normalized.values())
    assert _normalize_semantic_allowances(normalized) == normalized
    for key, value in values.items():
        if key in REVIEWABLE_SEMANTIC_DELTA_KEYS and type(value) is int and value >= 0:
            assert normalized[key] == value


# --- proposals ---------------------------------------------------------------------------------------------------

# marker -> (edge attributes, edge params, protected by structure)
PROTECTION_MARKERS = {
    "none": ({}, {}, False),
    "tunnel_attr": ({"tunnel": "yes"}, {}, True),
    "bridge_attr_case": ({"bridge": "Yes"}, {}, True),
    "tunnel_param_passage": ({}, {"tunnel": "building_passage"}, True),
    "bridge_param_viaduct": ({}, {"bridge": "viaduct"}, True),
    "bridge_param_no": ({}, {"bridge": "no"}, False),
    "tunnel_attr_zero": ({"tunnel": "0"}, {}, False),
    "bridge_param_false_case": ({}, {"bridge": "FALSE"}, False),
    "parking_aisle": ({}, {"service": "parking_aisle"}, True),
    "parking_amenity": ({}, {"amenity": "parking_entrance"}, True),
    "parking_facility": ({}, {"astra.parking.facility": "P1"}, True),
    "service_alley": ({}, {"service": "alley"}, False),
    "rail_type": ({"type": "railway.tram"}, {}, True),
    "walkingarea": ({"function": "walkingarea"}, {}, True),
}
LANE_VARIANTS = [{"speed": "10", "allow": "passenger", "length": "10", "shape": "0,0 10,0"},
                 {"speed": "10", "allow": "passenger", "length": "10", "shape": "0,0 5,1 10,0"},
                 {"speed": "13.9", "allow": "passenger", "length": "10", "shape": "0,0 10,0"},
                 {"speed": "10", "allow": "passenger bicycle", "length": "11", "shape": "0,0 10,0"}]


@st.composite
def proposal_networks(draw):
    """Edges between a few nodes, with clones, optional connections, signal links and protection markers."""
    root = ET.Element("net", version="1.20")
    nodes = [f"n{index}" for index in range(draw(st.integers(2, 5)))]
    for node in nodes:
        ET.SubElement(root, "junction", id=node, type="priority", x="0", y="0")
    records = []
    for index in range(draw(st.integers(1, 4))):
        record = {"from": draw(st.sampled_from(nodes)), "to": draw(st.sampled_from(nodes)),
                  "marker": draw(st.sampled_from(sorted(PROTECTION_MARKERS))) if draw(st.booleans()) else "none",
                  "lanes": draw(st.lists(st.integers(0, len(LANE_VARIANTS) - 1), min_size=1, max_size=2)),
                  "priority": draw(st.sampled_from(["1", "3"]))}
        records.append(record)
        if draw(st.booleans()):
            clone = copy.deepcopy(record)
            change = draw(st.sampled_from(["none", "none", "lanes", "priority", "marker", "to"]))
            if change == "lanes":
                clone["lanes"] = draw(st.lists(st.integers(0, len(LANE_VARIANTS) - 1), min_size=1, max_size=2))
            elif change == "priority":
                clone["priority"] = "7"
            elif change == "marker":
                clone["marker"] = draw(st.sampled_from(sorted(PROTECTION_MARKERS)))
            elif change == "to":
                clone["to"] = draw(st.sampled_from(nodes))
            records.append(clone)
    for index, record in enumerate(records):
        attrs, params, _ = PROTECTION_MARKERS[record["marker"]]
        edge = ET.SubElement(root, "edge", {"id": f"e{index}", "from": record["from"], "to": record["to"],
                                            "priority": record["priority"], "type": "residential", **attrs})
        for key, value in params.items():
            ET.SubElement(edge, "param", key=key, value=value)
        for lane, variant in enumerate(record["lanes"]):
            ET.SubElement(edge, "lane", {"id": f"e{index}_{lane}", "index": str(lane), **LANE_VARIANTS[variant]})
    names = [f"e{index}" for index in range(len(records))]
    for _ in range(draw(st.integers(0, 5))):
        attrs = {"from": draw(st.sampled_from(names)), "to": draw(st.sampled_from(names)),
                 "fromLane": str(draw(st.integers(0, 1))), "toLane": "0", "dir": draw(st.sampled_from(["s", "r"]))}
        if draw(st.integers(0, 5)) == 0:
            attrs.update(tl="signal", linkIndex="0")
        ET.SubElement(root, "connection", attrs)
    return root


def _edge_state(edge):
    """What must be equal for two roads to be the same road: every attribute but the identifiers."""
    return (sorted((key, value) for key, value in edge.attrib.items() if key != "id"),
            sorted((p.get("key"), p.get("value")) for p in edge.findall("param")),
            [sorted((key, value) for key, value in lane.attrib.items() if key != "id") for lane in edge.findall("lane")])


def _movements(root, edge_id):
    rows = Counter()
    for row in root.findall("connection"):
        if edge_id in (row.get("from"), row.get("to")):
            rows[tuple(sorted((key, "<self>" if key in {"from", "to"} and value == edge_id else value)
                              for key, value in row.attrib.items()))] += 1
    return rows


@settings(max_examples=60)
@given(proposal_networks(), st.randoms(use_true_random=False))
def test_delete_proposals_are_exactly_the_unprotected_duplicates_and_isolated_roads(root, random):
    """0eb5e5fd, 9142a2fa, 7b4abece, 3bda1e1a: a duplicate deletion is proposed exactly for a road whose stored
    attributes, lanes, parameters and incident movements equal those of a retained road with a smaller id; roads
    on a signal link, structures, parking and rail stay out; an isolated road is one whose two end nodes touch no
    other road. The network file is not changed and the proposals do not depend on element order."""
    edges = {edge.get("id"): edge for edge in root.findall("edge")}
    signalised = {row.get(key) for row in root.findall("connection") if row.get("tl") for key in ("from", "to")}
    protected = {key for key, edge in edges.items()
                 if any(marker[2] and all(edge.get(k) == v for k, v in marker[0].items()) and marker[0]
                        for marker in PROTECTION_MARKERS.values())
                 or any(marker[2] and marker[1] and all(
                     (k, v) in {(p.get("key"), p.get("value")) for p in edge.findall("param")}
                     for k, v in marker[1].items()) for marker in PROTECTION_MARKERS.values())}
    free = sorted(set(edges) - protected - signalised)
    duplicates = {key for key in free if any(other < key and _edge_state(edges[other]) == _edge_state(edges[key])
                                             and _movements(root, other) == _movements(root, key) for other in free)}
    touching = Counter(node for edge in edges.values() for node in (edge.get("from"), edge.get("to")))
    isolated = {key for key in free if touching[edges[key].get("from")] == 1 and touching[edges[key].get("to")] == 1}
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "source.net.xml"
        ET.ElementTree(root).write(source)
        original = source.read_bytes()
        proposals = ledger.propose_corridor_edits(source, include_micro_merges=False)
        assert source.read_bytes() == original
        shuffled = ET.Element("net", root.attrib)
        children = list(root)
        random.shuffle(children)
        shuffled.extend(children)
        ET.ElementTree(shuffled).write(Path(tmp) / "shuffled.net.xml")
        again = ledger.propose_corridor_edits(Path(tmp) / "shuffled.net.xml", include_micro_merges=False)
    by_id = {row["id"]: row for row in proposals}
    assert len(by_id) == len(proposals)
    assert set(by_id) == {f"delete-duplicate-{key}" for key in duplicates} | {f"delete-isolated-{key}" for key in isolated}
    for row in proposals:
        assert row["operation"] == "delete_edge" and row["status"] == "candidate" and len(row["target_ids"]) == 1
        assert not set(row["target_ids"]) & (protected | signalised)
        assert row["rationale"] and row["evidence"]
    for key in duplicates:
        evidence = by_id[f"delete-duplicate-{key}"]["evidence"][0]
        assert evidence["retained_edge_id"] == min(evidence["duplicate_group"]) < key
        assert evidence["retained_edge_id"] in free
    assert sorted((row["id"], row["target_ids"]) for row in again) == sorted(
        (row["id"], row["target_ids"]) for row in proposals)


@given(st.sampled_from(sorted(PROTECTION_MARKERS)), st.sampled_from(["", "no", "false", "0", "No", "FALSE", "yes",
                                                                    "YES", "viaduct", "1", "building_passage"]),
       st.sampled_from(["bridge", "tunnel"]), st.booleans())
def test_structure_and_parking_roads_are_protected_whatever_the_spelling(marker, value, field, as_param):
    """3bda1e1a: a road is protected when a bridge or tunnel value, as attribute or parameter, is anything but a
    spelling of no, and when it carries a parking tag; a lane-level parking facility protects its road too."""
    attrs, params, expected = PROTECTION_MARKERS[marker]
    edge = ET.Element("edge", {"id": "e", "from": "a", "to": "b", **attrs})
    for key, text in params.items():
        ET.SubElement(edge, "param", key=key, value=text)
    assert ledger._is_structurally_protected_edge(edge) is expected
    plain = ET.Element("edge", {"id": "e", "from": "a", "to": "b"})
    if as_param:
        ET.SubElement(plain, "param", key=field, value=value)
    else:
        plain.set(field, value)
    assert ledger._is_structurally_protected_edge(plain) is (value.lower() not in {"", "no", "false", "0"})
    lane_tagged = ET.Element("edge", {"id": "e", "from": "a", "to": "b"})
    ET.SubElement(ET.SubElement(lane_tagged, "lane", id="e_0"), "param", key="astra.parking.facility", value=value)
    assert ledger._is_structurally_protected_edge(lane_tagged) is bool(value)


# --- merged roads ------------------------------------------------------------------------------------------------

@st.composite
def road_chains(draw):
    """A straight chain e0..ek of same-type roads and the road ``m`` that replaces it in the candidate."""
    count, lanes = draw(st.integers(2, 4)), draw(st.integers(1, 2))
    lengths = draw(st.lists(st.integers(6, 30), min_size=count, max_size=count))
    allow = draw(st.lists(st.sampled_from(["passenger", "passenger bus", "bus"]), min_size=lanes, max_size=lanes))
    xs = [0]
    for length in lengths:
        xs.append(xs[-1] + length)
    source = ET.Element("net", version="1.20")
    candidate = ET.Element("net", version="1.20")
    for root in (source, candidate):
        ET.SubElement(root, "location", netOffset="0,0", projParameter="!")

    def road(root, name, start, end, x0, x1):
        edge = ET.SubElement(root, "edge", {"id": name, "from": start, "to": end, "type": "residential"})
        for lane in range(lanes):
            ET.SubElement(edge, "lane", id=f"{name}_{lane}", index=str(lane), allow=allow[lane], speed="10",
                          length=str(x1 - x0), shape=f"{x0},{lane * 3} {x1},{lane * 3}")
        return edge

    for root in (source, candidate):
        road(root, "a", "west", "c0", -20, 0)
        road(root, "b", f"c{count}", "east", xs[-1], xs[-1] + 20)
    road(source, "gone", "far", "farther", 500, 520)
    for index in range(count):
        road(source, f"e{index}", f"c{index}", f"c{index + 1}", xs[index], xs[index + 1])
    for index in range(count - 1):
        for lane in range(lanes):
            ET.SubElement(source, "connection", {"from": f"e{index}", "to": f"e{index + 1}", "fromLane": str(lane),
                                                 "toLane": str(lane), "dir": "s"})
    merged = road(candidate, "m", "c0", f"c{count}", 0, xs[-1])
    ET.SubElement(merged, "param", key="removedNodeIds", value=" ".join(f"c{index}" for index in range(1, count)))
    return source, candidate, count, lanes, xs


@given(road_chains(), st.data())
def test_a_geometry_merge_is_accepted_only_with_every_interior_continuation_and_equal_lane_access(chain, data):
    """6be6e20b, 1ad8919a, 84c7e6a0: the roads absorbed by a merged road are recovered from its removed nodes; the
    merge is accepted only when every source lane continues straight through the interior, the merged lanes
    keep the source permissions and lane count, and the realised roads equal the requested targets."""
    source, candidate, count, lanes, _ = chain
    before = ET.tostring(source), ET.tostring(candidate)
    aliases = simplification._corridor_edge_aliases(source, candidate)
    members = {f"e{index}" for index in range(count)}
    assert aliases == {name: "m" for name in members}
    simplification.validate_merged_road_access(source, candidate, aliases, target_ids=sorted(members))
    assert (ET.tostring(source), ET.tostring(candidate)) == before
    fault = data.draw(st.sampled_from(["targets", "missing_turn", "extra_turn", "permission", "lane_count"]))
    if fault == "targets":
        targets = data.draw(st.sets(st.sampled_from(sorted(members | {"a", "b"})), min_size=1).filter(
            lambda value: value != members))
        with pytest.raises(ValueError):
            simplification.validate_merged_road_access(source, candidate, aliases, target_ids=sorted(targets))
        return
    if fault == "missing_turn":
        source.remove(data.draw(st.sampled_from(source.findall("connection"))))
    elif fault == "extra_turn":
        assume(lanes == 2)
        ET.SubElement(source, "connection", {"from": "e0", "to": "e1", "fromLane": "0", "toLane": "1", "dir": "s"})
    elif fault == "permission":
        lane = data.draw(st.sampled_from(source.findall("edge/lane") + candidate.findall("edge/lane")))
        assume(lane.get("id").startswith(("e", "m")))
        lane.set("allow", "taxi")
    else:
        merged = candidate.find("edge[@id='m']")
        merged.remove(merged.findall("lane")[-1]) if data.draw(st.booleans()) else ET.SubElement(
            merged, "lane", id="m_9", index="9", allow="passenger", length="5", shape="0,9 5,9")
    with pytest.raises(ValueError):
        simplification.validate_merged_road_access(source, candidate, aliases)


@st.composite
def connection_tables(draw):
    root = ET.Element("net")
    edges = ["a", "b", "c", ":internal"]
    for _ in range(draw(st.integers(0, 8))):
        attrs = {"from": draw(st.sampled_from(edges)), "to": draw(st.sampled_from(edges)),
                 "fromLane": str(draw(st.integers(0, 2))), "toLane": str(draw(st.integers(0, 2))),
                 "dir": draw(st.sampled_from(["s", "l"]))}
        if draw(st.booleans()):
            attrs.update(tl="signal", linkIndex=str(draw(st.integers(0, 3))))
        ET.SubElement(root, "connection", attrs)
    return root


lane_relabels = st.dictionaries(st.sampled_from(["a", "b", "c"]),
                                st.permutations(["0", "1", "2"]).map(lambda p: dict(zip(["0", "1", "2"], p))), max_size=3)


@given(connection_tables(), st.dictionaries(st.sampled_from(["a", "b", "c"]), st.sampled_from(["a", "b", "c", "m"]),
                                            max_size=3), lane_relabels, st.data())
def test_connection_counters_account_for_every_road_movement_once(root, aliases, relabel, data):
    """0b1bb6a3, b73e6dba: every movement between ordinary roads is counted once: collapsed inside a merged road,
    removed with a declared removed lane, or retained under its declared lane identity. A declared relabelling
    is a bijection of the counts; a removed lane never looks like a retained connection loss."""
    removed_lanes = data.draw(st.sets(st.tuples(st.sampled_from(["a", "b", "c"]), st.sampled_from(["0", "1", "2"])),
                                      max_size=3))
    mapping = {edge: {lane: None if (edge, lane) in removed_lanes else relabel.get(edge, {}).get(lane, lane)
                      for lane in ("0", "1", "2")} for edge in ("a", "b", "c")}
    everything, controlled, collapsed, removed = simplification._connection_counters(root, aliases, mapping)
    plain, plain_controlled, plain_collapsed, plain_removed = simplification._connection_counters(root, aliases)
    rows = [row for row in root.findall("connection") if not (row.get("from") + row.get("to")).count(":")]
    inside = [row for row in rows if aliases.get(row.get("from"), row.get("from")) == aliases.get(row.get("to"), row.get("to"))]
    dropped = [row for row in rows if row not in inside
               and ((row.get("from"), row.get("fromLane")) in removed_lanes or (row.get("to"), row.get("toLane")) in removed_lanes)]
    assert collapsed == plain_collapsed == len(inside) and not plain_removed
    assert sum(removed.values()) == len(dropped)
    assert sum(everything.values()) + sum(removed.values()) + collapsed == len(rows) == sum(plain.values()) + collapsed
    assert sum(controlled.values()) == sum(1 for row in rows if row not in inside and row not in dropped and row.get("tl"))
    assert all(key[4] for key in controlled) and not controlled - everything
    if not removed_lanes:
        assert sorted(everything.values()) == sorted(plain.values()) or aliases
        assert sum(everything.values()) == sum(plain.values()) and sum(controlled.values()) == sum(plain_controlled.values())


@settings(max_examples=50)
@given(connection_tables(), lane_relabels)
def test_a_declared_lane_relabelling_alone_is_not_a_connection_change(root, relabel):
    """0b1bb6a3: a candidate that only renumbers lanes as declared has no missing and no extra connection; the
    same candidate compared without the declaration is only clean when the renumbering changes nothing."""
    candidate = copy.deepcopy(root)
    for row in candidate.findall("connection"):
        for edge, key in ((row.get("from"), "fromLane"), (row.get("to"), "toLane")):
            row.set(key, relabel.get(edge, {}).get(row.get(key), row.get(key)))
    with tempfile.TemporaryDirectory() as tmp:
        source_file, candidate_file = Path(tmp) / "source.net.xml", Path(tmp) / "candidate.net.xml"
        ET.ElementTree(root).write(source_file)
        ET.ElementTree(candidate).write(candidate_file)
        declared = simplification.audit_alias_normalized_connections(source_file, candidate_file, source_lane_indices=relabel)
        undeclared = simplification.audit_alias_normalized_connections(source_file, candidate_file)
        same = simplification.audit_alias_normalized_connections(source_file, source_file)
    for audit in (declared, same):
        assert audit["status"] == "pass"
        assert audit["normal_missing_count"] == audit["normal_extra_count"] == audit["declared_removed_count"] == 0
    assert undeclared["normal_missing_count"] == undeclared["normal_extra_count"]
    assert undeclared["controlled_missing_count"] == undeclared["controlled_extra_count"]
    assert (undeclared["status"] == "pass") == (undeclared["controlled_missing_count"] == 0)


# --- modal gates -------------------------------------------------------------------------------------------------

VEHICLE_CLASSES = ["passenger", "bicycle", "pedestrian", "bus", "tram", "delivery"]
class_lists = st.lists(st.sampled_from(VEHICLE_CLASSES + ["all"]), max_size=3, unique=True).map(" ".join)
permission_attrs = st.fixed_dictionaries({}, optional={"allow": class_lists, "disallow": class_lists})


@given(permission_attrs, permission_attrs, st.sampled_from(VEHICLE_CLASSES))
def test_lane_permissions_decide_modal_access_as_sumo_reads_them(edge, lane, mode):
    """0b1bb6a3: a lane that declares allow or disallow decides its own access and otherwise inherits its road.
    A non-empty allow list is the whole answer (SUMO ignores disallow beside it), ``all`` means every class, and
    for a single plain list the answer is the one sumolib gives."""
    decisive = lane if "allow" in lane or "disallow" in lane else edge
    allowed, denied = decisive.get("allow", "").split(), decisive.get("disallow", "").split()
    expected = (mode in allowed or "all" in allowed) if allowed else (mode not in denied and "all" not in denied)
    assert ledger._permission_allows_mode(edge, lane, mode) is expected
    if "all" not in allowed + denied and not (allowed and denied):
        native = get_allowed(" ".join(allowed) or None, " ".join(denied) or None)
        assert expected is (mode in native)


@st.composite
def modal_networks(draw):
    root = ET.Element("net", version="1.20")
    count = draw(st.integers(1, 4))
    for index in range(count):
        edge = ET.SubElement(root, "edge", {"id": f"e{index}", "from": f"n{index}", "to": f"n{index + 1}"})
        for lane in range(draw(st.integers(1, 2))):
            ET.SubElement(edge, "lane", id=f"e{index}_{lane}", index=str(lane),
                          allow=draw(st.sampled_from(["pedestrian", "bicycle", "passenger", "bicycle pedestrian"])))
    for _ in range(draw(st.integers(0, 5))):
        attrs = {"from": f"e{draw(st.integers(0, count - 1))}", "to": f"e{draw(st.integers(0, count - 1))}",
                 "fromLane": str(draw(st.integers(0, 1))), "toLane": str(draw(st.integers(0, 1)))}
        ET.SubElement(root, "connection", attrs)
    return root


@given(modal_networks(), st.data())
def test_modal_gate_passes_an_unchanged_network_and_blocks_instead_of_raising(root, data):
    """2c3cec71: a network compared with itself never shows a modal decrease; removing connections never raises a
    count; a loaded movement that names an unknown internal lane blocks the gate with a reason, never an exception."""
    same = ledger._modal_connectivity_gate(root, copy.deepcopy(root))
    assert same["status"] == "pass" and same["decreases"] == {}
    smaller = copy.deepcopy(root)
    for row in data.draw(st.lists(st.sampled_from(smaller.findall("connection")), unique_by=id)
                         if smaller.findall("connection") else st.just([])):
        smaller.remove(row)
    reduced = ledger._modal_connectivity_gate(root, smaller)
    assert reduced["status"] in {"pass", "blocked"}
    for mode in ("pedestrian", "bicycle"):
        assert reduced["candidate"][mode]["connection_count"] <= reduced["source"][mode]["connection_count"]
        assert reduced["candidate"][mode]["edge_count"] == reduced["source"][mode]["edge_count"]
    assert ledger._modal_connectivity_gate(smaller, root)["status"] == "pass"
    broken = copy.deepcopy(root)
    ET.SubElement(broken, "connection", {"from": "e0", "to": "e0", "fromLane": "0", "toLane": "0", "via": ":gone_0"})
    for first, second, name in ((root, broken, "candidate"), (broken, root, "source")):
        gate = ledger._modal_connectivity_gate(first, second)
        assert gate["status"] == "blocked" and gate["errors"][0]["network"] == name
        addition = ledger._modal_addition_gate(first, second, [])
        assert addition["status"] == "blocked" and addition["checked_additions"] == []


@given(st.integers(1, 3), st.integers(0, 5), st.sampled_from(["passenger", "pedestrian", "bicycle", "passenger bicycle"]),
       st.sampled_from(["-1", "0", "2.0"]), st.sampled_from(["-1", "0", "1.5"]))
def test_added_lane_supply_counts_the_lanes_the_road_type_adds(requested, built, allow, sidewalk, bikelane):
    """cc90733b: an added road is materialised only when it has the requested lanes plus the sidewalk and bicycle
    lane its type adds; a type facility is not added to a road that is already only that facility."""
    source = ET.Element("net", version="1.20")
    ET.SubElement(source, "type", id="street", sidewalkWidth=sidewalk, bikeLaneWidth=bikelane)
    candidate = copy.deepcopy(source)
    edge = ET.SubElement(candidate, "edge", {"id": "new", "from": "a", "to": "b"})
    for index in range(built):
        ET.SubElement(edge, "lane", id=f"new_{index}", index=str(index), allow=allow)
    record = {"edge_id": "new", "operation": "add_edge", "type": "street", "allow": "",
              "requested_native_num_lanes": requested, "native_permissions": {"allow": allow}}
    gate = ledger._modal_addition_gate(source, candidate, [record])
    walk = float(sidewalk) > 0 and allow != "pedestrian"
    cycle = float(bikelane) > 0 and allow != "bicycle"
    expected = requested + walk + cycle
    assert gate["added_lane_layouts"] == [{
        "edge_id": "new", "kind": "added_lane_layout", "input_num_lanes": requested,
        "type_added_sidewalk_lanes": int(walk), "type_added_bicycle_lanes": int(cycle),
        "expected_total_lanes": expected, "built_total_lanes": built}]
    codes = [error["code"] for error in gate["errors"]]
    assert ("added_lane_count_not_materialized" in codes) == (built != expected)
    assert gate["status"] == ("blocked" if codes else "pass")
    if built != expected:
        assert gate["status"] == "blocked"


# --- ledger ------------------------------------------------------------------------------------------------------

ledger_operations = st.fixed_dictionaries({
    "id": st.sampled_from(["op-1", "op-2", "op-3"]),
    "operation": st.sampled_from(["delete_edge", "merge_edges", "review_marker", "remove_edge", "flag", "add_edge",
                                  "unknown_edit"]),
    "target_ids": st.lists(st.sampled_from(["e0", "e1", "e2"]), max_size=2, unique=True),
}, optional={"rationale": st.sampled_from(["", "reviewed"]),
             "evidence": st.sampled_from([[], [{"kind": "note"}]]),
             "rollback": st.none() | st.just({"action": "restore_source_edge"}) | st.just({}),
             "params": st.just({"from": "a", "to": "b", "type": "residential"})})


@given(st.lists(ledger_operations, max_size=4))
def test_ledger_validation_does_not_depend_on_a_rollback_note(operations):
    """c654174f: a hand-written rollback note is optional. Ledger validation gives the same verdict with, without
    and with an empty note, and still asks every mutating operation for a rationale and evidence."""
    verdict = ledger.validate_edit_ledger({"operations": operations})
    without = [{key: value for key, value in row.items() if key != "rollback"} for row in operations]
    with_note = [{**row, "rollback": {"action": "restore"}} for row in operations]
    assert ledger.validate_edit_ledger({"operations": without}) == verdict
    assert ledger.validate_edit_ledger({"operations": with_note}) == verdict
    assert verdict["status"] == ("pass" if not verdict["errors"] else "fail")
    assert not any("rollback" in error["code"] for error in verdict["errors"])
    for row in operations:
        kind = ledger.normalize_edit_operation(row)["operation"]
        codes = {error["code"] for error in verdict["errors"] if error.get("operation_id") == row["id"]}
        if kind in {"delete_edge", "merge_edges", "add_edge"}:
            if not row.get("rationale"):
                assert "missing_rationale" in codes
            if not row.get("evidence"):
                assert "missing_evidence" in codes
        if kind == "unknown_edit":
            assert "unsupported_operation" in codes
    ids = [row["id"] for row in operations]
    assert any(error["code"] == "duplicate_operation_id" for error in verdict["errors"]) == (len(set(ids)) < len(ids))


operation_fields = st.fixed_dictionaries({}, optional={
    "operation": st.sampled_from(["delete_edge", "Delete-Edge", "remove_edge", "merge_path", "flag", "add_road"]),
    "target_ids": st.lists(st.sampled_from(["e0", "e1"]), max_size=2) | st.sampled_from(["e0 e1", "e0,e1", ""]),
    "rationale": st.text(max_size=6), "evidence": st.just({"kind": "note"}) | st.just("seen") | st.just([]),
    "from": st.just("a"), "to": st.just("b"), "lanes": st.integers(1, 3), "status": st.sampled_from(["Candidate", ""])})


@given(operation_fields)
def test_operation_normalisation_is_stable_and_gives_the_same_identity_to_the_same_content(operation):
    """f761f8f9 (ledger contract kept since the first release): normalising an operation twice changes nothing,
    an operation without an id gets an identity that depends only on its content, and the input is not changed."""
    before = copy.deepcopy(operation)
    first = ledger.normalize_edit_operation(operation)
    assert operation == before
    assert ledger.normalize_edit_operation(first) == first
    reordered = dict(reversed(list(operation.items())))
    assert ledger.normalize_edit_operation(reordered) == first
    assert first["id"] and first["status"] and isinstance(first["target_ids"], list) and isinstance(first["evidence"], list)
    changed = ledger.normalize_edit_operation({**operation, "rationale": operation.get("rationale", "") + "!"})
    assert changed["id"] != first["id"]


@settings(max_examples=40)
@given(proposal_networks(), st.data())
def test_review_overlay_holds_only_display_elements_and_marks_every_located_operation(root, data):
    """f761f8f9, AGENTS.md domain rule 4: the review overlay written for any set of operations contains only
    additional, poi, poly and param elements, every operation with a location has one marker, and neither the
    network tree nor an existing file is touched."""
    edges = [edge.get("id") for edge in root.findall("edge")]
    operations = []
    for index in range(data.draw(st.integers(0, 4))):
        operations.append(ledger.normalize_edit_operation({
            "id": f"op-{index}", "operation": data.draw(st.sampled_from(["delete_edge", "merge_edges", "review_marker"])),
            "target_ids": data.draw(st.lists(st.sampled_from(edges + ["unknown"]), max_size=2, unique=True)),
            "rationale": data.draw(st.sampled_from(["checked", "<b>&\"quoted\"</b>"])),
            **({"location": {"x": 1.5, "y": 2.5}} if data.draw(st.booleans()) else {})}))
    before = ET.tostring(root)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "review.add.xml"
        summary = ledger._write_review_overlay(path, operations, root)
        overlay = ET.parse(path).getroot()
    assert ET.tostring(root) == before
    assert overlay.tag == "additional"
    assert {element.tag for element in overlay.iter()} <= {"additional", "poi", "poly", "param"}
    assert {child.tag for child in overlay} <= {"poi", "poly"}
    markers = [poi.get("id") for poi in overlay.findall("poi")]
    assert len(markers) == len(set(markers)) == summary["poi_count"]
    assert summary["poly_count"] == len(overlay.findall("poly"))
    assert summary["status"] == ("pass" if not summary["missing_operation_ids"] else "blocked")
    assert sorted(markers + [f"torii-{key}" for key in summary["missing_operation_ids"]]) == sorted(
        f"torii-{row['id']}" for row in operations)
    for poi in overlay.findall("poi"):
        values = {param.get("key"): param.get("value") for param in poi.findall("param")}
        assert f"torii-{values['proposal_id']}" == poi.get("id")


# --- bound scope and micro nodes ---------------------------------------------------------------------------------

@settings(max_examples=40)
@given(proposal_networks(), st.sampled_from(["delete_edge", "merge_edges"]), st.data())
def test_a_legacy_edit_scope_is_read_only_from_a_hash_bound_native_road_list(root, kind, data):
    """d4a4c8eb, 9e4f8726: the scope of a legacy delete or merge is the end nodes of its target roads and every
    road at those nodes, read from the native road list; a list whose hash is not the one in the manifest, a
    changed source network or evidence that did not pass gives no scope at all."""
    edges = {edge.get("id"): edge for edge in root.findall("edge")}
    listed = set(data.draw(st.lists(st.sampled_from(sorted(edges)), unique=True)))
    targets = listed if kind == "delete_edge" else set(edges) - listed
    fault = data.draw(st.sampled_from([None, None, "list_changed", "source_changed", "evidence_blocked", "unknown_road"]))
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        source, plan, manifest = folder / "source.net.xml", folder / "roads.txt", folder / "manifest.json"
        ET.ElementTree(root).write(source)
        plan.write_text("\n".join(sorted(listed | ({"no-such-road"} if fault == "unknown_road" else set()))) + "\n",
                        encoding="utf-8")
        flag = "--remove-edges.input-file" if kind == "delete_edge" else "--geometry.remove.keep-edges.input-file"
        command = ["netconvert", "--sumo-net-file", str(source), flag, str(plan)]
        command += ["--geometry.remove", "true"] if kind == "merge_edges" else []
        report = {"plan_file": str(plan), "manifest_file": str(manifest), "command": command,
                  "source_net_file": str(source), "source_sha256": file_sha256(source)}
        manifest.write_text(json.dumps({"artifacts": [
            {"kind": "materialization_plan", "path": str(plan), "sha256": file_sha256(plan)}]}), encoding="utf-8")
        if fault == "list_changed":
            plan.write_text(plan.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        elif fault == "source_changed":
            source.write_bytes(source.read_bytes() + b"\n")
        scope = ledger._bound_scoped_edit_plan(
            report, {"status": "blocked" if fault == "evidence_blocked" else "pass"}, source, root)
    if fault is not None or not targets:
        assert scope == {}
        return
    nodes = {edges[key].get(end) for key in targets for end in ("from", "to")}
    assert scope["mutable_junction_ids"] == sorted(nodes)
    assert scope["mutable_edge_ids"] == sorted(key for key, edge in edges.items()
                                               if edge.get("from") in nodes or edge.get("to") in nodes)
    assert set(scope["mutable_edge_ids"]) >= targets
    assert scope["operation"]["operation"] == kind
    assert scope["scope_binding"]["basis"] == "manifest_bound_native_edge_list"


@settings(max_examples=50)
@given(st.integers(1, 2), st.sampled_from(["0.2", "0.9", "1.0", "1.5", "12"]), st.sampled_from(["0.5", "20"]),
       st.sampled_from([None, "absent", "present"]),
       st.sampled_from([None, None, "signal", "name", "no_name", "permission", "lane_swap", "junction_type", "missing_turn"]))
def test_micro_node_merges_need_a_short_road_equal_rules_and_straight_unsignalised_lanes(lanes, first, second, reference, fault):
    """7b4abece, 84c7e6a0, 6be6e20b: a geometry node is a merge candidate exactly when one of its roads is at most
    1 m long, both roads share name, rules and lane access, every lane continues straight without a signal, and a
    supplied reference omits the node. Without a reference its absence is recorded as unknown, not as true."""
    root = ET.Element("net", version="1.20")
    for node in ("west", "micro", "east"):
        ET.SubElement(root, "junction", id=node, type="priority", x="0", y="0")
    for name, start, end, length in (("f0", "west", "micro", first), ("f1", "micro", "east", second)):
        edge = ET.SubElement(root, "edge", {"id": name, "from": start, "to": end, "type": "residential", "name": "Ring"})
        for lane in range(lanes):
            ET.SubElement(edge, "lane", id=f"{name}_{lane}", index=str(lane), allow="passenger", speed="10", length=length)
    for lane in range(lanes):
        ET.SubElement(root, "connection", {"from": "f0", "to": "f1", "fromLane": str(lane), "toLane": str(lane), "dir": "s"})
    turn = root.find("connection")
    if fault == "signal":
        turn.set("tl", "signal")
    elif fault == "name":
        root.find("edge[@id='f1']").set("name", "Other")
    elif fault == "no_name":
        for edge in root.findall("edge"):
            del edge.attrib["name"]
    elif fault == "permission":
        root.find("edge[@id='f1']/lane").set("allow", "bus")
    elif fault == "lane_swap":
        turn.set("toLane", "1" if lanes == 2 else "0")
        turn.set("dir", "l")
    elif fault == "junction_type":
        root.find("junction[@id='micro']").set("type", "traffic_light")
    elif fault == "missing_turn":
        root.remove(turn)
    with tempfile.TemporaryDirectory() as tmp:
        source, known = Path(tmp) / "source.net.xml", Path(tmp) / "reference.net.xml"
        ET.ElementTree(root).write(source)
        original = source.read_bytes()
        known.write_text('<net><junction id="west"/>' + ('<junction id="micro"/>' if reference == "present" else "")
                         + "</net>", encoding="utf-8")
        found = simplification.find_removable_corridor_geometry_nodes(
            source, reference_net_file=known if reference else None)
        proposals = ledger.propose_corridor_edits(source, reference_net_file=known if reference else None,
                                                  include_isolated=False, include_duplicates=False)
        assert source.read_bytes() == original
    expected = min(float(first), float(second)) <= 1.0 and fault is None and reference != "present"
    assert [row["node_id"] for row in found] == (["micro"] if expected else [])
    assert [row["operation"] for row in proposals] == (["merge_edges"] if expected else [])
    if expected:
        assert found[0]["reference_node_absent"] is (True if reference else None)
        assert found[0]["incident_edge_ids"] == ["f0", "f1"] == proposals[0]["target_ids"]
        assert proposals[0]["evidence"][0]["reference_node_absent"] is (True if reference else None)
