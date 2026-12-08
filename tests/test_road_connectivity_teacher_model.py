from pathlib import Path

from astra_sumo.core.road.road_connectivity_teacher_model import (
    audit_road_connectivity_parity,
    build_internal_movement_replay_audit,
    build_road_connection_topology_replay_audit,
    build_road_template_repair_queue,
    compare_net_road_template_parity,
    compare_road_template_summaries,
    summarize_net_road_connection_templates,
    summarize_net_road_lane_model_templates,
)


def test_summarize_net_road_lane_model_templates_excludes_internal_edges(tmp_path: Path) -> None:
    net_file = tmp_path / "teacher.net.xml"
    net_file.write_text(
        """<net>
  <edge id="a" from="n1" to="n2" type="cycleway.track|highway.tertiary">
    <lane id="a_0" index="0" allow="pedestrian" shape="0,0 10,0"/>
    <lane id="a_1" index="1" allow="bicycle" shape="0,1 10,1"/>
  </edge>
  <edge id="b" from="n2" to="n3" type="cycleway.track|highway.tertiary">
    <lane id="b_0" index="0" allow="pedestrian" shape="10,0 20,0"/>
    <lane id="b_1" index="1" allow="bicycle" shape="10,1 20,1"/>
  </edge>
  <edge id=":n2_0" function="internal">
    <lane id=":n2_0_0" index="0" allow="passenger" shape="10,0 11,0"/>
  </edge>
  <edge id="c" from="n3" to="n4" type="highway.residential">
    <lane id="c_0" index="0" allow="passenger" shape="20,0 30,0"/>
  </edge>
</net>""",
        encoding="utf-8",
    )

    templates = summarize_net_road_lane_model_templates(net_file)

    assert templates == [
        {
            "type": "cycleway.track|highway.tertiary",
            "lane_signature": [
                "index=0|allow=pedestrian|disallow=",
                "index=1|allow=bicycle|disallow=",
            ],
            "count": 2,
            "example_edge_ids": ["a", "b"],
        },
        {
            "type": "highway.residential",
            "lane_signature": ["index=0|allow=passenger|disallow="],
            "count": 1,
            "example_edge_ids": ["c"],
        },
    ]


def test_summarize_net_road_connection_templates_groups_road_level_movements(tmp_path: Path) -> None:
    net_file = tmp_path / "teacher.net.xml"
    net_file.write_text(
        """<net>
  <edge id="a" from="n1" to="n2" type="highway.tertiary">
    <lane id="a_0" index="0" allow="passenger" shape="0,0 10,0"/>
  </edge>
  <edge id="b" from="n2" to="n3" type="highway.residential">
    <lane id="b_0" index="0" allow="passenger" shape="10,0 20,0"/>
  </edge>
  <edge id="c" from="n4" to="n2" type="highway.tertiary">
    <lane id="c_0" index="0" allow="passenger" shape="0,5 10,0"/>
  </edge>
  <edge id=":n2_0" function="internal">
    <lane id=":n2_0_0" index="0" allow="passenger" shape="10,0 11,0"/>
  </edge>
  <connection from="a" to="b" fromLane="0" toLane="0" dir="s" via=":n2_0_0" tl="n2" linkIndex="0"/>
  <connection from="c" to="b" fromLane="0" toLane="0" dir="s"/>
  <connection from="b" to="a" fromLane="0" toLane="0" dir="t"/>
  <connection from="a" to=":n2_0" fromLane="0" toLane="0" dir="s"/>
</net>""",
        encoding="utf-8",
    )

    templates = summarize_net_road_connection_templates(net_file)

    assert templates == [
        {
            "dir": "s",
            "from_type": "highway.tertiary",
            "from_lane": "0",
            "from_lane_signature": ["index=0|allow=passenger|disallow="],
            "to_type": "highway.residential",
            "to_lane": "0",
            "to_lane_signature": ["index=0|allow=passenger|disallow="],
            "count": 2,
            "example_connections": ["a[0]->b[0]", "c[0]->b[0]"],
        },
        {
            "dir": "t",
            "from_type": "highway.residential",
            "from_lane": "0",
            "from_lane_signature": ["index=0|allow=passenger|disallow="],
            "to_type": "highway.tertiary",
            "to_lane": "0",
            "to_lane_signature": ["index=0|allow=passenger|disallow="],
            "count": 1,
            "example_connections": ["b[0]->a[0]"],
        },
    ]


