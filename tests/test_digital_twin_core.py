from __future__ import annotations

import json
from pathlib import Path
from urllib.request import Request

import pytest

from astra_sumo.core.digital_twin import (
    parse_mapem,
)
from astra_sumo.core.hamburg.hamburg_official import (
    SensorThingsClient,
    parse_hamburg_count_streams,
)


def test_parse_mapem_preserves_lane_connection_and_signal_group(tmp_path: Path) -> None:
    map_file = tmp_path / "map.xml"
    map_file.write_text(
        """<MAPEM><map><intersections><IntersectionGeometry>
        <id><region>3</region><id>228</id></id>
        <refPoint><lat>535444634</lat><long>99833706</long></refPoint>
        <laneSet><GenericLane><laneID>1</laneID><ingressApproach>4</ingressApproach>
        <laneAttributes><laneType><vehicle>00000000</vehicle></laneType></laneAttributes>
        <nodeList><nodes>
          <NodeXY><delta><node-XY5><x>-7000</x><y>-3000</y></node-XY5></delta></NodeXY>
          <NodeXY><delta><node-XY2><x>-1000</x><y>0</y></node-XY2></delta></NodeXY>
        </nodes></nodeList>
        <connectsTo><Connection><connectingLane><lane>8</lane><maneuver>100000000000</maneuver></connectingLane>
        <signalGroup>3</signalGroup><connectionID>1</connectionID></Connection></connectsTo>
        </GenericLane></laneSet></IntersectionGeometry></intersections></map></MAPEM>""",
        encoding="utf-8",
    )

    lanes, connections = parse_mapem(map_file)

    assert lanes[0].node_id == "228"
    assert lanes[0].points_m == ((-70.0, -30.0), (-80.0, -30.0))
    assert lanes[0].is_vehicle and lanes[0].is_ingress
    assert connections[0].connection_id == "1"
    assert connections[0].ingress_lane_id == "1"
    assert connections[0].egress_lane_id == "8"
    assert connections[0].signal_group == "3"


def test_parse_mapem_uses_hamburg_asset_name_when_intersection_id_is_zero(tmp_path: Path) -> None:
    map_file = tmp_path / "hamburg_map.xml"
    map_file.write_text(
        r"""<MAPEM><map><intersections><IntersectionGeometry>
        <name>MAP_ITS_00\5\12.1</name>
        <id><region>0</region><id>0</id></id>
        <refPoint><lat>535588590</lat><long>100258340</long></refPoint>
        <laneSet><GenericLane><laneID>1</laneID><ingressApproach>2</ingressApproach>
        <laneAttributes><laneType><vehicle>00000000</vehicle></laneType></laneAttributes>
        <nodeList><nodes><NodeXY><delta><node-XY5><x>0</x><y>0</y></node-XY5></delta></NodeXY>
        <NodeXY><delta><node-XY5><x>100</x><y>0</y></node-XY5></delta></NodeXY></nodes></nodeList>
        </GenericLane></laneSet></IntersectionGeometry></intersections></map></MAPEM>""",
        encoding="utf-8",
    )

    lanes, _ = parse_mapem(map_file)

    assert lanes[0].node_id == "5"


@pytest.mark.parametrize("vehicle_bits,expected_classes,expected_status", [
    ("10010000", ["bus"], "restricted"),
    ("00001000", ["taxi"], "restricted"),
    ("00000000", None, "unrestricted"),
    ("00000100", None, "review_required"),
    ("00100000", None, "review_required"),
])
def test_mapem_vehicle_restrictions_are_not_lost(tmp_path, vehicle_bits, expected_classes, expected_status):
    source = tmp_path / "map.xml"
    source.write_text('<MAPEM><IntersectionGeometry><id><id>1862</id></id><refPoint><lat>534510000</lat><long>99720000</long></refPoint><laneSet><GenericLane><laneID>26</laneID><ingressApproach>5</ingressApproach><laneAttributes><directionalUse>10</directionalUse><sharedWith>0000100000</sharedWith><laneType><vehicle>' + vehicle_bits + '</vehicle></laneType></laneAttributes></GenericLane></laneSet></IntersectionGeometry></MAPEM>', encoding="utf-8")
    lanes, _ = parse_mapem(source)
    lane = lanes[0]
    assert lane.vehicle_attribute_bits == vehicle_bits
    assert lane.shared_with_bits == "0000100000"
    assert lane.permission_metadata["shared_with_flags"] == ["busVehicleTraffic"]
    assert lane.permission_metadata["allowed_vehicle_classes"] == expected_classes
    assert lane.permission_metadata["permission_status"] == expected_status
    assert lane.permission_metadata["revocable"] == vehicle_bits.startswith("1")
    if expected_classes == ["bus"]:
        assert lane.permission_metadata["vehicle_attribute_flags"] == ["isVehicleRevocableLane", "restrictedToBusUse"]


