"""Roads that leave the box go on for one more way, and roads that an extract cuts off there are named."""
from __future__ import annotations

import gzip
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.osm_border import continuing_ways, road_ends_outside, way_ends
from astra_sumo.core.osm_network import build_overpass_query, filter_osm_by_highways, parse_bbox

# The box ends at longitude 10.000. A street runs east out of it to node x; a side street leaves x to the south and
# comes back into the box.
BOX = "9.990,53.000,10.000,53.010"
NODES = {"a": (9.995, 53.005), "x": (10.001, 53.005), "far": (10.004, 53.005), "farther": (10.008, 53.005),
         "s": (10.001, 53.003), "back": (9.996, 53.003), "n": (10.001, 53.008)}
STREET = {"highway": "primary", "oneway": "yes", "lanes": "5"}
SIDE = {"highway": "residential", "oneway": "yes"}


def _extract(path: Path, ways: dict[str, tuple[dict[str, str], list[str]]]) -> Path:
    rows = [f'<node id="{name}" lon="{lon}" lat="{lat}"/>' for name, (lon, lat) in NODES.items()]
    rows += [f'<way id="{way_id}">' + "".join(f'<nd ref="{ref}"/>' for ref in refs)
             + "".join(f'<tag k="{key}" v="{value}"/>' for key, value in tags.items()) + "</way>" for way_id, (tags, refs) in ways.items()]
    path.write_text("<osm>" + "".join(rows) + "</osm>", encoding="utf-8")
    return path


def _filter(tmp_path: Path, ways: dict[str, tuple[dict[str, str], list[str]]]) -> tuple[set[str], list[str]]:
    target = tmp_path / "kept.osm.xml.gz"
    stats = filter_osm_by_highways(_extract(tmp_path / "in.osm.xml", ways), target, {"primary", "residential"}, bbox=parse_bbox(BOX))
    with gzip.open(target) as handle:
        kept = {way.get("id") for way in ET.parse(handle).getroot().iter("way")}
    assert set(stats["ways_continued_beyond_the_box"]) <= kept
    return kept, stats["roads_cut_at_the_box"]


def test_a_road_goes_on_one_way_beyond_the_box_and_nothing_else_does(tmp_path: Path) -> None:
    ways = {"street": (STREET, ["a", "x"]), "side": (SIDE, ["x", "s", "back"]), "next": (STREET, ["x", "far"]),
            "after": (STREET, ["far", "farther"]), "north": (SIDE, ["x", "n"])}

    assert _filter(tmp_path, ways) == ({"street", "side", "next"}, [])


def test_a_road_goes_on_until_a_hundred_metres_of_it_lie_outside(tmp_path: Path, monkeypatch) -> None:
    # Fruchtallee, Hamburg: the next way in was 38 m long, and the one after it 17 m.
    monkeypatch.setitem(NODES, "p", (10.0015, 53.005))
    monkeypatch.setitem(NODES, "q", (10.0018, 53.005))
    ways = {"street": (STREET, ["x", "a"]), "short": (STREET, ["p", "x"]), "shorter": (STREET, ["q", "p"]), "before": (STREET, ["far", "q"]),
            "too far": (STREET, ["farther", "far"]), "joins": (SIDE, ["n", "p"])}
    assert _filter(tmp_path, ways) == ({"street", "short", "shorter", "before"}, [])


def test_a_road_whose_next_piece_is_missing_is_named(tmp_path: Path) -> None:
    ways = {"street": (STREET, ["a", "x"]), "side": (SIDE, ["x", "s", "back"])}
    assert _filter(tmp_path, ways) == ({"street", "side"}, ["street"])
    # Without the side street the road just leaves the network, and a one-lane road has room in the side street.
    assert _filter(tmp_path, {"street": ways["street"]}) == ({"street"}, [])
    assert _filter(tmp_path, {**ways, "street": ({**STREET, "lanes": "1"}, ["a", "x"])}) == ({"street", "side"}, [])


