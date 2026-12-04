from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.network.network_permissions import apply_service_passenger_permissions
from astra_sumo.core.network.network_plan import derive_network_plan, resolve_network_layers
from astra_sumo.core.osm_workflow import (
    _movement_rebuild_reference_delta_promotion_decision,
    _reference_delta_promotion_decision,
    _followup_reference_delta_structural_only,
    _reference_join_audit_can_seed_teacher_guided_queue,
    _sumo_load_net,
    _run_direct_local_teacher_replay,
    _safe_path_part,
    export_plain_net_for_teacher_guided_repair,
)
from astra_sumo.core.reference.reference_bbox import derive_reference_net_bbox


def test_followup_reference_delta_inherits_structural_only_baseline() -> None:
    assert _followup_reference_delta_structural_only({"audit_mode": "structural_only"}, default=False) is True
    assert _followup_reference_delta_structural_only({"audit_mode": "full"}, default=False) is False
    assert _followup_reference_delta_structural_only({"audit_mode": "full"}, default=True) is True


def test_direct_replay_path_part_is_short_and_stable_for_windows() -> None:
    long_junction_id = "cluster_267395411_270697844_915689881_915690365"

    path_part = _safe_path_part(long_junction_id)

    assert len(path_part) <= 16
    assert path_part == _safe_path_part(long_junction_id)
    assert path_part != _safe_path_part(long_junction_id + "_different")


def test_direct_local_teacher_replay_shortens_generated_net_paths_for_windows(tmp_path: Path, monkeypatch) -> None:
    source_net = tmp_path / "source.net.xml"
    teacher_net = tmp_path / "teacher.net.xml"
    source_net.write_text("<net/>", encoding="utf-8")
    teacher_net.write_text("<net/>", encoding="utf-8")
    captured: dict[str, Path] = {}

    def fake_replay(**kwargs):
        captured["output_file"] = kwargs["output_file"]
        return {"status": "fail"}

    monkeypatch.setattr("astra_sumo.core.osm_workflow.teacher_replay.write_teacher_target_internal_replay_net", fake_replay)
    report = _run_direct_local_teacher_replay(
        queue_report={
            "teacher_net_file": str(teacher_net),
            "ready_candidate_count": 1,
            "repair_candidates": [
                {
                    "candidate_status": "ready_for_teacher_guided_variant",
                    "junction_id": "junction_" + "x" * 80,
                    "reference_id": "teacher_junction",
                    "edge_map": {"teacher_in": "candidate_in"},
                }
            ],
        },
        source_net_file=source_net,
        output_dir=tmp_path / ("output_" + "y" * (195-len(str(tmp_path.resolve()))-8)),
        prefix="very_long_teacher_guided_direct_replay_prefix",
        netconvert_binary="netconvert",
        sumo_binary="sumo",
        timeout_seconds=1.0,
        command_runner=lambda *args, **kwargs: {"status": "fail"},
    )

    assert report["status"] == "blocked"
    assert len(str(captured["output_file"].resolve())) < 260
    assert captured["output_file"].name in {"target_internal_replay.net.xml", "tir.net.xml"}


