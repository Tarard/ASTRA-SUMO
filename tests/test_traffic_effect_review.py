from __future__ import annotations

import shutil
import subprocess
from xml.etree import ElementTree as ET

import pytest

from astra_sumo.core.candidate_contracts import file_sha256
from astra_sumo.core.connection_mode_audit import audit_network_connection_mode
from astra_sumo.core.traffic_effect_review import (
    rank_traffic_effects,
)


def _connection():
    return {"structural_failure_count": 2, "review_finding_count": 2,
            "junctions": [{"junction_id": "j", "connection_mode_audit": {
                "structural_failures": ["connection_mode:path_endpoint_gap:1:2:8m",
                                        "connection_mode:internal_path_mode_permission_empty:2"],
                "review_findings": ["connection_mode:lane_rank_jump:1:2", "connection_mode:new_unknown_rule:1"]}}]}


def _safety():
    return {"findings": [
        {"category": category, "subject_id": "program", "severity": "safety", "witness_signature": category,
         "witness": {"conflict_id": conflict, "phase_index": 0}}
        for category, conflict in (("protected_green_potential_envelope_conflict", "potential"),
                                   ("protected_green_movement_conflict", "confirmed"),
                                   ("conflicting_movements_share_signal_group", "confirmed"))],
        "conflict_graph": {"conflicts": [
            {"conflict_id": certainty, "certainty": certainty, "movement_a_id": "m1", "movement_b_id": "m2"}
            for certainty in ("confirmed", "potential")]}}


def _resolve(payload, pointer):
    for part in pointer.strip("/").split("/"):
        payload = payload[int(part)] if isinstance(payload, list) else payload[part]
    return payload


def test_rank_keeps_geometry_unknown_and_potential_distinct_from_model_effects():
    connection, safety = _connection(), _safety()
    review = rank_traffic_effects(connection, safety=safety, owners={"m1": ["j"], "m2": ["j"]})
    groups = review["ranked_groups"]
    assert [row["priority"] for row in groups] == sorted(row["priority"] for row in groups)
    assert groups[0]["category"] == "protected_green_movement_conflict"
    assert groups[0]["site_ids"] == ["j"]
    by_category = {row["category"]: row for row in groups}
    assert by_category["path_endpoint_gap"]["priority"] == 5
    assert by_category["path_endpoint_gap"]["original_severity"] == "structural_failures"
    assert by_category["new_unknown_rule"]["basis"] == "unresolved"
    assert by_category["protected_green_potential_envelope_conflict"]["priority"] == 4
    assert by_category["conflicting_movements_share_signal_group"]["priority"] == 4
    assert review["input_finding_count"] == review["grouped_finding_count"] == 7
    refs = [member for group in groups for member in group["members"]]
    assert len({(row["audit"], row["pointer"]) for row in refs}) == 7
    for member in refs:
        assert _resolve({"connection": connection, "safety": safety}[member["audit"]], member["pointer"])
    assert review["false_alarm_rate"] is None
    assert review["capacity_veh_per_hour"] is None
    assert review["route_effect"] == "not_measured"
    assert review["automatic_promotion_gate"] == "blocked"


def test_many_potential_findings_group_without_loss_or_promotion():
    safety = _safety()
    safety["findings"] = [safety["findings"][0]] * 2000
    report = rank_traffic_effects({}, safety=safety, owners={"m1": ["j"], "m2": ["j"]})
    assert report["review_group_count"] == 1
    assert report["ranked_groups"][0]["member_count"] == 2000
    assert len(report["ranked_groups"][0]["members"]) == 2000
    assert report["ranked_groups"][0]["priority"] == 4


def test_tls_global_list_counted_once_and_count_mismatch_rejected():
    connection = _connection()
    tls = {"structural_failures": ["tls_link_binding:controller_logic_missing:tls"]}
    connection["tls_link_binding_audit"] = tls
    connection["junctions"][0]["tls_link_binding_audit"] = tls
    connection["structural_failure_count"] += 1
    report = rank_traffic_effects(connection)
    assert report["input_finding_count"] == 5
    tls_group = next(row for row in report["ranked_groups"] if row["category"] == "controller_logic_missing")
    assert tls_group["site_ids"] == ["j"]
    connection["structural_failure_count"] += 1
    with pytest.raises(ValueError, match="counts"):
        rank_traffic_effects(connection)


