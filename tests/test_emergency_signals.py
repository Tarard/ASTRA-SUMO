"""Map signals tagged traffic_signals=emergency, on small made-up maps built by netconvert."""

from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.osm_network import _netconvert_profile_options, build_osm_network

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

# A main road from west (1) to east (4) with side arms at 2 and, 210 m on, at 3. About 14 m of road for 0.0002 degrees of longitude.
PLACES = {"1": (51.0, 13.700), "2": (51.0, 13.703), "3": (51.0, 13.706), "4": (51.0, 13.709), "5": (50.998, 13.703),
          "6": (50.998, 13.706), "7": (51.002, 13.706), "8": (51.0, 13.7032)}
WAYS = {"10": ("primary", ("1", "2", "8", "3", "4")), "20": ("residential", ("2", "5")), "30": ("secondary", ("6", "3", "7"))}


def _build(tmp_path: Path, name: str, signals: dict[str, dict[str, str]], places=PLACES, ways=WAYS, one_way=(), **options) -> dict:
    """Build the map with these signal nodes, each with the tags given beside highway=traffic_signals."""
    root = ET.Element("osm", version="0.6")
    for node_id, (lat, lon) in places.items():
        node = ET.SubElement(root, "node", id=node_id, lat=str(lat), lon=str(lon))
        if node_id in signals:
            for key, value in {"highway": "traffic_signals", **signals[node_id]}.items():
                ET.SubElement(node, "tag", k=key, v=value)
    for way_id, (highway, nodes) in ways.items():
        way = ET.SubElement(root, "way", id=way_id)
        for node_id in nodes:
            ET.SubElement(way, "nd", ref=node_id)
        ET.SubElement(way, "tag", k="highway", v=highway)
        if way_id in one_way:
            ET.SubElement(way, "tag", k="oneway", v="yes")
    source = tmp_path / f"{name}.osm.xml"
    ET.ElementTree(root).write(source)
    before = source.read_bytes()
    report = build_osm_network(**{"bbox": "13.6,50.9,13.9,51.1", "output_dir": tmp_path / name, "prefix": "demo",
                                  "source_osm_path": source, "allowed_highways": {"primary", "secondary", "residential"},
                                  "netconvert_profile": "multimodal", **options})
    assert source.read_bytes() == before
    assert report["status"] in {"pass", "review_required"}, report
    return report


def _net(report: dict) -> ET.Element:
    return ET.parse(report["net_file"]).getroot()


def _lights(report: dict) -> set[str]:
    return {node.get("id") for node in _net(report).iter("junction") if node.get("type", "").startswith("traffic_light")}


def _car_links(report: dict) -> set[tuple[str | None, str | None]]:
    root = _net(report)
    cars = {lane.get("id") for lane in root.iter("lane") if "passenger" not in lane.get("disallow", "")
            and ("allow" not in lane.attrib or "passenger" in lane.get("allow", ""))}
    return {(row.get("from"), row.get("to")) for row in root.iter("connection") if not row.get("from").startswith(":")
            and f"{row.get('from')}_{row.get('fromLane')}" in cars and f"{row.get('to')}_{row.get('toLane')}" in cars}


def _content(path: str) -> list[str]:
    """A net without the comment that holds the date and the command, and without the map tags it repeats."""
    lines = Path(path).read_text(encoding="utf-8").partition("-->")[2].splitlines()
    return [line for line in lines if not line.lstrip().startswith("<param ")]


def _rows(report: dict) -> list[dict]:
    return report["filter_stats"]["emergency_signals"]["nodes"]


def test_an_emergency_signal_alone_at_a_side_road_gets_no_light(tmp_path: Path) -> None:
    ordinary = _build(tmp_path, "ordinary", {"2": {}, "3": {}})
    report = _build(tmp_path, "emergency", {"2": {"traffic_signals": "emergency"}, "3": {}})
    unsignalled = _build(tmp_path, "unsignalled", {"3": {}})
    assert _lights(ordinary) == {"2", "3"} and _lights(report) == {"3"}
    assert _car_links(report) == _car_links(ordinary)
    # As if the map had no signal there: the side road gives way.
    assert _content(report["net_file"]) == _content(unsignalled["net_file"])
    states = {(row.get("from"), row.get("state")) for row in _net(report).iter("connection") if row.get("from") == "-20"
              and not row.get("to").startswith(":")}
    assert states == {("-20", "m")}
    entry = report["filter_stats"]["emergency_signals"]
    assert (entry["status"], entry["node_count"], entry["no_light_count"], entry["light_kept_count"]) == ("measured", 1, 1, 0)
    assert entry["nodes"] == [{"node": "2", "result": "no light", "reason": "emergency_signal_alone"}]