def test_sumo_load_retries_netconvert_normalized_net_after_direct_failure(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sumo_binary = bin_dir / "sumo.exe"
    netconvert_binary = bin_dir / "netconvert.exe"
    sumo_binary.write_text("", encoding="utf-8")
    netconvert_binary.write_text("", encoding="utf-8")
    net_file = tmp_path / "candidate.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    calls = []

    def command_runner(command, *, cwd, timeout_seconds):
        calls.append(command)
        if Path(command[0]).name == "netconvert.exe":
            output_file = Path(cwd) / command[command.index("--output-file") + 1]
            output_file.write_text("<net/>", encoding="utf-8")
            return {"returncode": 0, "stdout": "", "stderr": ""}
        sumo_call_count = sum(1 for call in calls if Path(call[0]).name == "sumo.exe")
        if sumo_call_count == 1:
            return {"returncode": 1, "stdout": "", "stderr": "direct load failed"}
        return {"returncode": 0, "stdout": "", "stderr": ""}

    report = _sumo_load_net(
        net_file,
        output_dir=tmp_path / "sumo_load",
        sumo_binary=str(sumo_binary),
        timeout_seconds=10,
        command_runner=command_runner,
    )

    assert report["status"] == "pass"
    assert [Path(call[0]).name for call in calls] == ["sumo.exe", "netconvert.exe", "sumo.exe"]
    assert report["direct_sumo_load"]["status"] == "fail"
    assert report["normalization_netconvert"]["status"] == "pass"
    assert report["load_net_file"].endswith("sumo_load_candidate_normalized.net.xml")


def _write_reference_net(path: Path) -> None:
    path.write_text(
        """<net>
    <edge id="primary_a" type="highway.primary">
        <lane id="primary_a_0" index="0" allow="passenger bus" speed="13.9" length="25.0"/>
    </edge>
    <edge id="residential_a" type="highway.residential">
        <lane id="residential_a_0" index="0" speed="13.9" length="25.0"/>
    </edge>
    <edge id="service_a" type="highway.service">
        <lane id="service_a_0" index="0" allow="delivery passenger pedestrian" speed="5.0" length="25.0"/>
    </edge>
    <edge id="service_b" type="highway.service">
        <lane id="service_b_0" index="0" allow="delivery passenger" speed="5.0" length="25.0"/>
    </edge>
    <edge id="cycle_a" type="highway.cycleway">
        <lane id="cycle_a_0" index="0" allow="bicycle" speed="5.0" length="25.0"/>
    </edge>
    <edge id="foot_a" type="highway.footway">
        <lane id="foot_a_0" index="0" allow="pedestrian" speed="5.0" length="25.0"/>
    </edge>
    <edge id="path_rare" type="highway.path">
        <lane id="path_rare_0" index="0" allow="passenger pedestrian" speed="5.0" length="25.0"/>
    </edge>
</net>""",
        encoding="utf-8",
    )


def _write_osm_highways(path: Path, highways: list[str]) -> None:
    nodes = "\n".join(
        f'    <node id="{index}" lat="48.{index:06d}" lon="11.{index:06d}"/>'
        for index in range(1, len(highways) * 2 + 1)
    )
    ways = []
    for index, highway in enumerate(highways, start=1):
        start = index * 2 - 1
        end = index * 2
        ways.append(
            f"""    <way id="{1000 + index}">
        <nd ref="{start}"/>
        <nd ref="{end}"/>
        <tag k="highway" v="{highway}"/>
    </way>"""
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"<osm>\n{nodes}\n{chr(10).join(ways)}\n</osm>", encoding="utf-8")


def test_full_reference_join_audit_without_movement_delta_does_not_seed_teacher_guided_queue() -> None:
    assert not _reference_join_audit_can_seed_teacher_guided_queue(
        {
            "audit_mode": "full",
            "matched_case_count": 132,
            "junction_pattern_mismatch_count": 0,
            "junction_pattern_mismatch_field_counts": {},
            "junction_pattern_comparisons": [],
        },
        structural_only=False,
    )
    assert _reference_join_audit_can_seed_teacher_guided_queue(
        {
            "audit_mode": "full",
            "junction_pattern_mismatch_count": 1,
            "junction_pattern_mismatch_field_counts": {"movement_signature_counts": 1},
        },
        structural_only=False,
    )


def test_movement_rebuild_promotion_blocks_large_structural_regression() -> None:
    decision = _movement_rebuild_reference_delta_promotion_decision(
        baseline_delta_report={
            "status": "pass",
            "junction_pattern_mismatch_field_counts": {
                "movement_signature_counts": 7,
                "internal_function_counts": 6,
            },
            "network_structural_missing_counts": {"crossing_edge_count": 145},
            "network_structural_extra_counts": {"connection_count": 570},
        },
        candidate_delta_report={
            "status": "pass",
            "junction_pattern_mismatch_field_counts": {},
            "junction_pattern_mismatch_count": 0,
            "network_structural_missing_counts": {"crossing_edge_count": 147},
            "network_structural_extra_counts": {"connection_count": 2649},
        },
        reason="final_movement_rebuild_promoted_by_reference_delta",
    )

    assert decision["status"] == "blocked"
    assert decision["reason"] == "reference_structural_delta_regressed"


def test_movement_rebuild_promotion_blocks_no_benefit_structural_regression() -> None:
    decision = _movement_rebuild_reference_delta_promotion_decision(
        baseline_delta_report={
            "status": "pass",
            "junction_pattern_mismatch_field_counts": {"movement_signature_counts": 13},
            "network_structural_missing_counts": {"crossing_edge_count": 100},
            "network_structural_extra_counts": {"connection_count": 1861},
        },
        candidate_delta_report={
            "status": "pass",
            "junction_pattern_mismatch_field_counts": {"movement_signature_counts": 13},
            "network_structural_missing_counts": {"crossing_edge_count": 100},
            "network_structural_extra_counts": {"connection_count": 1872},
        },
        reason="iterative_direct_local_teacher_replay_promoted_by_reference_delta",
    )

    assert decision["status"] == "blocked"
    assert decision["reason"] == "movement_rebuild_no_reference_delta_improvement"


def test_movement_rebuild_promotion_uses_structural_guard_baseline() -> None:
    decision = _movement_rebuild_reference_delta_promotion_decision(
        baseline_delta_report={
            "status": "pass",
            "junction_pattern_mismatch_field_counts": {
                "movement_signature_counts": 13,
            },
            "network_structural_missing_counts": {"crossing_edge_count": 127},
            "network_structural_extra_counts": {"connection_count": 2664},
        },
        candidate_delta_report={
            "status": "pass",
            "junction_pattern_mismatch_field_counts": {},
            "junction_pattern_mismatch_count": 0,
            "network_structural_missing_counts": {"crossing_edge_count": 147},
            "network_structural_extra_counts": {"connection_count": 2649},
        },
        structural_guard_delta_report={
            "status": "pass",
            "junction_pattern_mismatch_field_counts": {
                "movement_signature_counts": 30,
            },
            "network_structural_missing_counts": {"crossing_edge_count": 145},
            "network_structural_extra_counts": {"connection_count": 570},
        },
        reason="final_movement_rebuild_promoted_by_reference_delta",
    )

    assert decision["status"] == "blocked"
    assert decision["reason"] == "reference_structural_delta_regressed"
    assert decision["guard_total_structural_delta_score"] == 715


def test_movement_rebuild_promotion_blocks_controlled_tls_regression(tmp_path: Path) -> None:
    baseline_net = tmp_path / "baseline.net.xml"
    candidate_net = tmp_path / "candidate.net.xml"
    baseline_net.write_text(
        '<net><connection from="a" to="b" fromLane="0" toLane="0" tl="tls" linkIndex="0" /></net>',
        encoding="utf-8",
    )
    candidate_net.write_text(
        '<net><connection from="a" to="b" fromLane="0" toLane="0" /></net>',
        encoding="utf-8",
    )

    decision = _movement_rebuild_reference_delta_promotion_decision(
        baseline_delta_report={
            "status": "pass",
            "candidate_net_file": str(baseline_net),
            "junction_pattern_mismatch_field_counts": {"movement_signature_counts": 5},
            "network_structural_missing_counts": {"connection_count": 10},
            "network_structural_extra_counts": {},
        },
        candidate_delta_report={
            "status": "pass",
            "candidate_net_file": str(candidate_net),
            "junction_pattern_mismatch_field_counts": {},
            "network_structural_missing_counts": {},
            "network_structural_extra_counts": {},
        },
        reason="final_movement_rebuild_promoted_by_reference_delta",
    )

    assert decision["status"] == "blocked"
    assert decision["reason"] == "controlled_tls_connection_regressed"
    assert decision["baseline_controlled_connection_count"] == 1
    assert decision["candidate_controlled_connection_count"] == 0
    assert decision["controlled_connection_regression_count"] == 1


def test_reference_delta_promotion_prefers_candidate_with_lower_tls_semantic_score() -> None:
    decision = _reference_delta_promotion_decision(
        candidate_delta_report={
            "status": "pass",
            "network_structural_missing_counts": {"tls_controlled_connection_count": 165},
            "network_structural_extra_counts": {"traffic_light_junction_count": 46},
        },
        baseline_delta_report={
            "status": "pass",
            "network_structural_missing_counts": {"tls_shared_linkindex_group_count": 40},
            "network_structural_extra_counts": {"traffic_light_junction_count": 354},
        },
        reason="tls_aggregation_promoted_by_reference_delta",
    )

    assert decision["status"] == "pass"
    assert decision["reason"] == "tls_aggregation_promoted_by_reference_delta"
    assert decision["candidate_tls_semantic_delta_score"] == 211
    assert decision["baseline_tls_semantic_delta_score"] == 394


def test_network_plan_blocks_when_layers_and_reference_are_missing() -> None:
    plan = derive_network_plan()

    assert plan["status"] == "blocked"
    assert plan["network_plan_status"] == "needs_user_confirmation"
    assert plan["missing_blockers"] == ["network_plan"]
    assert "traffic layers" in plan["next_question"]
    assert "reference_matched" in plan["network_detail_options"]


def test_network_plan_blocks_named_reference_without_reference_artifact() -> None:
    plan = derive_network_plan(
        user_request="Generate a city-center SUMO network matching a manually cleaned reference network",
    )

    assert plan["status"] == "blocked"
    assert plan["network_plan_status"] == "needs_reference_artifact"
    assert plan["network_detail_target"] == "reference_matched"
    assert plan["reference_target"] == "manually cleaned reference network"
    assert plan["missing_blockers"] == ["reference_network_or_policy"]
    assert "reference SUMO .net.xml" in plan["next_question"]


def test_standard_plan_selects_multimodal_profile_only_for_bicycle_or_pedestrian_layers() -> None:
    vehicle = derive_network_plan(traffic_layers="passenger")
    multimodal = derive_network_plan(traffic_layers="passenger,bicycle,pedestrian")
    walking = derive_network_plan(traffic_layers=["passenger", "walk"])

    assert (vehicle["netconvert_profile"], vehicle["multimodal_modes"], vehicle["network_layers"]) == (
        "vehicle_core", [], ["vehicle"])
    assert (multimodal["netconvert_profile"], multimodal["multimodal_modes"], multimodal["network_layers"]) == (
        "multimodal", ["bicycle", "pedestrian"], ["multimodal", "vehicle"])
    assert (walking["netconvert_profile"], walking["multimodal_modes"]) == ("multimodal", ["pedestrian"])
    assert vehicle["primary_network_layer"] == multimodal["primary_network_layer"] == "vehicle"
    # Without a vehicle mode no vehicle layer is cut; the plan names only the layer the cleanup writes.
    cycling = derive_network_plan(traffic_layers="bicycle")
    assert (cycling["network_layers"], cycling["primary_network_layer"]) == (["multimodal"], "multimodal")
    assert resolve_network_layers(None, "bicycle") == cycling["network_layers"]
    confirmed = derive_network_plan(highway_classes="arterial", traffic_layers="passenger,bicycle")
    assert (confirmed["network_plan_status"], confirmed["netconvert_profile"], confirmed["multimodal_modes"]) == (
        "confirmed", "multimodal", ["bicycle"])


@pytest.mark.parametrize(("network_layers", "traffic_layers", "expected"), [
    (None, "passenger", ["vehicle"]),
    ("", "passenger,pedestrian", ["multimodal", "vehicle"]),
    (None, "bicycle", ["multimodal"]),
    ("vehicle", "passenger,bicycle", ["vehicle"]),
    ("Multimodal, vehicle", "bus,walk", ["multimodal", "vehicle"]),
])
def test_requested_network_layers_follow_the_plan_and_the_traffic_layers(network_layers, traffic_layers, expected):
    assert resolve_network_layers(network_layers, traffic_layers) == expected


def test_network_plan_derives_reference_policy_from_reference_net(tmp_path: Path) -> None:
    reference_net_file = tmp_path / "manual-reference.net.xml"
    _write_reference_net(reference_net_file)

    plan = derive_network_plan(
        user_request="Generate an OSM network that matches a manually cleaned reference network",
        network_profile="reference_matched",
        reference_net_file=reference_net_file,
    )

    assert plan["status"] == "pass"
    assert plan["network_plan_status"] == "inferred_from_reference_policy"
    assert plan["network_profile"] == "reference_matched"
    assert plan["reference_net_file"] == str(reference_net_file)
    assert plan["network_detail_target"] == "reference_matched"
    assert plan["primary_network_layer"] == "passenger_vehicle"
    assert plan["default_routeability_layer"] == "vehicle_core"
    assert plan["default_netedit_comparison_layer"] == "reference_visual_detail"
    assert plan["vehicle_core_highway_classes"] == plan["highway_classes"]
    assert "service" not in plan["highway_classes"]
    assert "service" in plan["reference_visual_detail_highway_classes"]
    assert "service" in plan["reference_visual_detail_only_highway_classes"]
    assert "primary" in plan["highway_classes"]
    assert "residential" in plan["highway_classes"]
    assert "cycleway" not in plan["highway_classes"]
    assert "footway" not in plan["highway_classes"]
    assert "path" not in plan["highway_classes"]
    assert {"cycleway", "footway", "path"} <= set(plan["reference_visual_detail_highway_classes"])
    assert {"cycleway", "footway", "path"} <= set(plan["reference_visual_detail_only_highway_classes"])
    assert {"passenger", "bicycle", "pedestrian", "bus"} <= set(plan["movement_layers"])
    assert set(plan["auxiliary_modal_layers"]) == {"bicycle", "pedestrian", "bus"}
    assert plan["reference_policy"]["reference_policy_status"] == "analyzed"
    assert plan["reference_policy"]["passenger_edge_type_counts"]["highway.service"] == 2
    assert plan["reference_policy"]["visual_detail_edge_type_counts"]["highway.footway"] == 1
    assert plan["service_passenger_policy"] == "reference_match"
    assert "routeability_audit" in plan["validation_gates"]
    assert "standard_nema_scan" in plan["validation_gates"]
    assert "scope_matched_reference_comparison" in plan["validation_gates"]
    assert "reference_join_audit" in plan["validation_gates"]
    assert "junction_pattern_index" in plan["validation_gates"]
    assert "road_connectivity_parity" in plan["validation_gates"]
    assert "connection_semantics_parity" in plan["validation_gates"]
    assert "tls_semantics_parity" in plan["validation_gates"]
    assert "internal_junction_parity" in plan["validation_gates"]
    assert "connection_mode_audit" in plan["validation_gates"]
    assert "netedit_connection_mode_review" not in plan["validation_gates"]
    assert "teacher_guided_junction_parity" in plan["validation_gates"]


def test_network_plan_derives_reference_source_way_ids_from_osm_edge_ids(tmp_path: Path) -> None:
    reference_net_file = tmp_path / "manual-reference.net.xml"
    reference_net_file.write_text(
        """<net>
    <edge id="12345#0" type="highway.primary">
        <lane id="12345#0_0" index="0" allow="passenger" speed="13.9" length="25.0"/>
    </edge>
    <edge id="-67890#2" type="highway.service">
        <lane id="-67890#2_0" index="0" allow="passenger pedestrian" speed="5.0" length="25.0"/>
    </edge>
    <edge id="synthetic_edge" type="highway.footway">
        <lane id="synthetic_edge_0" index="0" allow="pedestrian" speed="5.0" length="25.0"/>
    </edge>
</net>""",
        encoding="utf-8",
    )

    plan = derive_network_plan(
        user_request="Generate an OSM network that matches a manually cleaned reference network",
        network_profile="reference_matched",
        reference_net_file=reference_net_file,
    )

    assert plan["reference_source_way_ids"] == ["12345", "67890"]
    assert plan["reference_policy"]["reference_source_way_id_count"] == 2


def test_reference_matched_plan_keeps_service_out_of_vehicle_core(tmp_path: Path) -> None:
    reference_net_file = tmp_path / "manual-reference.net.xml"
    _write_reference_net(reference_net_file)

    plan = derive_network_plan(
        user_request="Generate an OSM network that mimics a manually cleaned TUM reference network",
        network_profile="reference_matched",
        reference_net_file=reference_net_file,
    )

    assert plan["status"] == "pass"
    assert "service" not in plan["highway_classes"]
    assert "service" not in plan["vehicle_core_highway_classes"]
    assert "service" in plan["reference_visual_detail_highway_classes"]
    assert "service" in plan["reference_visual_detail_only_highway_classes"]
    assert plan["service_passenger_policy"] == "reference_match"


def test_reference_bbox_uses_reference_geometry_not_stale_orig_boundary(tmp_path: Path) -> None:
    reference_net_file = tmp_path / "clipped-reference.net.xml"
    reference_net_file.write_text(
        """<net>
    <location netOffset="0.00,0.00" convBoundary="100.00,300.00,200.00,400.00" origBoundary="0.000000,0.000000,99.000000,99.000000"/>
    <junction id="left" type="priority" x="100.00" y="300.00"/>
    <junction id="right" type="priority" x="200.00" y="400.00"/>
    <edge id="e0" from="left" to="right" type="highway.primary">
        <lane id="e0_0" index="0" speed="13.9" length="141.0" shape="100.00,300.00 200.00,400.00"/>
    </edge>
</net>""",
        encoding="utf-8",
    )

    report = derive_reference_net_bbox(
        reference_net_file,
        padding_m=0.0,
        xy_to_latlon_func=lambda x, y: (y / 100.0, x / 100.0),
    )

    assert report["status"] == "pass"
    assert report["reference_bbox_status"] == "derived_from_reference_geometry"
    assert report["reference_bbox"] == "1.0000000,3.0000000,2.0000000,4.0000000"
    assert report["reference_bbox_source"] == "junction_and_lane_geometry"
    assert report["reference_orig_boundary"] == "0.000000,0.000000,99.000000,99.000000"


def test_service_permissions_do_not_overwrite_an_invalid_network(tmp_path: Path) -> None:
    net_file = tmp_path / "network.net.xml"
    net_file.write_text(
        """<net>
    <edge id="service_a" type="highway.service">
        <lane id="service_a_0" index="0" allow="bicycle delivery pedestrian" speed="5.0" length="25.0"/>
    </edge>
    <edge id="residential_b" type="highway.residential">
        <lane id="residential_b_0" index="0" allow="passenger" speed="13.9" length="25.0"/>
    </edge>
</net>""",
        encoding="utf-8",
    )

    before = net_file.read_bytes()
    report = apply_service_passenger_permissions(net_file, policy="allow_vehicle_service")

    root = ET.parse(net_file).getroot()
    service_lane = root.find("./edge[@id='service_a']/lane")
    residential_lane = root.find("./edge[@id='residential_b']/lane")
    assert report["status"] == "blocked"
    assert report["service_passenger_permission_status"] == "failed"
    assert net_file.read_bytes() == before
    assert report["service_edge_count"] == 1
    assert report["changed_lane_count"] == 1
    assert "passenger" not in service_lane.attrib["allow"].split()
    assert residential_lane.attrib["allow"] == "passenger"


def test_export_plain_net_for_teacher_guided_repair_resolves_relative_output_dir(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    net_file = tmp_path / "candidate.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    calls: dict[str, object] = {}

    def fake_command(command, **kwargs):
        calls["command"] = command
        calls["cwd"] = kwargs["cwd"]
        plain_prefix = Path(command[-1])
        for suffix in (".nod.xml", ".edg.xml", ".con.xml"):
            Path(f"{plain_prefix}{suffix}").write_text("<xml/>", encoding="utf-8")
        return {"status": "pass", "returncode": 0}

    report = export_plain_net_for_teacher_guided_repair(
        net_file=Path("candidate.net.xml"),
        output_dir=Path("plain"),
        prefix="demo",
        command_runner=fake_command,
    )

    expected_prefix = tmp_path / "plain" / "demo"
    assert report["status"] == "pass"
    assert calls["command"][-1] == str(expected_prefix)
    assert calls["cwd"] == tmp_path / "plain"
    assert report["raw_node_file"] == str(expected_prefix) + ".nod.xml"


def test_export_plain_net_for_teacher_guided_repair_uses_short_source_copy(
    tmp_path: Path,
) -> None:
    # Keep the fixture deliberately long while reserving room for the
    # per-run pytest temp root on Windows, whose legacy path limit is still
    # enforced by some Python installations.
    short_root = tmp_path.parent.parent
    source_name = f"source_{tmp_path.parent.name}_{tmp_path.name[-8:]}_"
    file_name = "candidate_" + "y" * 48 + ".net.xml"
    available_dir_chars = 220 - len(str(short_root)) - 1 - len(file_name)
    long_dir = short_root / (source_name + "x" * max(16, available_dir_chars - len(source_name)))
    net_file = long_dir / file_name
    net_file.parent.mkdir(parents=True, exist_ok=True)
    net_file.write_text("<net/>", encoding="utf-8")
    calls: dict[str, object] = {}

    def fake_command(command, **kwargs):
        calls["command"] = command
        source_arg = Path(command[command.index("--sumo-net-file") + 1])
        assert len(str(source_arg)) < 120
        assert source_arg.name == "plain_source.net.xml"
        assert (kwargs["cwd"] / source_arg).exists()
        plain_prefix = Path(command[-1])
        for suffix in (".nod.xml", ".edg.xml", ".con.xml"):
            Path(f"{plain_prefix}{suffix}").write_text("<xml/>", encoding="utf-8")
        return {"status": "pass", "returncode": 0}

    report = export_plain_net_for_teacher_guided_repair(
        net_file=net_file,
        output_dir=tmp_path / "plain",
        prefix="demo",
        command_runner=fake_command,
    )

    assert report["status"] == "pass"
    command = calls["command"]
    assert command[command.index("--sumo-net-file") + 1] == "plain_source.net.xml"


def test_export_plain_net_for_teacher_guided_repair_synthesizes_missing_used_edge_types(
    tmp_path: Path,
) -> None:
    net_file = tmp_path / "candidate.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")

    def fake_command(command, **_kwargs):
        plain_prefix = Path(command[-1])
        Path(f"{plain_prefix}.nod.xml").write_text("<nodes/>", encoding="utf-8")
        Path(f"{plain_prefix}.con.xml").write_text("<connections/>", encoding="utf-8")
        Path(f"{plain_prefix}.typ.xml").write_text(
            '<types><type id="highway.residential" priority="3" numLanes="1" speed="13.89"/></types>',
            encoding="utf-8",
        )
        Path(f"{plain_prefix}.edg.xml").write_text(
            """<edges>
    <edge id="753083363" from="a" to="b" type="cycleway.lane|highway.unclassified"
          priority="4" numLanes="4" speed="8.33">
        <lane index="0" allow="pedestrian" width="2.00"/>
        <lane index="1" allow="bicycle" width="1.00"/>
    </edge>
</edges>""",
            encoding="utf-8",
        )
        return {"status": "pass", "returncode": 0}

    report = export_plain_net_for_teacher_guided_repair(
        net_file=net_file,
        output_dir=tmp_path / "plain",
        prefix="demo",
        command_runner=fake_command,
    )

    type_root = ET.parse(report["raw_type_file"]).getroot()
    synthesized = type_root.find("./type[@id='cycleway.lane|highway.unclassified']")
    assert report["status"] == "pass"
    assert report["synthesized_edge_type_count"] == 1
    assert report["synthesized_edge_type_ids"] == ["cycleway.lane|highway.unclassified"]
    assert synthesized is not None
    assert synthesized.attrib["priority"] == "4"
    assert synthesized.attrib["numLanes"] == "4"
    assert synthesized.attrib["speed"] == "8.33"


def test_export_plain_net_for_teacher_guided_repair_restores_false_tls_plain_nodes(
    tmp_path: Path,
) -> None:
    net_file = tmp_path / "candidate.net.xml"
    net_file.write_text(
        """<net>
    <junction id="j_false" type="priority"/>
    <junction id="j_real" type="traffic_light"/>
    <tlLogic id="j_real" type="static" programID="0" offset="0"/>
</net>""",
        encoding="utf-8",
    )

    def fake_command(command, **_kwargs):
        plain_prefix = Path(command[-1])
        Path(f"{plain_prefix}.nod.xml").write_text(
            """<nodes>
    <node id="j_false" type="traffic_light" x="0" y="0"/>
    <node id="j_real" type="traffic_light" x="1" y="0"/>
</nodes>""",
            encoding="utf-8",
        )
        Path(f"{plain_prefix}.edg.xml").write_text("<edges/>", encoding="utf-8")
        Path(f"{plain_prefix}.con.xml").write_text("<connections/>", encoding="utf-8")
        Path(f"{plain_prefix}.tll.xml").write_text(
            '<tlLogics><tlLogic id="j_real" type="static" programID="0" offset="0"/></tlLogics>',
            encoding="utf-8",
        )
        return {"status": "pass", "returncode": 0}

    report = export_plain_net_for_teacher_guided_repair(
        net_file=net_file,
        output_dir=tmp_path / "plain",
        prefix="demo",
        command_runner=fake_command,
    )

    node_root = ET.parse(report["raw_node_file"]).getroot()
    assert report["restored_false_traffic_light_plain_node_count"] == 1
    assert report["restored_false_traffic_light_plain_node_ids"] == ["j_false"]
    assert node_root.find("./node[@id='j_false']").attrib["type"] == "priority"
    assert node_root.find("./node[@id='j_real']").attrib["type"] == "traffic_light"


def test_export_plain_net_for_teacher_guided_repair_prunes_stale_plain_tllogics(
    tmp_path: Path,
) -> None:
    net_file = tmp_path / "candidate.net.xml"
    net_file.write_text(
        """<net>
    <junction id="old_tls" type="priority"/>
    <junction id="cluster_tls" type="traffic_light" tl="cluster_tls"/>
    <tlLogic id="cluster_tls" type="static" programID="0" offset="0"/>
</net>""",
        encoding="utf-8",
    )

    def fake_command(command, **_kwargs):
        plain_prefix = Path(command[-1])
        Path(f"{plain_prefix}.nod.xml").write_text(
            """<nodes>
    <node id="old_tls" type="traffic_light" x="0" y="0"/>
    <node id="cluster_tls" type="traffic_light" tl="cluster_tls" x="1" y="0"/>
</nodes>""",
            encoding="utf-8",
        )
        Path(f"{plain_prefix}.edg.xml").write_text("<edges/>", encoding="utf-8")
        Path(f"{plain_prefix}.con.xml").write_text("<connections/>", encoding="utf-8")
        Path(f"{plain_prefix}.tll.xml").write_text(
            """<tlLogics>
    <tlLogic id="old_tls" type="static" programID="0" offset="0"/>
    <tlLogic id="cluster_tls" type="static" programID="0" offset="0"/>
    <connection from="a" to="b" fromLane="0" toLane="0" tl="old_tls" linkIndex="0"/>
    <connection from="c" to="d" fromLane="0" toLane="0" tl="cluster_tls" linkIndex="0"/>
</tlLogics>""",
            encoding="utf-8",
        )
        return {"status": "pass", "returncode": 0}

    report = export_plain_net_for_teacher_guided_repair(
        net_file=net_file,
        output_dir=tmp_path / "plain",
        prefix="demo",
        command_runner=fake_command,
    )

    tllogic_root = ET.parse(report["raw_tllogic_file"]).getroot()
    assert report["status"] == "pass"
    assert report["restored_false_traffic_light_plain_node_ids"] == ["old_tls"]
    assert report["removed_stale_plain_tllogic_ids"] == ["old_tls"]
    assert report["removed_stale_plain_tllogic_count"] == 1
    assert report["removed_stale_plain_tllogic_connection_count"] == 1
    assert tllogic_root.find("./tlLogic[@id='old_tls']") is None
    assert tllogic_root.find("./tlLogic[@id='cluster_tls']") is not None
    assert tllogic_root.find("./connection[@tl='old_tls']") is None
    assert tllogic_root.find("./connection[@tl='cluster_tls']") is not None


def test_export_plain_net_for_teacher_guided_repair_shortens_long_plain_prefix(
    tmp_path: Path,
) -> None:
    net_file = tmp_path / "candidate.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    long_prefix = "sumo_osm_cleanup_post_teacher_tls_connection_repair_movement_rebuild_" + ("x" * 160)

    def fake_command(command, **_kwargs):
        plain_prefix = Path(command[-1])
        assert len(str(plain_prefix.resolve())) + len(".nod.xml") < 240
        for suffix in (".nod.xml", ".edg.xml", ".con.xml"):
            Path(f"{plain_prefix}{suffix}").write_text("<xml/>", encoding="utf-8")
        return {"status": "pass", "returncode": 0}

    report = export_plain_net_for_teacher_guided_repair(
        net_file=net_file,
        output_dir=tmp_path / "plain",
        prefix=long_prefix,
        command_runner=fake_command,
    )

    assert report["status"] == "pass"
    assert report["plain_output_prefix_shortened"] is True
    assert Path(report["plain_output_prefix"]).name.endswith("_" + report["plain_output_prefix_digest"])
