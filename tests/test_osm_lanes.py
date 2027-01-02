"""Main roads without a lane count get the one they have on the street; lanes closed to cars are closed."""
from __future__ import annotations

import gzip
from pathlib import Path
import shutil

import pytest
import sumolib

from astra_sumo.core.osm_lanes import fit_lane_access, idle_exceptions, infer_lane_counts, is_one_way, one_lane_each_way
from astra_sumo.core.osm_network import build_osm_network

# A straight west-east street of five ways along latitude 53.55, and a side street going north at node c.
POSITIONS = {"a": (9.990, 53.55), "b": (9.991, 53.55), "c": (9.992, 53.55), "d": (9.993, 53.55), "e": (9.994, 53.55),
             "f": (9.995, 53.55), "n": (9.992, 53.551), "s": (9.992, 53.549)}
ONE_WAY = {"highway": "primary", "oneway": "yes"}


def test_an_untagged_way_takes_the_count_of_the_ways_it_continues() -> None:
    ways = {
        "1": ({**ONE_WAY, "lanes": "3"}, ["a", "b"]),
        "2": (ONE_WAY, ["b", "c"]),              # between three and two lanes: two
        "3": ({**ONE_WAY, "lanes": "2"}, ["c", "d"]),
        "4": (ONE_WAY, ["d", "e"]),              # a chain of two untagged ways behind two lanes: two and two
        "5": (ONE_WAY, ["e", "f"]),
        "side": ({**ONE_WAY, "lanes": "4"}, ["s", "c"]),   # arrives at a right angle: not the road way 3 continues
        "north": (ONE_WAY, ["c", "n"]),                    # continues the side street straight on: four
    }
    assert infer_lane_counts(ways, POSITIONS) == {"2": 2, "4": 2, "5": 2, "north": 4}


def test_the_lanes_of_a_road_that_parts_are_shared_out() -> None:
    # Three lanes reach b. Way 2 carries them on, the slip road beside it and the way behind that have no count: one lane each.
    positions = {**POSITIONS, "r": (9.992, 53.5496), "q": (9.9929, 53.5491)}
    three = {**ONE_WAY, "lanes": "3"}
    slip = {"slip": (ONE_WAY, ["b", "r"]), "on": (ONE_WAY, ["r", "q"])}
    assert infer_lane_counts({"1": (three, ["a", "b"]), "2": (three, ["b", "c"]), **slip}, positions) == {"slip": 1, "on": 1}
    # With two of the three lanes on way 2 one is left; of four lanes two are left.
    two = {**ONE_WAY, "lanes": "2"}
    assert infer_lane_counts({"1": (three, ["a", "b"]), "2": (two, ["b", "c"]), **slip}, positions) == {"slip": 1, "on": 1}
    assert infer_lane_counts({"1": ({**ONE_WAY, "lanes": "4"}, ["a", "b"]), "2": (two, ["b", "c"]), **slip}, positions) == {"slip": 2, "on": 2}
    # The arm of a merge: two lanes go on, the straight arm brings both.
    merge = {"1": (two, ["a", "b"]), "2": (two, ["b", "c"]), "arm": (ONE_WAY, ["m", "b"])}
    assert infer_lane_counts(merge, {**positions, "m": (9.990, 53.5496)}) == {"arm": 1}


def test_two_way_roads_minor_roads_and_ways_without_a_tagged_neighbour_are_left_alone() -> None:
    ways = {
        "1": ({**ONE_WAY, "lanes": "2"}, ["a", "b"]),
        "two-way": ({"highway": "primary"}, ["b", "c"]),
        "minor": ({"highway": "residential", "oneway": "yes"}, ["b", "c"]),
        "against": (ONE_WAY, ["c", "b"]),        # ends where way 1 ends: it does not continue it
        "alone": (ONE_WAY, ["d", "e"]),
    }
    assert infer_lane_counts(ways, POSITIONS) == {}