def test_mapem_rejects_malformed_vehicle_bitstring(tmp_path):
    source = tmp_path / "map.xml"
    source.write_text('<MAPEM><IntersectionGeometry><id><id>7</id></id><refPoint><lat>0</lat><long>0</long></refPoint><laneSet><GenericLane><laneID>1</laneID><laneAttributes><laneType><vehicle>1001x000</vehicle></laneType></laneAttributes></GenericLane></laneSet></IntersectionGeometry></MAPEM>')
    with pytest.raises(ValueError, match="bit string"):
        parse_mapem(source)


def test_sensorthings_client_follows_only_server_pagination() -> None:
    pages = {
        "https://iot.example/v1.1/Things?%24top=1": {
            "value": [{"@iot.id": 1}],
            "@iot.nextLink": "https://iot.example/v1.1/Things?$skip=1",
        },
        "https://iot.example/v1.1/Things?$skip=1": {"value": [{"@iot.id": 2}]},
    }
    seen: list[str] = []

    def transport(request: Request, _timeout: float) -> bytes:
        seen.append(request.full_url)
        return json.dumps(pages[request.full_url]).encode("utf-8")

    client = SensorThingsClient("https://iot.example/v1.1/", transport=transport)
    values, raw_pages, urls = client.collection("Things", params={"$top": 1})

    assert [value["@iot.id"] for value in values] == [1, 2]
    assert len(raw_pages) == 2
    assert urls == seen


def test_count_stream_parser_uses_official_thing_location_and_fields() -> None:
    streams = parse_hamburg_count_streams(
        [
            {
                "@iot.id": 33056,
                "properties": {"knotenName": "0228", "assetID": "Z.10", "fahrspur": "Geradeaus"},
                "Thing": {
                    "@iot.id": 15154,
                    "properties": {"richtung": "Richtung 1", "operationStart": "2026-02-28T23:00:00Z"},
                    "Locations": [
                        {
                            "location": {
                                "type": "Feature",
                                "geometry": {"type": "Point", "coordinates": [9.982568439, 53.544474622]},
                            }
                        }
                    ],
                },
            }
        ]
    )
    assert streams[0].stream_id == 33056
    assert streams[0].node_id == "0228"
    assert streams[0].asset_id == "Z.10"
    assert streams[0].longitude == 9.982568439


def test_count_station_parser_uses_composition_node_and_thing_asset() -> None:
    streams = parse_hamburg_count_streams(
        [
            {
                "@iot.id": 27143,
                "properties": {
                    "assetID": "0408",
                    "layerName": "Anzahl_Kfz_Zaehlstelle_15-Min",
                    "direction": 2,
                    "knotenarm": 7,
                    "zusammensetzung": "2394-Z.9,2394-Z.8,2394-Z.4",
                },
                "Thing": {
                    "@iot.id": 12614,
                    "properties": {"assetID": "0408972", "richtung": "Richtung 2"},
                    "Locations": [
                        {
                            "location": {
                                "type": "Feature",
                                "geometry": {"type": "Point", "coordinates": [9.997405, 53.543923]},
                            }
                        }
                    ],
                },
            }
        ]
    )

    assert streams[0].node_id == "2394"
    assert streams[0].asset_id == "0408972"
    assert streams[0].direction_code == "2"
    assert streams[0].station_arm == "7"
    assert streams[0].composition == ("2394-Z.9", "2394-Z.8", "2394-Z.4")


def test_count_station_parser_rejects_cross_node_composition() -> None:
    with pytest.raises(ValueError, match="spans multiple official nodes"):
        parse_hamburg_count_streams(
            [
                {
                    "@iot.id": 1,
                    "properties": {
                        "direction": 1,
                        "knotenarm": 7,
                        "zusammensetzung": "2394-Z.1,2403-Z.2",
                    },
                    "Thing": {
                        "properties": {"assetID": "station"},
                        "Locations": [
                            {
                                "location": {
                                    "type": "Feature",
                                    "geometry": {"type": "Point", "coordinates": [9.99, 53.54]},
                                }
                            }
                        ],
                    },
                }
            ]
        )


def _station_value(stream_id: int, composition: str) -> dict[str, object]:
    return {
        "@iot.id": stream_id,
        "properties": {
            "layerName": "Anzahl_Kfz_Zaehlstelle_15-Min",
            "direction": 1,
            "knotenarm": 7,
            "zusammensetzung": composition,
        },
        "Thing": {
            "@iot.id": stream_id + 100,
            "properties": {"assetID": f"station-{stream_id}", "richtung": "Richtung 1"},
            "Locations": [
                {
                    "location": {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [9.99, 53.54]},
                    }
                }
            ],
        },
    }


def test_count_station_parser_accepts_official_suffix_field_ids() -> None:
    streams = parse_hamburg_count_streams([_station_value(1, "2394-Z.1_1,2394-Z.1_2")])

    assert streams[0].composition == ("2394-Z.1_1", "2394-Z.1_2")