def test_unlocated_findings_are_not_merged_into_one_physical_site():
    connection = {"structural_failure_count": 2, "tls_link_binding_audit": {"structural_failures": [
        "tls_link_binding:controller_logic_missing:first", "tls_link_binding:controller_logic_missing:second"]}}
    report = rank_traffic_effects(connection)
    assert report["review_group_count"] == 2
    assert all(not row["site_ids"] for row in report["ranked_groups"])


def test_parent_safety_matching_keeps_inherited_and_changed_witnesses_separate():
    safety = _safety()
    parent = {"findings": [safety["findings"][1]]}
    review = rank_traffic_effects({}, safety=safety, parent_safety=parent)
    assert review["parent_relation_counts"] == {"not_present_in_parent": 2, "present_in_parent": 1}
    assert review["ranked_groups"][0]["parent_relation"] == "present_in_parent"


def _network():
    return ET.fromstring('''<net>
    <edge id="in" from="a" to="j"><lane id="in_0" index="0" speed="10" length="10" shape="-10,0 0,0"/></edge>
    <edge id="out" from="j" to="b"><lane id="out_0" index="0" speed="10" length="10" shape="2,0 12,0"/></edge>
    <edge id=":j_0" function="internal"><lane id=":j_0_0" index="0" speed="10" length="2" shape="0,0 2,0"/></edge>
    <junction id="a" type="dead_end" x="-10" y="0" incLanes="" intLanes=""/>
    <junction id="j" type="priority" x="1" y="0" incLanes="in_0" intLanes=":j_0_0"/>
    <junction id="b" type="dead_end" x="12" y="0" incLanes="out_0" intLanes=""/>
    <connection from="in" fromLane="0" to="out" toLane="0" via=":j_0_0" dir="s"/>
    <connection from=":j_0" fromLane="0" to="out" toLane="0" dir="s"/>
    </net>''')


def _native_network(folder):
    nodes, edges, network = [folder / name for name in ("nodes.xml", "edges.xml", "base.net.xml")]
    nodes.write_text('<nodes><node id="a" x="-100" y="0"/><node id="j" x="0" y="0"/>'
        '<node id="b" x="100" y="0"/><node id="c" x="0" y="100"/></nodes>', encoding="utf-8")
    edges.write_text('<edges><edge id="in" from="a" to="j"/><edge id="out" from="j" to="b"/>'
        '<edge id="branch" from="j" to="c"/></edges>', encoding="utf-8")
    result = subprocess.run([shutil.which("netconvert"), "-n", str(nodes), "-e", str(edges),
        "--precision", "6", "--offset.disable-normalization", "true", "-o", str(network)],
        text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return ET.parse(network).getroot()


def _native_access(path, mode):
    import traci
    before = file_sha256(path)
    label = f"review-{path.parent.name}-{path.stem}"
    with path.with_suffix(".stdout.log").open("w", encoding="utf-8") as log:
        traci.start([shutil.which("sumo"), "-n", str(path), "--no-step-log", "true",
            "--duration-log.disable", "true", "--error-log", str(path.with_suffix(".errors.log"))],
            label=label, stdout=log, numRetries=3)
        connection = traci.getConnection(label)
        try:
            link = next(row for row in connection.lane.getLinks("in_0", extended=True) if row[0] == "out_0")
            via = link[4]
            assert via and any(row[0] == "out_0" and not row[4]
                for row in connection.lane.getLinks(via, extended=True))
            chain = ["in_0", via, "out_0"]
            denied = {lane: list(connection.lane.getDisallowed(lane)) for lane in chain}
            record = {"admitted": all(mode not in denied[lane] for lane in chain),
                "chain": chain, "disallowed": denied, "native_version": connection.getVersion()[1]}
        finally:
            connection.close()
    assert file_sha256(path) == before
    return record


def test_common_connection_audit_includes_review_without_changing_its_status():
    root = _network()
    root.find("connection[@from='in']").set("via", "missing_internal_lane")
    report = audit_network_connection_mode(root)
    assert report["status"] == "fail"
    assert report["traffic_effect_review"]["input_finding_count"] == (
        report["review_finding_count"] + report["structural_failure_count"])
    assert report["traffic_effect_review"]["status"] == "blocked"
    assert report["automatic_promotion_gate"] == ("pass" if report["status"] == "pass" else "blocked")
