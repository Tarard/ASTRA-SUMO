"""Main roads without a speed tag take the urban limit inside a built-up area and nowhere else; a limit given by a word is written as a number."""
from __future__ import annotations

from pathlib import Path
import shutil

import pytest
import sumolib

from astra_sumo.core import osm_network
from astra_sumo.core.osm_network import build_osm_network
from astra_sumo.core.osm_speeds import URBAN_SPEED_KMH, speed_by_word, urban_speeds

# A road along latitude 50 in pieces of about 143 m, and 0.86 km of streets 100 m north of its first piece.
STEP = 0.002
POSITIONS = {str(i): (10 + i * STEP, 50.0) for i in range(40)} | {f"n{i}": (10 + i * STEP, 50.0009) for i in range(40)}
STREETS = {"streets": ({"highway": "residential"}, [f"n{i}" for i in range(7)])}


def test_only_an_untagged_main_road_in_a_built_up_area_changes() -> None:
    ways = STREETS | {
        "town": ({"highway": "secondary"}, ["1", "2"]),
        "link": ({"highway": "tertiary_link"}, ["2", "3"]),
        "country": ({"highway": "secondary"}, ["30", "31"]),
        "tagged": ({"highway": "secondary", "maxspeed": "30"}, ["1", "2"]),
        "one direction tagged": ({"highway": "secondary", "maxspeed:forward": "70"}, ["1", "2"]),
        "zone": ({"highway": "tertiary", "zone:maxspeed": "DE:30"}, ["1", "2"]),
        "rural by type": ({"highway": "primary", "maxspeed:type": "DE:rural"}, ["1", "2"]),
        "rural by zone": ({"highway": "secondary", "zone:traffic": "DE:rural"}, ["1", "2"]),
        "limited by sign": ({"highway": "secondary", "traffic_sign": "DE:274-70,276"}, ["1", "2"]),
        "town by zone": ({"highway": "secondary", "zone:traffic": "DE:urban"}, ["1", "2"]),
        "trunk": ({"highway": "trunk"}, ["1", "2"]),
        "street": ({"highway": "unclassified"}, ["1", "2"]),
    }
    urban, kept = urban_speeds(ways, POSITIONS)
    assert set(urban) == {"town", "link", "town by zone"} and set(kept) == {"country"}
    assert urban["town"] == pytest.approx(143, abs=2)


def test_stated_limits_are_a_witness_only_where_most_of_them_are_urban() -> None:
    def road(limit: str) -> dict:
        return {"tagged": ({"highway": "secondary", "maxspeed": limit}, [f"n{i}" for i in range(10)]),
                "open": ({"highway": "secondary"}, ["4", "5"])}

    assert set(urban_speeds(road("50"), POSITIONS)[0]) == {"open"}
    assert urban_speeds(road("70"), POSITIONS)[0] == {}


def test_a_long_way_changes_only_when_half_of_it_lies_in_the_town() -> None:
    assert "road" in urban_speeds(STREETS | {"road": ({"highway": "primary"}, [str(i) for i in range(6)])}, POSITIONS)[0]
    assert "road" in urban_speeds(STREETS | {"road": ({"highway": "primary"}, [str(i) for i in range(40)])}, POSITIONS)[1]