def test_lanes_for_buses_and_trams_of_the_road_before_are_no_lanes_for_cars() -> None:
    # Badenerstrasse, Zurich: of the three lanes one is for cars, one for trams beside it and one for buses against them.
    before = {**ONE_WAY, "lanes": "3", "lanes:forward": "2", "lanes:backward": "1", "vehicle:lanes:forward": "no|yes", "bus:lanes:backward": "yes"}
    assert infer_lane_counts({"1": (before, ["a", "b"]), "2": (ONE_WAY, ["b", "c"])}, POSITIONS) == {"2": 1}
    # A road for buses only says nothing of the lanes for cars.
    only_buses = {**ONE_WAY, "lanes": "1", "bus:lanes": "designated"}
    assert infer_lane_counts({"1": (only_buses, ["a", "b"]), "2": (ONE_WAY, ["b", "c"])}, POSITIONS) == {}


def test_a_road_whose_lanes_are_all_for_buses_gets_no_lane_from_its_neighbours() -> None:
    two, buses = {**ONE_WAY, "lanes": "2"}, {**ONE_WAY, "lanes": "1", "bus:lanes": "designated", "vehicle:lanes": "no"}
    assert infer_lane_counts({"1": (two, ["a", "b"]), "2": (buses, ["b", "c"]), "3": (two, ["c", "d"])}, POSITIONS) == {}
    # And it is no road that an untagged one continues.
    assert infer_lane_counts({"1": (buses, ["a", "b"]), "2": (ONE_WAY, ["b", "c"])}, POSITIONS) == {}


@pytest.mark.parametrize("tags, one_way", [
    ({"highway": "motorway_link"}, True), ({"highway": "motorway_link", "oneway": "no"}, False), ({"junction": "roundabout", "oneway": "0"}, False),
    ({"junction": "roundabout"}, True), ({"highway": "primary", "oneway": "yes"}, True), ({"highway": "primary"}, False)])
def test_a_link_of_a_motorway_has_two_directions_where_the_map_says_so(tags: dict[str, str], one_way: bool) -> None:
    assert is_one_way(tags) is one_way


@pytest.mark.parametrize("tags,one", [({"highway": "primary"}, True), ({"highway": "trunk", "oneway": "no"}, True), ({"highway": "secondary"}, False),
                                      ({"highway": "primary", "lanes": "4"}, False), ({"highway": "primary", "lanes:forward": "2"}, False),
                                      ({"highway": "primary", "oneway": "yes"}, False), ({"highway": "primary", "oneway": "-1"}, False)])
def test_a_wide_two_way_road_has_its_lanes_counted_and_another_one_has_one_each_way(tags, one) -> None:
    assert one_lane_each_way(tags) is one


def _fit(**tags: str) -> tuple[dict, dict, int]:
    row = fit_lane_access({key.replace("__", ":"): value for key, value in tags.items()})
    return row["tags"], row["left_out"], row["closed"]


def test_a_cycle_lane_that_the_lane_count_leaves_out_is_taken_out_of_the_access_tags() -> None:
    # Four lanes on the ground, three in the count: the cycle lane lies between the left turns and the right turn.
    beside = {"oneway": "yes", "lanes": "3", "bicycle__lanes": "||designated|"}
    assert _fit(**beside) == ({"bicycle:lanes": None}, {}, 0)
    assert _fit(**beside, access__lanes="yes|yes|no|yes") == ({"bicycle:lanes": None}, {}, 0)
    # A bus lane left of the cycle lane stays closed to cars.
    assert _fit(oneway="yes", lanes="2", vehicle__lanes="yes|no|no", bus__lanes="|designated|", bicycle__lanes="||designated") == (
        {"vehicle:lanes": "|no", "bus:lanes": "|designated", "bicycle:lanes": None}, {}, 1)
    # Where the count holds the cycle lane, the lane is there and is closed to cars.
    assert _fit(oneway="yes", lanes="2", bicycle__lanes="|designated", cycleway__right="lane") == ({}, {}, 1)
    assert _fit(oneway="yes", lanes="2", bicycle__lanes="|designated", cycleway__right__lane="exclusive") == ({}, {}, 1)