def test_compare_road_template_summaries_reports_key_level_parity() -> None:
    teacher_templates = [
        {"type": "highway.service", "lane_signature": ["vehicle"], "count": 10},
        {"type": "highway.footway", "lane_signature": ["pedestrian"], "count": 4},
    ]
    candidate_templates = [
        {"type": "highway.service", "lane_signature": ["vehicle"], "count": 7},
        {"type": "highway.path", "lane_signature": ["pedestrian bicycle"], "count": 3},
    ]

    report = compare_road_template_summaries(
        teacher_templates,
        candidate_templates,
        key_fields=["type", "lane_signature"],
    )

    assert report == {
        "status": "fail",
        "missing_template_count": 1,
        "extra_template_count": 1,
        "common_template_count": 1,
        "common_count_delta_sum": 3,
        "missing_templates": [
            {"type": "highway.footway", "lane_signature": ["pedestrian"], "count": 4}
        ],
        "extra_templates": [
            {"type": "highway.path", "lane_signature": ["pedestrian bicycle"], "count": 3}
        ],
    }


def test_compare_net_road_template_parity_reports_lane_and_connection_delta(tmp_path: Path) -> None:
    teacher_net = tmp_path / "teacher.net.xml"
    candidate_net = tmp_path / "candidate.net.xml"
    teacher_net.write_text(
        """<net>
  <edge id="a" from="n1" to="n2" type="highway.service">
    <lane id="a_0" index="0" allow="passenger" shape="0,0 10,0"/>
  </edge>
  <edge id="b" from="n2" to="n3" type="highway.service">
    <lane id="b_0" index="0" allow="passenger" shape="10,0 20,0"/>
  </edge>
  <edge id="foot" from="n2" to="n4" type="highway.footway">
    <lane id="foot_0" index="0" allow="pedestrian" shape="10,0 10,5"/>
  </edge>
  <connection from="a" to="b" fromLane="0" toLane="0" dir="s"/>
</net>""",
        encoding="utf-8",
    )
    candidate_net.write_text(
        """<net>
  <edge id="a" from="n1" to="n2" type="highway.service">
    <lane id="a_0" index="0" allow="passenger" shape="0,0 10,0"/>
  </edge>
  <edge id="b" from="n2" to="n3" type="highway.residential">
    <lane id="b_0" index="0" allow="passenger" shape="10,0 20,0"/>
  </edge>
  <connection from="a" to="b" fromLane="0" toLane="0" dir="s"/>
</net>""",
        encoding="utf-8",
    )

    report = compare_net_road_template_parity(teacher_net, candidate_net)

    assert report["status"] == "fail"
    assert report["gate"] == {
        "road_layer_status": "fail",
        "can_enter_junction_replay": False,
        "blocking_reason": "road_template_parity_failed",
        "lane_missing_template_count": 1,
        "connection_missing_template_count": 1,
        "lane_extra_template_count": 1,
        "connection_extra_template_count": 1,
        "lane_common_count_delta_sum": 1,
        "connection_common_count_delta_sum": 0,
    }
    assert report["lane_template_summary"]["teacher_edge_count"] == 3
    assert report["lane_template_summary"]["candidate_edge_count"] == 2
    assert report["lane_template_summary"]["parity"]["missing_template_count"] == 1
    assert report["lane_template_summary"]["parity"]["extra_template_count"] == 1
    assert report["lane_template_summary"]["parity"]["common_count_delta_sum"] == 1
    assert report["connection_template_summary"]["teacher_connection_count"] == 1
    assert report["connection_template_summary"]["candidate_connection_count"] == 1
    assert report["connection_template_summary"]["parity"]["missing_template_count"] == 1
    assert report["connection_template_summary"]["parity"]["extra_template_count"] == 1
    assert report["connection_template_summary"]["parity"]["common_template_count"] == 0
    assert {item["layer"] for item in report["repair_queue"]} == {"lane", "connection"}
    assert {item["difference"] for item in report["repair_queue"]} == {
        "missing_teacher_template",
        "extra_candidate_template",
    }


