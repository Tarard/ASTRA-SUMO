from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.corridor_edit_ledger import validate_edit_ledger, _is_structurally_protected_edge, propose_corridor_edits
from astra_sumo.core.network_edit_operations import validate_scoped_operation


def _fixture(tmp_path: Path):
    osm = tmp_path / "input.osm.xml"
    osm.write_text('''<osm version="0.6">
<node id="1" lon="9" lat="52"/><node id="2" lon="9.001" lat="52"/>
<node id="3" lon="9.001" lat="52.001"/><node id="4" lon="9" lat="52.001"/>
<node id="5" lon="9.0003" lat="52.0003"/><node id="6" lon="9.0007" lat="52.0007"/>
<way id="100"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="1"/>
<tag k="building" v="parking"/><tag k="name" v="Test Garage"/></way>
<way id="200"><nd ref="5"/><nd ref="6"/><tag k="highway" v="service"/>
<tag k="tunnel" v="building_passage"/></way></osm>''', encoding="utf-8")
    network = tmp_path / "input.net.xml"
    network.write_text('''<net><location netOffset="0,0" projParameter="EPSG:32632"/>
<edge id="entry" from="A" to="I"><lane id="entry_0" index="0" shape="500000,5761060 500020,5761080"/></edge>
<edge id="inside" from="I" to="J"><lane id="inside_0" index="0" shape="500020,5761080 500050,5761120">
<param key="origId" value="200"/></lane><param key="tunnel" value="building_passage"/></edge>
<edge id="exit" from="J" to="B"><lane id="exit_0" index="0" shape="500050,5761120 500070,5761140"/></edge>
<edge id=":I_0" function="internal"><lane id=":I_0_0" index="0" shape="500020,5761080 500021,5761081"/></edge>
<edge id=":J_0" function="internal"><lane id=":J_0_0" index="0" shape="500049,5761119 500050,5761120"/></edge>
<junction id="I" x="500020" y="5761080" shape="500018,5761078 500022,5761078 500022,5761082"/>
<junction id="J" x="500050" y="5761120"/>
<connection from="entry" to="inside" fromLane="0" toLane="0" via=":I_0_0" dir="s"/>
<connection from=":I_0" to="inside" fromLane="0" toLane="0"/>
<connection from="inside" to="exit" fromLane="0" toLane="0" via=":J_0_0" dir="s"/>
<connection from=":J_0" to="exit" fromLane="0" toLane="0"/>
</net>''', encoding="utf-8")
    return network, osm


def _runtime(element):
    return (element.tag, sorted(element.attrib.items()), [_runtime(child) for child in element
            if not (child.tag == "param" and child.get("key", "").startswith("astra.parking."))])


def test_duplicate_parking_aisles_are_not_automatic_deletion_candidates(tmp_path: Path) -> None:
    path = tmp_path / "parking.net.xml"
    path.write_text('''<net><edge id="a" from="x" to="y"><param key="service" value="parking_aisle"/>
<lane id="a_0" shape="0,0 10,0"/></edge><edge id="b" from="x" to="y">
<param key="service" value="parking_aisle"/><lane id="b_0" shape="0,0 10,0"/></edge></net>''', encoding="utf-8")
    assert propose_corridor_edits(path, include_micro_merges=False) == []


def test_junction_join_cannot_absorb_a_parking_interior(tmp_path: Path) -> None:
    network, _osm = _fixture(tmp_path)
    operation = {"operation": "join_junctions", "target_ids": [],
                 "params": {"node_ids": ["I", "J"], "join_id": "joined"}}
    errors = validate_scoped_operation(operation, ET.parse(network).getroot())
    assert errors and "parking access" in str(errors)


@pytest.mark.parametrize("params", ['<param key="tunnel" value="building_passage"/>',
    '<param key="service" value="parking_aisle"/>', '<param key="astra.parking.facility" value="parking-1"/>'])
def test_generic_deletion_cannot_remove_a_protected_facility(params: str) -> None:
    root = ET.fromstring(f'<net><edge id="road" from="a" to="b">{params}<lane id="road_0"/></edge></net>')
    assert _is_structurally_protected_edge(root.find("edge"))
    operation = {"id": "delete", "operation": "delete_edge", "status": "accepted", "target_ids": ["road"],
                 "evidence": ["old review"], "rationale": "old deletion", "rollback": {"action": "restore"}}
    result = validate_edit_ledger({"operations": [operation]}, root=root)
    assert result["status"] == "fail"
    assert any(row["code"] == "protected_target_requires_explicit_review" for row in result["errors"])