def test_a_lane_that_cyclists_should_take_is_no_cycle_lane() -> None:
    # Calle de Guzmán el Bueno, Madrid: 30 km/h and cyclists on the left, a bus lane on the right.
    assert _fit(oneway="yes", lanes="2", bicycle__lanes="designated|no", psv__lanes="yes|designated", maxspeed__lanes="30|50") == (
        {"bicycle:lanes": "yes|no"}, {}, 1)


def test_a_road_that_keeps_no_lane_for_cars_is_named() -> None:
    tags = {"lanes": "3", "lanes:backward": "1", "bus:lanes:backward": "designated", "bus:lanes:forward": "|designated"}
    assert fit_lane_access(tags)["no_car_lane"] == ["backward"]


def test_tags_that_do_not_fit_the_lanes_are_left_out_and_named() -> None:
    assert _fit(oneway="yes", lanes="2", bus__lanes="designated|||") == ({"bus:lanes": None}, {"forward": "lane_count_differs"}, 0)
    assert _fit(oneway="yes", lanes="2", bus__lanes="|designated", vehicle__lanes="yes|no|no") == (
        {"bus:lanes": None, "vehicle:lanes": None}, {"forward": "values_differ_in_length"}, 0)
    # Without a lane count netconvert takes the default of the road class: two lanes for three values here.
    assert _fit(highway="primary", oneway="yes", vehicle__lanes="no|yes|yes") == ({"vehicle:lanes": None}, {"forward": "no_lane_count"}, 0)
    # On a two-way road a tag without a direction does not say whose lanes it lists; netconvert would take the forward ones.
    assert _fit(lanes="2", bus__lanes="|designated") == ({"bus:lanes": None}, {"both": "no_direction"}, 0)


def test_a_lane_for_buses_and_bicycles_is_none_for_cars() -> None:
    # Kasernenstrasse, Zurich.
    assert _fit(oneway="yes", lanes="2", lanes__bus="1", access__lanes="bus;bicycle|yes") == (
        {"vehicle:lanes": "no|", "bus:lanes": "designated|", "bicycle:lanes": "yes|"}, {}, 1)
    assert _fit(oneway="yes", lanes="2", access__lanes="bus;destination|yes")[2] == 0


def test_lanes_for_buses_that_are_only_counted_lie_at_the_kerb() -> None:
    # Stresemannstrasse, Hamburg: the next pieces of the street name the lane, this one counts it.
    street = {"lanes": "3", "lanes:forward": "1", "lanes:backward": "2", "lanes:bus:backward": "1"}
    assert fit_lane_access(street)["tags"] == {"vehicle:lanes:backward": "|no", "bus:lanes:backward": "|designated"}
    assert fit_lane_access(street, left_hand=True)["tags"] == {"vehicle:lanes:backward": "no|", "bus:lanes:backward": "designated|"}
    assert _fit(oneway="yes", lanes="3", lanes__psv="1") == ({"vehicle:lanes:forward": "||no", "bus:lanes:forward": "||designated"}, {}, 1)
    # One in each direction; an odd number does not say where; and what other tags close is not closed twice.
    assert _fit(lanes="4", lanes__bus="2")[2] == 2 and _fit(lanes="3", lanes__bus="1") == ({}, {}, 0)
    assert _fit(oneway="yes", lanes="2", lanes__bus="1", bus__lanes="designated|") == ({}, {}, 1)
    # Bahnhofbruecke, Zurich: the bus may use the lane on the right only.
    assert _fit(oneway="yes", lanes="2", lanes__bus="1", bus__lanes="no|yes") == ({"vehicle:lanes": "|no"}, {}, 1)
    # A road whose lanes are all for buses keeps them as they are: that is a matter of the road, not of its lanes.
    assert _fit(oneway="yes", lanes="1", lanes__bus="1") == ({}, {}, 0)


