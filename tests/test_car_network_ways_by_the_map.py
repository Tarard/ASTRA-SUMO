"""A way through a joined junction that passes a place twice, or turns back on a short piece: the map says whether it is a turn."""

from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.car_network import one_road_for_cars
from astra_sumo.core.car_network.model import Roads, line_of, set_line
from astra_sumo.core.car_network.places import join_all_places
from test_car_network_turns import ONE_WAY, _city, _leads_to, _links

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

FAR = {4: (300, 20), 5: (-300, 10), 6: (300, 52), 7: (0, -300), 8: (40, -300)}


@pytest.mark.parametrize("street", ["C street", "A street"])
def test_two_lefts_over_a_short_piece_lead_into_another_street(tmp_path: Path, street: str) -> None:
    """From the east to the left over 12 m (20), and to the left again into 30: 193 degrees, and both streets end at one older join. When it is
    the other half of the same street the cars would turn round."""
    net, osm = _city(tmp_path, {1: (0, 0), 2: (3.5, -12), 3: (15, -9), **FAR}, {
        10: ([4, 1], {**ONE_WAY, "name": "A street"}), 11: ([1, 5], {**ONE_WAY, "name": "A street"}), 20: ([1, 2, 7], {**ONE_WAY, "name": "B street"}),
        30: ([2, 3, 6], {**ONE_WAY, "name": street}), 40: ([8, 3], {**ONE_WAY, "name": "D street"})}, join="1 3")
    joined, report = join_all_places(net, osm)
    assert report["junctions_joined"] == 1
    assert _leads_to(joined, "10") == {0: {"11", "20#1"} | ({"30#1"} if street == "C street" else set())}
    assert report.get("ways_by_the_map", []) == ([("10", "30#1")] if street == "C street" else [])


def test_a_sharp_turn_into_another_street_is_no_turning_round(tmp_path: Path) -> None:
    """Two streets part at node 2, and both have their stop line in one older join: the pieces between have the same two nodes and lie side by side."""
    net, osm = _city(tmp_path, {1: (0, 0), 3: (0, -4), 9: (10, -0.5), 2: (13, -3), 11: (10, -4.5), 4: (-300, 10), 5: (-300, -40), 6: (300, 0), 7: (0, 300),
                                8: (0, -300)}, {
        10: ([4, 1, 9, 2], {**ONE_WAY, "name": "A street"}), 30: ([2, 11, 3, 5], {**ONE_WAY, "name": "C street"}), 40: ([2, 6], {"name": "A street"}),
        50: ([7, 1], {**ONE_WAY, "name": "N street"}), 60: ([3, 8], {**ONE_WAY, "name": "N street"})}, join="1 3",
        links=_links("10#1", (0, "40", 0), (0, "30#0", 0)))
    edges = {edge.get("id"): edge for edge in net.root.findall("edge")}
    for road in ("10#1", "30#0"):  # drawn without their last bend
        line = line_of(Roads(net.root), road)
        set_line(edges[road], [line[0], line[-1]])
    assert Roads(net.root).turn_arounds["10#1"].keys() == {"30#0"}
    joined, _report = join_all_places(net, osm)
    assert _leads_to(joined, "10#0")[0] >= {"40", "30#1"}


def test_no_lane_gets_a_way_that_the_map_forbids(tmp_path: Path) -> None:
    """The left lane leads into 14 m of street whose end only leads back. From there cars would get to 40, and that is the right turn that they may
    not take."""
    _net, osm = _city(tmp_path, {1: (0, 0), 2: (0, 14), 3: (300, 0), 4: (-300, 0), 5: (0, -300), 7: (-200, 250)}, {
        10: ([4, 1], {**ONE_WAY, "lanes": "2"}), 30: ([1, 2], {}), 35: ([7, 2], ONE_WAY), 40: ([1, 5], ONE_WAY), 60: ([1, 3], ONE_WAY)}, lights=[1],
        links=_links("10", (0, "60", 0), (1, "30", 0)), relations=[{"from": "way 10", "via": "node 1", "to": "way 40", "restriction": "no_right_turn"}])
    report = one_road_for_cars(tmp_path / "in.net.xml", tmp_path / "cars.net.xml", osm_file=osm)
    roads = Roads(ET.parse(report["file"]).getroot())
    assert report["junctions"]["ways_the_map_forbids"] == [("10", "40")] and report["turns"]["ways_left_open"] == []
    assert {link[1]: link[2].split("#")[0] for link in roads.links if link[0] == "10"} == {0: "60", 1: "60"}
