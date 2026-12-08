import gzip
from copy import deepcopy
from pathlib import Path
import xml.etree.ElementTree as ET




def _road():
    path = Path(__file__).parents[1] / "benchmarks/hamburg_loaded_links_20261018_v1/candidate.net.xml.gz"
    root = ET.fromstring(gzip.decompress(path.read_bytes()))
    return root, root.find("edge[@id='554713076#0']")


def _access_case():
    return ET.fromstring(
        '<net version="1.20"><edge id="in" from="a" to="j">'
        '<lane id="in_0" index="0" allow="pedestrian"/><lane id="in_1" index="1" allow="bicycle"/>'
        '<lane id="in_2" index="2" allow="passenger"/></edge>'
        '<edge id="out" from="j" to="z"><lane id="out_0" index="0" allow="bicycle"/></edge>'
        '<edge id=":j_w0" function="walkingarea"><lane id=":j_w0_0" index="0" allow="pedestrian"/></edge>'
        '<junction id="j" type="priority"/>'
        '<connection from="in" fromLane="0" to=":j_w0" toLane="0"/>'
        '<connection from="in" fromLane="1" to="out" toLane="0"/></net>'
    )


def test_raw_sidewalk_duplication_is_a_source_relative_failure():
    from astra_sumo.core.network.network_nonmotor_access import compare_nonmotor_access

    before = _access_case()
    after = deepcopy(before)
    edge = after.find("edge[@id='in']")
    for index, lane in enumerate(edge.findall("lane")):
        lane.set("id", f"in_{index + 1}")
        lane.set("index", str(index + 1))
    extra = deepcopy(edge.find("lane"))
    extra.set("id", "in_0")
    extra.set("index", "0")
    edge.insert(0, extra)
    after.findall("connection")[1].set("fromLane", "2")
    plan = dict(
        operation=dict(operation="set_lane_count", params=dict(edge_id="in", num_lanes=4, add_side="right")),
        mutable_edge_ids=["in"],
        lane_index_mapping={"0": 1, "1": 2, "2": 3},
    )
    result = compare_nonmotor_access(before, after, plan)
    assert result["status"] == "fail"
    assert result["new_multiple_sidewalks"]
    assert any(c["source_lane"] == "in_0" for c in result["changes"])


def test_renamed_walking_area_keeps_junction_access():
    from astra_sumo.core.network.network_nonmotor_access import compare_nonmotor_access

    before = _access_case()
    after = deepcopy(before)
    edge = after.find("edge[@id=':j_w0']")
    edge.set("id", ":j_w1")
    edge.find("lane").set("id", ":j_w1_0")
    after.find("connection").set("to", ":j_w1")
    plan = dict(operation=dict(operation="set_lane_width", params={}), mutable_edge_ids=["in"])
    result = compare_nonmotor_access(before, after, plan)
    assert result["status"] == "pass"


def test_declared_physical_sidewalk_removal_is_reported():
    from astra_sumo.core.network.network_nonmotor_access import compare_nonmotor_access

    before = _access_case()
    after = deepcopy(before)
    edge = after.find("edge[@id='in']")
    edge.remove(edge.find("lane"))
    for index, lane in enumerate(edge.findall("lane")):
        lane.set("id", f"in_{index}")
        lane.set("index", str(index))
    after.remove(after.find("connection"))
    after.find("connection").set("fromLane", "0")
    plan = dict(
        operation=dict(operation="set_lane_count", params=dict(edge_id="in", num_lanes=2, remove_index=0)),
        mutable_edge_ids=["in"],
        lane_index_mapping={"1": 0, "2": 1},
    )
    result = compare_nonmotor_access(before, after, plan)
    assert result["status"] == "pass" and result["declared_removed_lane_ids"] == ["in_0"]


def test_declared_bicycle_turn_removal_is_not_an_unrequested_access_loss():
    from astra_sumo.core.network.network_nonmotor_access import compare_nonmotor_access

    before = _access_case()
    after = deepcopy(before)
    after.remove(after.findall("connection")[1])
    plan = dict(
        operation=dict(
            operation="delete_lane_connection", params={"from": "in", "fromLane": 1, "to": "out", "toLane": 0}
        ),
        mutable_edge_ids=["in", "out"],
    )
    result = compare_nonmotor_access(before, after, plan)
    assert result["status"] == "pass" and len(result["declared_removed_connections"]) == 1


def test_pedestrian_connection_direction_does_not_change_bidirectional_access():
    from astra_sumo.core.network.network_nonmotor_access import compare_nonmotor_access

    before = _access_case()
    after = deepcopy(before)
    after.find("connection").attrib.update({"from": ":j_w0", "fromLane": "0", "to": "in", "toLane": "0"})
    plan = dict(operation=dict(operation="set_lane_width", params={}), mutable_edge_ids=["in"])
    assert compare_nonmotor_access(before, after, plan)["status"] == "pass"


def test_modal_lane_request_matches_published_schema():
    import json
    from jsonschema import Draft202012Validator

    path = Path(__file__).parents[1] / "schemas/product/astra.network-edit-ledger.v1.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))

    # Select the operation contract so unrelated ledger evidence is not part of this schema check.
    def find(value):
        if isinstance(value, dict):
            if value.get("properties", {}).get("operation", {}).get("const") == "set_lane_count":
                return value
            for child in value.values():
                result = find(child)
                if result is not None:
                    return result
        elif isinstance(value, list):
            for child in value:
                result = find(child)
                if result is not None:
                    return result
        return None

    contract = find(schema)
    assert contract is not None
    Draft202012Validator(contract).validate(
        {
            "operation": "set_lane_count",
            "params": {
                "edge_id": "road",
                "num_lanes": 5,
                "vehicle_class": "passenger",
                "add_side": "right",
                "connections": [
                    {"from": "road", "fromLane": 2, "to": "out", "toLane": 1, "tl": "signal", "linkIndex": 1}
                ],
            },
        }
    )