def test_a_lane_for_buses_against_the_cars_is_taken_off_their_number() -> None:
    against = {"highway": "secondary", "oneway": "yes", "oneway:bus": "no", "lanes": "3", "lanes:forward": "2", "lanes:backward": "1", "lanes:bus": "1"}
    assert fit_lane_access(against)["tags"] == {}
    assert fit_lane_access({**against, "lanes:bus": "2"})["tags"] == {"vehicle:lanes:forward": "|no", "bus:lanes:forward": "|designated"}
    # Both lanes for buses on one side of a road with two directions.
    one_side = {"highway": "secondary", "lanes": "6", "lanes:forward": "2", "lanes:backward": "4", "lanes:bus": "2", "lanes:bus:backward": "2"}
    assert fit_lane_access(one_side)["tags"] == {"vehicle:lanes:backward": "||no|no", "bus:lanes:backward": "||designated|designated"}
    assert fit_lane_access({**one_side, "lanes:bus:forward": "0"}) == fit_lane_access(one_side)


def test_a_lane_for_buses_in_the_middle_is_the_innermost_of_one_side() -> None:
    # Hohlstrasse, Zurich: one lane for cars each way and one in the middle for buses both ways.
    middle = {"lanes": "3", "lanes:forward": "1", "lanes:backward": "1", "lanes:both_ways": "1", "vehicle:lanes:both_ways": "no",
              "bus:lanes:both_ways": "designated"}
    row = fit_lane_access(middle)
    assert (row["tags"], row["closed"]) == (
        {"lanes:backward": "2", "vehicle:lanes:backward": "no|", "bus:lanes:backward": "designated|"}, 1)
    # A lane in the middle for cars that turn left stays what it was.
    assert _fit(lanes="3", lanes__forward="1", lanes__backward="1", lanes__both_ways="1") == ({}, {}, 0)


def test_each_direction_is_fitted_to_its_own_lanes() -> None:
    tags = {"lanes": "4", "lanes__forward": "1", "bus__lanes__backward": "||designated", "bus__lanes__forward": "yes|designated"}
    assert _fit(**tags) == ({"bus:lanes:forward": None}, {"forward": "lane_count_differs"}, 1)


def test_access_tags_netconvert_does_not_read_are_carried_over() -> None:
    assert _fit(oneway="yes", lanes="2", motor_vehicle__lanes="yes|no") == ({"vehicle:lanes": "|no"}, {}, 1)
    assert _fit(oneway="yes", lanes="3", access__lanes="psv|yes|yes") == ({"vehicle:lanes": "no||", "psv:lanes": "designated||"}, {}, 1)
    # The more specific tag decides, and a lane that is open to cars in so many words stays open beside a designation.
    assert _fit(oneway="yes", lanes="2", motor_vehicle__lanes="yes|yes", bus__lanes="|designated") == ({"vehicle:lanes": "|yes"}, {}, 0)


def test_the_lanes_of_a_road_against_its_way_direction_are_the_backward_ones() -> None:
    against = {"oneway": "-1", "lanes": "2"}
    assert _fit(**against, motor_vehicle__lanes__backward="yes|no") == ({"vehicle:lanes:backward": "|no"}, {}, 1)
    # The cycle lane is out of the count, and out of the arrows with it.
    assert _fit(**against, bicycle__lanes__backward="|designated|", turn__lanes__backward="left||right") == (
        {"bicycle:lanes:backward": None, "turn:lanes:backward": "left|right"}, {}, 0)
    # Without a direction the values do not say from which end of the way they are read; netconvert ignores them too.
    assert _fit(**against, bus__lanes="|designated") == ({"bus:lanes": None}, {"both": "no_direction"}, 0)


def test_a_bus_exception_on_a_two_way_road_says_nothing() -> None:
    # Kornhausstrasse, Zurich: netconvert would open the backward direction to buses only.
    assert idle_exceptions({"oneway": "no", "oneway:bus": "no", "oneway:bicycle": "no"}) == ["oneway:bus"]
    assert idle_exceptions({"oneway:psv": "no"}) == ["oneway:psv"]
    assert idle_exceptions({"oneway": "yes", "oneway:bus": "no"}) == [] == idle_exceptions({"oneway": "-1", "oneway:bus": "no"})