def test_compare_net_road_template_parity_separates_connection_topology_from_lane_signature(
    tmp_path: Path,
) -> None:
    teacher_net = tmp_path / "teacher.net.xml"
    candidate_net = tmp_path / "candidate.net.xml"
    teacher_net.write_text(
        """<net>
  <edge id="a" from="n1" to="n2" type="highway.service">
    <lane id="a_0" index="0" allow="passenger" shape="0,0 10,0"/>
  </edge>
  <edge id="b" from="n2" to="n3" type="highway.service">
    <lane id="b_0" index="0" allow="passenger" shape="10,0 20,0"/>
  </edge>
  <connection from="a" to="b" fromLane="0" toLane="0" dir="s"/>
</net>""",
        encoding="utf-8",
    )
    candidate_net.write_text(
        """<net>
  <edge id="a" from="n1" to="n2" type="highway.service">
    <lane id="a_0" index="0" allow="pedestrian passenger" shape="0,0 10,0"/>
  </edge>
  <edge id="b" from="n2" to="n3" type="highway.service">
    <lane id="b_0" index="0" allow="pedestrian passenger" shape="10,0 20,0"/>
  </edge>
  <connection from="a" to="b" fromLane="0" toLane="0" dir="s"/>
</net>""",
        encoding="utf-8",
    )

    report = compare_net_road_template_parity(teacher_net, candidate_net)

    assert report["connection_template_summary"]["parity"]["status"] == "fail"
    assert report["connection_topology_summary"]["parity"]["status"] == "pass"
    assert report["connection_topology_summary"]["parity"]["common_template_count"] == 1


def test_compare_net_road_template_parity_can_use_effective_permission_roles(
    tmp_path: Path,
) -> None:
    teacher_net = tmp_path / "teacher.net.xml"
    candidate_net = tmp_path / "candidate.net.xml"
    teacher_net.write_text(
        """<net>
  <edge id="a" from="n1" to="n2" type="highway.service">
    <lane id="a_0" index="0" allow="passenger" shape="0,0 10,0"/>
  </edge>
</net>""",
        encoding="utf-8",
    )
    candidate_net.write_text(
        """<net>
  <edge id="a" from="n1" to="n2" type="highway.service">
    <lane id="a_0" index="0"
      disallow="private taxi delivery truck trailer bus coach bicycle pedestrian wheelchair motorcycle moped scooter tram rail_urban rail rail_electric rail_fast"
      shape="0,0 10,0"/>
  </edge>
</net>""",
        encoding="utf-8",
    )

    raw_report = compare_net_road_template_parity(teacher_net, candidate_net)
    semantic_report = compare_net_road_template_parity(
        teacher_net,
        candidate_net,
        semantic_gate=True,
    )

    assert raw_report["status"] == "fail"
    assert semantic_report["status"] == "pass"
    assert semantic_report["gate"]["comparison_basis"] == "semantic"
    assert semantic_report["gate"]["raw_road_layer_status"] == "fail"
    assert semantic_report["semantic_lane_template_summary"]["parity"]["status"] == "pass"


def test_build_road_template_repair_queue_prioritizes_road_layer_deltas() -> None:
    parity_report = {
        "lane_template_summary": {
            "parity": {
                "missing_templates": [
                    {"type": "highway.footway", "lane_signature": ["pedestrian"], "count": 4}
                ],
                "extra_templates": [
                    {"type": "highway.path", "lane_signature": ["bicycle"], "count": 2}
                ],
            }
        },
        "connection_template_summary": {
            "parity": {
                "missing_templates": [
                    {"dir": "s", "from_type": "highway.service", "to_type": "highway.service", "count": 6}
                ],
                "extra_templates": [
                    {"dir": "t", "from_type": "highway.service", "to_type": "highway.service", "count": 1}
                ],
            }
        },
    }

    queue = build_road_template_repair_queue(parity_report, max_items=3)

    assert queue == [
        {
            "layer": "connection",
            "difference": "missing_teacher_template",
            "priority": 6,
            "template": {
                "dir": "s",
                "from_type": "highway.service",
                "to_type": "highway.service",
                "count": 6,
            },
        },
        {
            "layer": "lane",
            "difference": "missing_teacher_template",
            "priority": 4,
            "template": {
                "type": "highway.footway",
                "lane_signature": ["pedestrian"],
                "count": 4,
            },
        },
        {
            "layer": "lane",
            "difference": "extra_candidate_template",
            "priority": 2,
            "template": {
                "type": "highway.path",
                "lane_signature": ["bicycle"],
                "count": 2,
            },
        },
    ]


