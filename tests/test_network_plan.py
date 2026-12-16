from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.network.network_permissions import apply_service_passenger_permissions
from astra_sumo.core.network.network_plan import derive_network_plan, resolve_network_layers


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


def test_standard_plan_builds_a_multimodal_master_for_every_request() -> None:
    vehicle = derive_network_plan(traffic_layers="passenger")
    multimodal = derive_network_plan(traffic_layers="passenger,bicycle,pedestrian")
    walking = derive_network_plan(traffic_layers=["passenger", "walk"])

    # A vehicle-only request gets the master of the full request and writes only the vehicle layer cut from it.
    assert (vehicle["netconvert_profile"], vehicle["multimodal_modes"], vehicle["network_layers"]) == (
        "multimodal", ["bicycle", "pedestrian"], ["vehicle"])
    assert vehicle["highway_classes"] == multimodal["highway_classes"]
    assert resolve_network_layers(None, "passenger") == ["vehicle"]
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