def test_an_emergency_signal_between_two_junctions_leaves_the_road_whole(tmp_path: Path) -> None:
    report = _build(tmp_path, "emergency", {"8": {"traffic_signals": "emergency"}})
    assert not _lights(report)
    assert "8" not in {node.get("id") for node in _net(report).iter("junction")}


def test_an_emergency_signal_beside_an_ordinary_one_keeps_its_light(tmp_path: Path) -> None:
    ordinary = _build(tmp_path, "ordinary", {"2": {}, "8": {}})
    report = _build(tmp_path, "emergency", {"2": {}, "8": {"traffic_signals": "emergency"}})
    assert _content(report["net_file"]) == _content(ordinary["net_file"])
    assert _lights(report)
    assert _rows(report) == [{"node": "8", "result": "light kept", "reason": "another_signal_at_the_junction", "other_signals": ["2"]}]


def test_two_emergency_signals_at_one_junction_are_no_ordinary_light(tmp_path: Path) -> None:
    report = _build(tmp_path, "emergency", {node: {"traffic_signals": "emergency"} for node in ("2", "8")})
    assert not _lights(report)
    assert [row["result"] for row in _rows(report)] == ["no light", "no light"]


def test_three_emergency_signals_where_a_station_exit_meets_a_dual_carriageway(tmp_path: Path) -> None:
    places = {"1": (51.0, 13.700), "2": (51.0, 13.703), "3": (51.0, 13.706), "4": (51.00012, 13.706), "5": (51.00012, 13.703),
              "6": (51.00012, 13.700), "7": (51.0003, 13.703), "8": (51.002, 13.703)}
    ways = {"10": ("primary", ("1", "2", "3")), "11": ("primary", ("4", "5", "6")), "20": ("residential", ("2", "5", "7", "8"))}
    maps = {"places": places, "ways": ways, "one_way": ("10", "11")}
    ordinary = _build(tmp_path, "ordinary", {node: {} for node in ("2", "5", "7")}, **maps)
    report = _build(tmp_path, "emergency", {node: {"traffic_signals": "emergency"} for node in ("2", "5", "7")}, **maps)
    unsignalled = _build(tmp_path, "unsignalled", {}, **maps)
    assert _lights(ordinary) and not _lights(report)
    assert _content(report["net_file"]) == _content(unsignalled["net_file"])
    assert [(row["node"], row["result"]) for row in _rows(report)] == [(node, "no light") for node in ("2", "5", "7")]


def test_netconvert_does_not_guess_signals_where_the_rule_works() -> None:
    # A guessed light would come back at a big junction. Only the profile without signal groups guesses.
    assert not [option for option in _netconvert_profile_options("multimodal") if option.startswith("--tls.guess")]


@pytest.mark.parametrize(("tags", "reason"), [
    ({"traffic_signals": "emergency;signal"}, "another_value_beside_emergency"),
    ({"traffic_signals": "emergency", "crossing": "traffic_signals"}, "also_a_signalled_crossing"),
])
def test_a_signal_that_is_more_than_an_emergency_light_stays(tmp_path: Path, tags: dict[str, str], reason: str) -> None:
    report = _build(tmp_path, "emergency", {"2": tags})
    assert _lights(report) == {"2"}
    assert _rows(report) == [{"node": "2", "result": "light kept", "reason": reason}]


def test_a_build_that_groups_no_signals_keeps_the_light_and_says_so(tmp_path: Path) -> None:
    report = _build(tmp_path, "vehicle", {"2": {"traffic_signals": "emergency"}}, netconvert_profile="vehicle_core")
    assert _lights(report) == {"2"}
    assert _rows(report) == [{"node": "2", "result": "light kept", "reason": "signal_groups_not_known"}]


def test_a_map_without_such_a_signal_is_not_touched(tmp_path: Path, monkeypatch) -> None:
    from astra_sumo.core import emergency_signals

    def never(*_):
        raise AssertionError("nothing to take out")

    monkeypatch.setattr(emergency_signals, "take_signals_out", never)
    monkeypatch.setattr(emergency_signals, "signal_groups", never)
    report = _build(tmp_path, "ordinary", {"2": {"traffic_signals": "signal"}, "3": {}})
    assert _lights(report) == {"2", "3"}
    assert report["filter_stats"]["emergency_signals"] == {
        "status": "no_effect", "node_count": 0, "no_light_count": 0, "light_kept_count": 0, "nodes": []}