def test_build_road_connection_topology_replay_audit_classifies_replayability(tmp_path: Path) -> None:
    teacher_net = tmp_path / "teacher.net.xml"
    candidate_net = tmp_path / "candidate.net.xml"
    teacher_net.write_text(
        """<net>
  <edge id="a" from="n1" to="n2"><lane id="a_0" index="0" allow="passenger"/></edge>
  <edge id="b" from="n2" to="n3"><lane id="b_0" index="0" allow="passenger"/></edge>
  <edge id="c" from="n2" to="n4"><lane id="c_0" index="0" allow="passenger"/></edge>
  <edge id="d" from="n2" to="n5"><lane id="d_0" index="0" allow="passenger"/></edge>
  <edge id=":n2_0" function="internal"><lane id=":n2_0_0" index="0"/></edge>
  <connection from="a" to="b" fromLane="0" toLane="0" dir="s"/>
  <connection from="a" to="c" fromLane="0" toLane="0" dir="r"/>
  <connection from="a" to="d" fromLane="0" toLane="0" via=":n2_0_0" dir="l"/>
</net>""",
        encoding="utf-8",
    )
    candidate_net.write_text(
        """<net>
  <edge id="a" from="n1" to="n2"><lane id="a_0" index="0" allow="passenger"/></edge>
  <edge id="b" from="n2" to="n3"><lane id="b_0" index="0" allow="passenger"/></edge>
  <edge id="d" from="n2" to="n5"><lane id="d_0" index="0" allow="passenger"/></edge>
</net>""",
        encoding="utf-8",
    )

    report = build_road_connection_topology_replay_audit(teacher_net, candidate_net)

    assert report["status"] == "pass"
    assert report["replayable_connection_count"] == 1
    assert report["blocked_connection_count"] == 2
    assert report["replayable_connections"] == [
        {"from": "a", "to": "b", "fromLane": "0", "toLane": "0", "dir": "s"}
    ]
    assert [item["blocking_reason"] for item in report["blocked_connections"]] == [
        "missing_to_edge",
        "missing_via_lane",
    ]


def test_build_road_connection_topology_replay_audit_ignores_existing_topology(tmp_path: Path) -> None:
    teacher_net = tmp_path / "teacher.net.xml"
    candidate_net = tmp_path / "candidate.net.xml"
    teacher_net.write_text(
        """<net>
  <edge id="a"><lane id="a_0" index="0"/></edge>
  <edge id="b"><lane id="b_0" index="0"/></edge>
  <connection from="a" to="b" fromLane="0" toLane="0" dir="s"/>
</net>""",
        encoding="utf-8",
    )
    candidate_net.write_text(
        """<net>
  <edge id="a"><lane id="a_0" index="0"/></edge>
  <edge id="b"><lane id="b_0" index="0"/></edge>
  <connection from="a" to="b" fromLane="0" toLane="0" dir="s"/>
</net>""",
        encoding="utf-8",
    )

    report = build_road_connection_topology_replay_audit(teacher_net, candidate_net)

    assert report["already_present_connection_count"] == 1
    assert report["replayable_connection_count"] == 0


