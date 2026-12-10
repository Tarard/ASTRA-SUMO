import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core import source_movement_support as support
from astra_sumo.core.candidate_contracts import file_sha256


def test_motor_path_permissions_use_native_aliases_and_allow_precedence():
    assert support._modes(ET.Element("lane", allow="public_transport", disallow="all")) == {"bus"}
    assert support._modes(ET.Element("connection", allow="bus", disallow="bus")) == {"bus"}


def _edge(root, edge_id, source=None, target=None, lanes=1, allow="delivery"):
    attrs = {"id": edge_id}
    attrs.update({"from": source, "to": target} if source else {"function": "internal"})
    edge = ET.SubElement(root, "edge", attrs)
    for index in range(lanes):
        ET.SubElement(edge, "lane", id=f"{edge_id}_{index}", index=str(index), allow=allow)


def _connection(root, source, target, source_lane=0, target_lane=0, via=None):
    attrs = {"from": source, "to": target, "fromLane": str(source_lane), "toLane": str(target_lane)}
    if via:
        attrs["via"] = via
    ET.SubElement(root, "connection", attrs)


def _networks():
    original, candidate = ET.Element("net"), ET.Element("net")
    for root, owner in ((original, "b"), (candidate, "joined")):
        _edge(root, "in", "entry", "a" if root is original else owner)
        _edge(root, "out", owner, "exit", lanes=3)
        _edge(root, "new_branch", owner, "other_exit")
    _edge(original, "middle", "a", "b")
    _edge(original, ":a_0")
    _edge(original, ":b_0")
    _connection(original, "in", "middle", via=":a_0_0")
    _connection(original, ":a_0", "middle")
    _connection(original, "middle", "out", via=":b_0_0")
    _connection(original, ":b_0", "out")
    # A route through a junction outside the collapsed area is not support.
    _edge(original, "escape", "a", "outside")
    _edge(original, "return", "outside", "b")
    _connection(original, "in", "escape")
    _connection(original, "escape", "return")
    _connection(original, "return", "out", target_lane=1)
    for index, (target, lane) in enumerate((("out", 0), ("out", 1), ("out", 2), ("new_branch", 0))):
        via = f":joined_{index}"
        _edge(candidate, via)
        _connection(candidate, "in", target, target_lane=lane, via=via + "_0")
        _connection(candidate, via, target, target_lane=lane)
    return original, candidate


def _lane_change_network():
    root = ET.Element("net")
    _edge(root, "in", "entry", "a")
    _edge(root, "middle", "a", "b", lanes=2)
    _edge(root, "out", "b", "exit")
    for edge in root.findall("edge"):
        for lane in edge.findall("lane"):
            lane.set("length", "40")
            lane.set("shape", f"0,{lane.get('index')} 40,{lane.get('index')}")
    _connection(root, "in", "middle", target_lane=1)
    _connection(root, "middle", "out")
    return root


def test_static_interior_lane_change_is_only_a_proposal_until_a_source_run_proves_it():
    root = _lane_change_network()
    index = support._index(root)
    assert not support._source_paths(index, "in_0", "out_0", {"a", "b"}, {"delivery"})
    proposal = support._source_lane_change_path(index, "in_0", "out_0", {"a", "b"}, "delivery")
    assert proposal["lane_ids"] == ["in_0", "middle_1", "middle_0", "out_0"]
    assert proposal["lane_changes"][0]["permission_attribute"] == "changeRight"


@pytest.mark.parametrize("fault", ["outside", "forbidden", "different_mode", "reverse_lane"])
def test_static_lane_change_proposal_requires_interior_same_direction_and_permissions(fault):
    root = _lane_change_network()
    edge = root.find("edge[@id='middle']")
    if fault == "outside":
        edge.set("from", "outside")
    elif fault == "forbidden":
        edge.find("lane[@id='middle_1']").set("changeRight", "bus")
    elif fault == "different_mode":
        edge.find("lane[@id='middle_0']").set("allow", "bus")
    else:
        edge.find("lane[@id='middle_0']").set("shape", "40,0 0,0")
    assert support._source_lane_change_path(support._index(root), "in_0", "out_0", {"a", "b"}, "delivery") is None