LANE_ACCESS_OSM = """<osm version="0.6">
  <node id="1" lat="51.000" lon="13.700"/><node id="2" lat="51.000" lon="13.702"/><node id="3" lat="51.000" lon="13.704"/>
  <node id="4" lat="51.001" lon="13.704"/><node id="5" lat="51.001" lon="13.706"/>
  <node id="6" lat="51.001" lon="13.708"/>
  <way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/><tag k="lanes" v="3"/>
    <tag k="bicycle:lanes" v="||designated|"/><tag k="access:lanes" v="yes|yes|no|yes"/></way>
  <way id="20"><nd ref="2"/><nd ref="3"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/><tag k="lanes" v="3"/>
    <tag k="bus:lanes" v="||designated"/></way>
  <way id="30"><nd ref="3"/><nd ref="4"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/><tag k="lanes" v="2"/>
    <tag k="access:lanes" v="psv|yes"/></way>
  <way id="40"><nd ref="5"/><nd ref="4"/><tag k="highway" v="primary"/><tag k="oneway" v="-1"/><tag k="lanes" v="2"/>
    <tag k="motor_vehicle:lanes:backward" v="yes|no"/></way>
  <way id="50"><nd ref="5"/><nd ref="6"/><tag k="highway" v="primary"/><tag k="lanes" v="2"/><tag k="oneway" v="no"/>
    <tag k="oneway:bus" v="no"/></way>
</osm>"""


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
@pytest.mark.parametrize("side", ["right", "left"])
def test_a_built_network_closes_bus_lanes_to_cars_and_no_other_lane(tmp_path: Path, side: str) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(LANE_ACCESS_OSM, encoding="utf-8")
    before = source.read_bytes()
    report = build_osm_network(bbox="13.6,50.9,13.9,51.1", output_dir=tmp_path / "build", prefix="demo",
                               source_osm_path=source, allowed_highways={"primary"}, traffic_side=side)

    net = sumolib.net.readNet(report["net_file"])
    # Lanes count from the kerb; the tags count from the left.
    from_left = {edge.getID(): [(lane.allows("passenger"), lane.allows("bus")) for lane in
                                (edge.getLanes() if side == "left" else edge.getLanes()[::-1])] for edge in net.getEdges()}
    both, bus_only = (True, True), (False, True)
    assert from_left == {"10": [both] * 3, "20": [both, both, bus_only], "30": [bus_only, both], "-40": [both, bus_only],
                         "50": [both], "-50": [both]}
    assert report["filter_stats"]["lane_access"]["lanes_closed_to_cars"] == 3
    assert source.read_bytes() == before


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
@pytest.mark.parametrize("name", ["lanes-demo_filtered.osm.xml.gz", "demo_filtered.osm.xml.gz"])
def test_a_build_never_writes_over_its_source(tmp_path: Path, name: str) -> None:
    source = tmp_path / "build/osm" / name
    source.parent.mkdir(parents=True)
    source.write_bytes(gzip.compress(LANE_ACCESS_OSM.encode()))
    before = source.read_bytes()

    report = build_osm_network(bbox="13.6,50.9,13.9,51.1", output_dir=tmp_path / "build", prefix="demo", source_osm_path=source,
                               allowed_highways={"primary"})

    assert source.is_file() and source.read_bytes() == before
    # A source at the place of the filtered extract cannot be kept and built from: the build says so.
    assert (report["status"] == "fail") == (name == "demo_filtered.osm.xml.gz")
    assert sorted(path.name for path in source.parent.iterdir()) == sorted({name, "demo_filtered.osm.xml.gz"})