def test_audit_road_connectivity_parity_writes_complete_gate_and_components(tmp_path: Path) -> None:
    teacher_net = tmp_path / "teacher.net.xml"
    candidate_net = tmp_path / "candidate.net.xml"
    network = """<net>
  <edge id="in" from="west" to="center"><lane id="in_0" index="0" allow="passenger" speed="13.9" shape="0,0 10,0"/></edge>
  <edge id="out" from="center" to="east"><lane id="out_0" index="0" allow="passenger" speed="13.9" shape="10,0 20,0"/></edge>
  <junction id="west" type="dead_end" x="0" y="0" incLanes="" intLanes=""/>
  <junction id="center" type="priority" x="10" y="0" incLanes="in_0" intLanes=""/>
  <junction id="east" type="dead_end" x="20" y="0" incLanes="out_0" intLanes=""/>
  <connection from="in" to="out" fromLane="0" toLane="0" dir="s"/>
</net>"""
    teacher_net.write_text(network, encoding="utf-8")
    candidate_net.write_text(network.replace('allow="passenger"', 'allow="bus"'), encoding="utf-8")

    report = audit_road_connectivity_parity(
        teacher_net,
        candidate_net,
        output_dir=tmp_path / "audit",
        prefix="road",
    )

    assert report["status"] == "fail"
    assert report["connection_topology_gate"]["status"] == "pass"
    assert report["road_template_gate"]["road_layer_status"] == "fail"
    assert Path(report["report_file"]).exists()
    assert Path(report["road_template_report_file"]).exists()
    assert Path(report["connection_topology_report_file"]).exists()
    assert Path(report["internal_movement_report_file"]).exists()


def test_build_internal_movement_replay_audit_groups_missing_movements_by_owner(
    tmp_path: Path,
) -> None:
    teacher_net = tmp_path / "teacher.net.xml"
    candidate_net = tmp_path / "candidate.net.xml"
    teacher_net.write_text(
        """<net>
  <edge id="in" from="a" to="j"><lane id="in_0" index="0"/></edge>
  <edge id="out" from="j" to="b"><lane id="out_0" index="0"/></edge>
  <edge id="back" from="j" to="a"><lane id="back_0" index="0"/></edge>
  <edge id=":j_0" function="internal"><lane id=":j_0_0" index="0"/></edge>
  <edge id=":j_1" function="internal"><lane id=":j_1_0" index="0"/></edge>
  <connection from="in" to="out" fromLane="0" toLane="0" via=":j_0_0" tl="j" linkIndex="0" dir="s"/>
  <connection from=":j_0" to="out" fromLane="0" toLane="0" dir="s"/>
  <connection from="in" to="back" fromLane="0" toLane="0" via=":j_1_0" tl="j" linkIndex="1" dir="t"/>
</net>""",
        encoding="utf-8",
    )
    candidate_net.write_text(
        """<net>
  <edge id="in" from="a" to="j"><lane id="in_0" index="0"/></edge>
  <edge id="out" from="j" to="b"><lane id="out_0" index="0"/></edge>
  <edge id="back" from="j" to="a"><lane id="back_0" index="0"/></edge>
  <edge id=":j_0" function="internal"><lane id=":j_0_0" index="0"/></edge>
  <edge id=":j_1" function="internal"><lane id=":j_1_0" index="0"/></edge>
</net>""",
        encoding="utf-8",
    )

    report = build_internal_movement_replay_audit(teacher_net, candidate_net)

    assert report["status"] == "pass"
    assert report["internal_movement_missing_count"] == 3
    assert report["tls_controlled_missing_count"] == 2
    assert report["turnaround_missing_count"] == 1
    assert report["non_turnaround_missing_count"] == 2
    assert report["owner_count"] == 1
    owner = report["owners"][0]
    assert owner["owner_id"] == "j"
    assert owner["missing_connection_count"] == 3
    assert owner["internal_via_connection_count"] == 2
    assert owner["internal_edge_connection_count"] == 1
    assert owner["tls_controlled_connection_count"] == 2
    assert owner["turnaround_connection_count"] == 1
    assert owner["non_turnaround_connection_count"] == 2
    assert owner["dir_counts"] == {"s": 2, "t": 1}
    assert owner["example_connections"][0]["tl"] == "j"
    assert owner["example_connections"][0]["linkIndex"] == "0"