def _observed_internal_run(tmp_path, fault=None):
    root = _lane_change_network()
    ET.SubElement(root.find("edge[@id='in']"), "lane", id="in_1", index="1", allow="delivery", length="40", shape="0,1 40,1")
    root.remove(root.find("connection[@from='in']"))
    _edge(root, ":a_0", lanes=3)
    _edge(root, ":a_1", lanes=2)
    for edge in root.findall("edge"):
        if edge.get("function") == "internal":
            for lane in edge.findall("lane"):
                lane.set("shape", f"0,{lane.get('index')} 10,{lane.get('index')}")
                lane.set("length", "10")
    _connection(root, "in", "middle", target_lane=1, via=":a_0_1")
    _connection(root, "in", "middle", source_lane=1, via=":a_0_0")
    _connection(root, "in", "middle", via=":a_1_1")
    _connection(root, "in", "middle", source_lane=1, via=":a_1_0")
    _connection(root, ":a_0", "middle", source_lane=1, target_lane=1)
    _connection(root, ":a_0", "middle")
    event = {"id": "probe", "type": "permitted", "time": "3", "from": ":a_0_1", "to": ":a_0_0", "dir": "-1", "reason": "strategic|urgent"}
    members = ["a", "b"]
    if fault == "outside":
        members = ["b"]
    elif fault == "different_internal_turn":
        event["to"] = ":a_1_0"
    elif fault == "nonadjacent":
        event.update({"from": ":a_0_2", "to": ":a_0_0"})
    elif fault == "different_mode":
        root.find("edge[@id=':a_0']/lane[@id=':a_0_0']").set("allow", "bus")
    elif fault == "forbidden":
        root.find("edge[@id=':a_0']/lane[@id=':a_0_1']").set("changeRight", "bus")
    elif fault == "reverse_lane":
        root.find("edge[@id=':a_0']/lane[@id=':a_0_0']").set("shape", "10,0 0,0")
    elif fault == "forced":
        event["reason"] = "traci|urgent"
    elif fault == "wrong_event_time":
        event["time"] = "20"
    elif fault == "event_not_on_route":
        event.update({"from": ":a_1_1", "to": ":a_1_0"})
    elif fault == "wrong_event_type":
        event["type"] = "other"
    elif fault == "same_predecessor":
        root.find("connection[@via=':a_0_0']").set("fromLane", "0")
    elif fault == "unequal_internal_lengths":
        root.find("edge[@id=':a_0']/lane[@id=':a_0_0']").set("length", "9")
    elif fault == "wrong_event_direction":
        event["dir"] = "1"
    routes = ET.fromstring('<routes><vType id="permitted" vClass="delivery"/><vehicle id="probe" type="permitted" depart="0" departLane="0" arrivalLane="0"><route edges="in middle out"/></vehicle></routes>')
    changes = ET.Element("lanechanges")
    ET.SubElement(changes, "change", event)
    fcd = ET.Element("fcd-export")
    for time, lane in [(0, "in_0"), (2, ":a_0_1"), (3, ":a_0_0"), (4, "middle_0"), (8, "out_0")]:
        ET.SubElement(ET.SubElement(fcd, "timestep", time=str(time)), "vehicle", id="probe", lane=lane)
    summary = ET.fromstring('<summary><step arrived="1" collisions="0" teleports="0" running="0" waiting="0" discarded="0"/></summary>')
    tripinfo = ET.fromstring('<tripinfos><tripinfo id="probe" depart="0" arrival="10" vaporized=""/></tripinfos>')
    vehroute = ET.fromstring('<routes><vehicle id="probe" depart="0" arrival="10"><route edges="in :a_0 middle out" exitTimes="2 4 8 10"/></vehicle></routes>')
    if fault == "unfinished":
        summary[0].set("arrived", "0")
        summary[0].set("running", "1")
        tripinfo.clear()
    elif fault == "vaporized":
        tripinfo[0].set("vaporized", "true")
    elif fault == "wrong_vehicle":
        vehroute[0].set("id", "other")
    elif fault == "terminal_time_mismatch":
        tripinfo[0].set("arrival", "11")
    elif fault == "after_horizon":
        tripinfo[0].set("arrival", "61")
        vehroute[0].set("arrival", "61")
    elif fault == "replaced_route":
        vehroute[0][0].set("replacedOnEdge", "middle")
    evidence = {"start_lane": "in_0", "target_lane": "out_0", "source_node_ids": members, "end_time_s": 60}
    record = {"vehicle_class": "delivery", "command": {"returncode": 0}, "artifacts": {}}
    for name, xml in (("routes", routes), ("lanechanges", changes), ("fcd", fcd), ("summary", summary), ("tripinfo", tripinfo), ("vehroute", vehroute)):
        path = tmp_path / f"{name}.xml"
        ET.ElementTree(xml).write(path, encoding="utf-8")
        record["artifacts"][name] = {"path": str(path), "sha256": file_sha256(path)}
    return support._index(root), evidence, record


def test_internal_sibling_lanes_from_one_predecessor_are_not_lane_change_support(tmp_path):
    index, _, _ = _observed_internal_run(tmp_path, "same_predecessor")
    assert support._interior_lane_change(index, ":a_0_1", ":a_0_0", {"a", "b"}, "delivery", observed=True) is None