# The bus lane on the right of way 10 goes on left of a new right-turn lane, before a junction without a signal. netconvert
# feeds that lane from the bus lane only: no car turns right.
UNSIGNALISED_OSM = """<osm version="0.6">
  <node id="1" lat="51.000" lon="13.700"/><node id="2" lat="51.000" lon="13.702"/><node id="3" lat="51.000" lon="13.704"/>
  <node id="4" lat="51.000" lon="13.706"/><node id="5" lat="50.999" lon="13.704"/>
  <way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/><tag k="lanes" v="3"/>
    <tag k="bus:lanes" v="||designated"/></way>
  <way id="20"><nd ref="2"/><nd ref="3"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/><tag k="lanes" v="4"/>
    <tag k="bus:lanes" v="||designated|"/><tag k="turn:lanes" v="through|through|through|right"/></way>
  <way id="30"><nd ref="3"/><nd ref="4"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/><tag k="lanes" v="3"/></way>
  <way id="40"><nd ref="3"/><nd ref="5"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/><tag k="lanes" v="1"/></way>
</osm>"""


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
def test_a_build_without_grouped_signals_says_that_the_lane_rules_did_not_run(tmp_path: Path) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(UNSIGNALISED_OSM, encoding="utf-8")
    report = build_osm_network(bbox="13.6,50.9,13.9,51.1", output_dir=tmp_path / "build", prefix="demo", source_osm_path=source,
                               allowed_highways={"primary"}, netconvert_profile="multimodal")
    finish = report["netconvert_signal_grouping"]["plain_finish"]
    assert (finish["status"], finish["drivable"]["undrivable_paths"]) == ("not_run", [["10", "20", "40"]])
    assert any("did not run" in warning for warning in report["warnings"])


UNREAD_OSM = """<osm version="0.6">
  <node id="1" lat="51.000" lon="13.700"/><node id="2" lat="51.000" lon="13.702"/><node id="3" lat="51.000" lon="13.704"/>
  <node id="4" lat="51.000" lon="13.706"/><node id="5" lat="51.000" lon="13.708"/><node id="6" lat="51.000" lon="13.710"/>
  <way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="residential"/><tag k="lanes" v="0"/></way>
  <way id="20"><nd ref="2"/><nd ref="3"/><tag k="highway" v="primary"/></way>
  <way id="30"><nd ref="3"/><nd ref="4"/><tag k="highway" v="primary"/><tag k="lanes" v="3"/><tag k="lanes:backward" v="2"/>
    <tag k="lanes:forward" v="1"/><tag k="lanes:bus:backward" v="1"/></way>
  <way id="40"><nd ref="4"/><nd ref="5"/><tag k="highway" v="tertiary"/><tag k="lanes" v="3"/><tag k="lanes:forward" v="1"/>
    <tag k="lanes:backward" v="1"/><tag k="lanes:both_ways" v="1"/><tag k="vehicle:lanes:both_ways" v="no"/>
    <tag k="bus:lanes:both_ways" v="designated"/></way>
  <way id="50"><nd ref="5"/><nd ref="6"/><tag k="highway" v="residential"/><tag k="oneway" v="yes"/><tag k="lanes" v="2"/>
    <tag k="access:lanes" v="bus;bicycle|yes"/></way>
</osm>"""


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
def test_a_built_network_has_the_lanes_for_cars_that_the_map_counts(tmp_path: Path) -> None:
    source = tmp_path / "input.osm.xml"
    source.write_text(UNREAD_OSM, encoding="utf-8")
    report = build_osm_network(bbox="13.6,50.9,13.9,51.1", output_dir=tmp_path / "build", prefix="demo", source_osm_path=source,
                               allowed_highways={"primary", "tertiary", "residential"})
    net = sumolib.net.readNet(report["net_file"])
    for_cars = {edge.getID(): [lane.allows("passenger") for lane in edge.getLanes()[::-1]] for edge in net.getEdges()}  # from the left
    assert for_cars == {"10": [True], "-10": [True], "20": [True], "-20": [True], "30": [True], "-30": [True, False],
                        "40": [True], "-40": [False, True], "50": [False, True]}
    assert all(lane.allows("bus") for edge in net.getEdges() for lane in edge.getLanes() if edge.getID() != "50" or lane.getIndex() == 1)
    lanes = report["filter_stats"]["lane_inference"]
    assert (lanes["ways_without_marked_lanes"], lanes["two_way_roads_given_one_lane_each_way"]) == (["10"], 1)