@pytest.mark.parametrize("tags,kmh", [
    ({"maxspeed:type": "CH:urban"}, 50), ({"maxspeed": "CH:urban"}, 50), ({"source:maxspeed": "DE:urban"}, 50), ({"zone:maxspeed": "CH:rural"}, 80),
    ({"maxspeed:type": "DE:rural"}, 100), ({"maxspeed": "DE:zone:30"}, 30), ({"zone:maxspeed": "CH:zone30"}, 30), ({"zone:maxspeed": "DE:30"}, 30),
    ({"maxspeed:type": "BE-VLG:urban"}, 50),
    # A number comes before any word, and a word without a known number says nothing.
    ({"maxspeed": "30", "maxspeed:type": "CH:urban"}, None), ({"maxspeed": "30 mph", "source:maxspeed": "GB:urban"}, None),
    ({"maxspeed:forward": "30", "maxspeed:type": "DE:urban"}, None), ({"maxspeed:type": "sign"}, None), ({"maxspeed:type": "GB:zone:20"}, None),
    ({"maxspeed": "none", "source:maxspeed": "DE:urban"}, None), ({"maxspeed:type": "NL:rural"}, None), ({}, None),
])
def test_a_limit_given_by_a_word_has_a_number(tags, kmh) -> None:
    assert speed_by_word({"highway": "tertiary", **tags}) == kmh


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
def test_the_build_writes_the_number_of_a_word_that_netconvert_does_not_know(tmp_path: Path) -> None:
    source = tmp_path / "source.osm.xml"
    source.write_text('<osm version="0.6">' + "".join(f'<node id="{i}" lat="47.38" lon="{8.5 + i * STEP}"/>' for i in range(1, 5)) + "".join(
        f'<way id="{10 * i}"><nd ref="{i}"/><nd ref="{i + 1}"/><tag k="highway" v="tertiary"/><tag k="{key}" v="{word}"/></way>'
        for i, (key, word) in enumerate([("maxspeed:type", "CH:urban"), ("maxspeed", "DE:zone:30"), ("zone:maxspeed", "CH:rural")], 1)) + "</osm>")
    report = build_osm_network(output_dir=tmp_path / "build", bbox="8.4,47.3,8.6,47.5", source_osm_path=source, allowed_highways=["tertiary"])
    net = sumolib.net.readNet(report["net_file"])
    assert {name: round(net.getEdge(name).getSpeed() * 3.6) for name in ("10", "-20", "30")} == {"10": 50, "-20": 30, "30": 80}
    assert report["filter_stats"]["speeds_by_word"]["ways"] == {"10": 50, "20": 30, "30": 80}


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
def test_the_build_states_the_urban_speed_in_its_own_copy(tmp_path: Path, monkeypatch) -> None:
    ways = STREETS | {"town": ({"highway": "secondary"}, ["1", "2"]), "zone": ({"highway": "secondary", "maxspeed": "30"}, ["2", "3"])}
    ids = {name: str(100 + i) for i, name in enumerate(ways)}
    nodes = {name: str(i + 1) for i, name in enumerate(POSITIONS)}
    source = tmp_path / "source.osm.xml"
    source.write_text('<osm version="0.6">' + "".join(
        f'<node id="{nodes[name]}" lat="{lat}" lon="{lon}"/>' for name, (lon, lat) in POSITIONS.items()) + "".join(
        f'<way id="{ids[name]}">' + "".join(f'<nd ref="{nodes[node]}"/>' for node in refs)
        + "".join(f'<tag k="{key}" v="{value}"/>' for key, value in tags.items()) + "</way>"
        for name, (tags, refs) in ways.items()) + "</osm>")
    before = source.read_bytes()

    def speeds(name: str) -> tuple[dict[str, float], dict]:
        report = build_osm_network(output_dir=tmp_path / name, bbox="9.9,49.9,10.2,50.1", source_osm_path=source,
                                   allowed_highways=["secondary", "residential"])
        assert report["status"] in {"pass", "review_required"}, report
        net = sumolib.net.readNet(report["net_file"])
        return {edge.getID().lstrip("-").split("#")[0]: round(edge.getSpeed() * 3.6) for edge in net.getEdges()}, report["filter_stats"]["urban_speeds"]

    built, report = speeds("on")
    assert (built[ids["town"]], built[ids["zone"]]) == (URBAN_SPEED_KMH, 30)
    assert (report["status"], report["ways"], report["ways_left_at_the_speed_of_their_class"]) == ("measured", [ids["town"]], 0)
    monkeypatch.setattr(osm_network, "_STATE_URBAN_SPEEDS", False)
    assert speeds("off")[0][ids["town"]] == 100
    assert source.read_bytes() == before
