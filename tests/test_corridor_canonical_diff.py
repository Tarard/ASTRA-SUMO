from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from astra_sumo.corridor.canonicalizer import canonicalize_raw_network
from astra_sumo.corridor.enums import TrafficSide
from astra_sumo.corridor.netxml import parse_net_xml


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def test_incident_index_retains_roles_and_order_with_one_edge_scan(monkeypatch):
    from astra_sumo.corridor.canonicalizer import _incident_external_edges_by_junction
    from astra_sumo.corridor.netxml import RawEdge
    root = ET.fromstring(_network_xml())
    ET.SubElement(root, "edge", id="loop", **{"from": "j", "to": "j"})
    ET.SubElement(root, "edge", id="crossing-without-colon", function="crossing", **{"from": "j", "to": "b"})
    network = parse_net_xml(root)
    expected = {node: sorted(
        [(edge, role) for edge in network.edges.values() if edge.external
         for endpoint, role in ((edge.to_junction, "incoming"), (edge.from_junction, "outgoing")) if endpoint == node],
        key=lambda item: (item[0].edge_id, item[1])) for node in network.junctions}
    reads, original = [], RawEdge.external.fget
    def external(edge):
        reads.append(edge.edge_id)
        return original(edge)
    monkeypatch.setattr(RawEdge, "external", property(external))
    index = _incident_external_edges_by_junction(network)
    assert {node: index.get(node, []) for node in network.junctions} == expected
    assert len(reads) == len(network.edges)


def _network_xml(
    *,
    internal_edge_id: str = ":j_0",
    internal_lane_id: str = ":j_0_0",
    tls_id: str = "tls0",
    reverse_connections: bool = False,
    incoming_near_x: float = -1.0,
) -> str:
    direct = (
        f'<connection from="in" to="out" fromLane="0" toLane="0" '
        f'via="{internal_lane_id}" dir="s" state="O" tl="{tls_id}" linkIndex="0"/>'
    )
    internal = (
        f'<connection from="{internal_edge_id}" to="out" '
        'fromLane="0" toLane="0" dir="s" state="M"/>'
    )
    connections = internal + direct if reverse_connections else direct + internal
    return f"""<net>
  <edge id="in" from="a" to="j" type="highway.primary" priority="3">
    <lane id="in_0" index="0" speed="13.9" length="100" width="3.2" allow="passenger"
          shape="-100,0 -50,0 {incoming_near_x},0"/>
    <param key="origId" value="osm-way-1"/>
  </edge>
  <edge id="out" from="j" to="b" type="highway.primary" priority="3">
    <lane id="out_0" index="0" speed="13.9" length="100" width="3.2" allow="passenger"
          shape="1,0 50,0 100,0"/>
    <param key="origId" value="osm-way-2"/>
  </edge>
  <edge id="{internal_edge_id}" function="internal">
    <lane id="{internal_lane_id}" index="0" speed="13.9" length="2" width="3.2"
          shape="-1,0 1,0"/>
  </edge>
  <junction id="a" type="dead_end" x="-100" y="0" incLanes="" intLanes=""/>
  <junction id="j" type="traffic_light" x="0" y="0"
            incLanes="in_0" intLanes="{internal_lane_id}">
    <request index="0" response="0" foes="0" cont="0"/>
  </junction>
  <junction id="b" type="dead_end" x="100" y="0" incLanes="out_0" intLanes=""/>
  {connections}
  <tlLogic id="{tls_id}" type="static" programID="0" offset="0">
    <phase duration="30" state="G"/>
    <phase duration="4" state="y"/>
    <phase duration="2" state="r"/>
  </tlLogic>
</net>"""


def _snapshot(xml: str):
    return canonicalize_raw_network(
        parse_net_xml(ET.fromstring(xml)),
        traffic_side=TrafficSide.RIGHT,
    )


def _semantic_index(snapshot) -> dict[tuple[str, str], str]:
    return {
        (entity.kind, entity.stable_entity_id): entity.semantic_signature
        for entity in snapshot.entities
    }


def test_canonical_snapshot_declares_independent_safety_coverage() -> None:
    snapshot = _snapshot(_network_xml())
    coverage = next(
        entity for entity in snapshot.entities if entity.kind == "safety_coverage"
    )

    assert coverage.payload["canonical_movement_count"] == 1
    assert coverage.payload["controlled_connection_count"] == 1
    assert coverage.payload["unsupported_controlled_connection_count"] == 0
    assert coverage.payload["movement_mode_class_counts"] == {"road-motorized": 1}


def test_canonicalization_fails_closed_without_traffic_side() -> None:
    network = parse_net_xml(ET.fromstring(_network_xml()))

    with pytest.raises(ValueError, match="traffic side"):
        canonicalize_raw_network(network, traffic_side=TrafficSide.UNKNOWN)


def test_canonicalization_blocks_traffic_side_that_contradicts_network() -> None:
    left_hand_xml = _network_xml().replace("<net>", '<net lefthand="true">', 1)
    network = parse_net_xml(ET.fromstring(left_hand_xml))

    snapshot = canonicalize_raw_network(network, traffic_side=TrafficSide.LEFT)
    assert snapshot.traffic_side is TrafficSide.LEFT
    with pytest.raises(ValueError, match="contradicts"):
        canonicalize_raw_network(network, traffic_side=TrafficSide.RIGHT)