def test_a_next_piece_that_only_passes_the_end_of_the_road_continues_it(tmp_path: Path) -> None:
    # The way that goes on begins one node earlier, at n: the end of the street is a node inside it.
    ways = {"street": (STREET, ["a", "x"]), "side": (SIDE, ["x", "s", "back"]), "next": (STREET, ["n", "x", "far"])}
    assert _filter(tmp_path, ways) == ({"street", "side", "next"}, [])
    # The other way round it leads away from the direction of the street, and a way that only crosses there does not go on.
    ways["next"] = (STREET, ["far", "x", "n"])
    assert _filter(tmp_path, ways) == ({"street", "side"}, ["street"])
    ways["next"] = (STREET, ["s", "x", "n"])
    assert _filter(tmp_path, ways) == ({"street", "side"}, ["street"])


def test_a_road_against_its_way_direction_arrives_with_all_its_lanes(tmp_path: Path) -> None:
    ways = {"street": ({**STREET, "oneway": "-1", "lanes": "2"}, ["x", "a"]), "side": (SIDE, ["x", "s", "back"])}
    assert _filter(tmp_path, ways) == ({"street", "side"}, ["street"])


@pytest.mark.parametrize("closed", [{"motor_vehicle": "no"}, {"access": "private"}, {"access": "no", "bus": "yes"}])
def test_a_next_piece_that_is_closed_to_cars_does_not_continue_the_road(tmp_path: Path, closed: dict[str, str]) -> None:
    ways = {"street": (STREET, ["a", "x"]), "side": (SIDE, ["x", "s", "back"]), "next": ({**STREET, **closed}, ["x", "far"])}
    assert _filter(tmp_path, ways) == ({"street", "side"}, ["street"])
    # The more specific tag decides.
    ways["next"] = ({**STREET, "access": "no", "motor_vehicle": "yes"}, ["x", "far"])
    assert _filter(tmp_path, ways) == ({"street", "side", "next"}, [])


@pytest.mark.parametrize("oneway, refs, goes_on", [
    ("yes", ["x", "far"], True), ("yes", ["far", "x"], False), ("-1", ["far", "x"], True), ("no", ["far", "x"], True)])
def test_the_next_piece_must_be_open_in_the_direction_of_the_road(oneway: str, refs: list[str], goes_on: bool) -> None:
    kept = [way_ends("street", STREET, ["a", "x"])]
    other = way_ends("next", {**STREET, "oneway": oneway}, refs)
    assert continuing_ways(kept, [other], NODES, {"a", "back"})[0] == (["next"] if goes_on else [])


def test_the_nodes_where_roads_leave_the_network_are_known(tmp_path: Path) -> None:
    ways = {"street": (STREET, ["a", "x"]), "side": (SIDE, ["x", "s", "back"]), "next": (STREET, ["x", "far"])}
    stats = filter_osm_by_highways(_extract(tmp_path / "in.osm.xml", ways), tmp_path / "kept.osm.xml.gz", {"primary", "residential"},
                                   bbox=parse_bbox(BOX))
    # x is a junction, back and a lie in the box.
    assert stats["exit_nodes_outside_the_box"] == ["far"]


def test_a_node_outside_the_box_that_cars_only_leave_is_an_entry() -> None:
    # Quaibruecke, Zurich: two one-way roads begin at x, and the road before them is not in the network.
    begins = [way_ends("bridge", STREET, ["x", "a"]), way_ends("quay", SIDE, ["x", "s", "back"])]
    assert road_ends_outside(begins, {"a", "back"}) == ["x"]
    assert road_ends_outside([*begins, way_ends("before", STREET, ["far", "x"])], {"a", "back"}) == ["far"]
    # Two roads that only arrive, and a two-way street that is a junction of its own.
    assert road_ends_outside([way_ends("one", STREET, ["a", "x"]), way_ends("two", SIDE, ["back", "x"])], {"a", "back"}) == ["x"]
    assert road_ends_outside([*begins, way_ends("both", {"highway": "residential"}, ["x", "n"])], {"a", "back"}) == ["n"]


def test_a_road_that_comes_into_the_box_gets_the_piece_before_it() -> None:
    kept = [way_ends("street", STREET, ["x", "a"])]
    assert continuing_ways(kept, [way_ends("before", STREET, ["far", "x"])], NODES, {"a"}) == (["before"], [])


def test_the_download_asks_for_the_roads_that_meet_the_box_beyond_its_border() -> None:
    query = build_overpass_query(parse_bbox(BOX), timeout=60)
    assert "- node(w.box)(53,9.99,53.01,10);" in query and "way(bn.beyond)" in query and "(.box; .next; .after; .last;);" in query
