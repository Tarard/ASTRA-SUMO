"""A road that parts before its stop lines parts before the joined junction: small maps through the import, and the rule on small nets."""

from __future__ import annotations

import math
from pathlib import Path
import shutil
from typing import Any

import pytest

from astra_sumo.core import osm_network, split_junctions
from astra_sumo.core.lane_joins import LaneNet, read_lane_net
from astra_sumo.core.osm_network import build_osm_network
from astra_sumo.core.split_junctions import FORK_COSTS_A_STAGE, NetView, leave_forks_out
from test_join_lost_ways import _osm

ROAD = {"highway": "secondary"}
ONE_WAY = {**ROAD, "oneway": "yes", "lanes": "2"}
# A road from the west parts at node 2: two lanes go on to the east (node 5), two to the right (node 6), each with a light 26 m on. A street
# crosses from south to north, with lights of its own.
PLACES = {"1": (-200, 0), "2": (-40, 0), "3": (-14, 5), "4": (-14, -5), "5": (0, 6), "6": (0, -6), "7": (200, 6), "8": (0, -200),
          "9": (0, 200), "10": (0, -20), "11": (0, 22)}
WAYS = {"10": ("1 2", {**ONE_WAY, "lanes": "4"}), "11": ("2 3 5", ONE_WAY), "12": ("2 4 6", ONE_WAY), "13": ("5 7", ONE_WAY),
        "20": ("8 10 6 5 11 9", {**ROAD, "lanes": "2"})}


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
class TestTheImport:
    def _built(self, tmp_path: Path, places: dict[str, tuple[float, float]], ways: dict[str, tuple[str, dict[str, str]]],
               lights: str) -> tuple[dict[str, Any], LaneNet]:
        source = tmp_path / "area.osm.xml"
        source.write_text(_osm(places, ways, lights, None), encoding="utf-8")
        report = build_osm_network(bbox="13.6,50.9,13.9,51.1", output_dir=tmp_path / "out", prefix="demo", source_osm_path=source,
                                   netconvert_profile="multimodal", allowed_highways={"secondary", "footway"})
        assert report["status"] == "pass", report
        return report["netconvert_signal_grouping"]["split_junction_joins"], read_lane_net(Path(report["net_file"]))

    def test_the_cars_wait_at_their_stop_lines_and_not_where_the_road_parts(self, tmp_path: Path) -> None:
        joining, net = self._built(tmp_path, PLACES, WAYS, "3 4 10 11")
        junction = "cluster_10_11_3_4_#2more"
        assert net.edges["10"] == ("1", "2") and net.edges["11#0"] == net.edges["12#0"] == ("2", junction)
        # The network begins at node 1, so the lights lie at 186 m.
        assert [_points(net, road)[-1][0] for road in ("11#0", "12#0")] == pytest.approx([186, 186], abs=2)
        assert [node for node, kind in net.node_types.items() if kind.startswith("traffic_light")] == [junction]
        assert (joining["join_count"], joining["dropped_joins"], joining["lost_way_joins"]) == (1, [], {})
        assert [(fork["node"], fork["nodes"], fork["join"]) for fork in joining["forks_left_out"]] == [("2", ["2"], junction)]
        assert joining["forks_kept_in"] == []

    def test_a_lane_that_begins_just_before_the_stop_line_is_there_at_it(self, tmp_path: Path) -> None:
        """The street parts into its two carriageways 13 m before the light, and the one to the junction has a lane for the turn to the left."""
        places = {**PLACES, "2": (-26, 0), "12": (200, -6), "13": (14, 6)}
        joining, net = self._built(tmp_path, places, {
            "10": ("1 2", {**ROAD, "lanes": "2"}), "11": ("2 4 6", {**ONE_WAY, "turn:lanes": "left|through"}), "12": ("5 3 2", {**ONE_WAY, "lanes": "1"}),
            "13": ("6 12", ONE_WAY), "14": ("7 13 5", ONE_WAY), "20": WAYS["20"]}, "4 10 11 13")
        junction = "cluster_10_11_13_4_#2more"
        assert net.edges["11#0"] == ("2", junction) and [len(net.car_lanes(road)) for road in ("10", "11#0")] == [1, 2]
        assert [(fork["node"], fork["car_lanes"], fork["lights"]) for fork in joining["forks_left_out"]] == [("2", [1, 2], {"4": 13.0})]


def _points(net: LaneNet, road: str) -> list[tuple[float, float]]:
    return [(float(x), float(y)) for x, y in (point.split(",")[:2] for point in net.lanes[road][0].shape.split())]


# The road from w parts at f. Behind it lie the lights s and t, and the places j and k of the junction; roads lead on to n and e.
AT = {"w": (-200, 0), "f": (0, 0), "s": (20, 4), "t": (20, -4), "j": (30, 6), "k": (30, -6), "n": (30, 200), "e": (200, -6), "o": (0, -200)}
NET = "w>f f>s f>t s>j t>k j>k k>j j>n k>e"


def _net(roads: str, at: dict[str, tuple[float, float]] | None = None, two_lanes: str = "") -> NetView:
    """A net of one-way roads with one lane each, or two, straight from place to place. Every road leads into all that begin at its end."""
    places = AT | (at or {})
    view = NetView(junctions={name: ("priority", *place) for name, place in places.items()})
    ends = {road: road.split(">") for road in roads.split()}
    for number, (start, end) in enumerate(ends.values(), 1):
        road = str(number)
        view.edges[road] = (start, end, [math.dist(places[start], places[end])], True, True)
        view.car_lanes[road] = {lane: frozenset({0, 1}) for lane in range(1 + (f"{start}>{end}" in two_lanes.split()))}
        view.lines[road] = [places[start], places[end]]
        view.outgoing.setdefault(start, []).append(road)
        view.incoming.setdefault(end, []).append(road)
    for road, (_, end, *_rest) in view.edges.items():
        view.passenger_links[road] = {other for other in view.outgoing.get(end, ()) if view.edges[other][1] != view.edges[road][0]}
        view.incoming.setdefault(end, [])
    return view


def _map(tmp_path: Path, lights: str) -> Path:
    """``lights``: "s t:backward" for a light at s for both directions and one at t against the direction of its way."""
    file = tmp_path / "area.osm.xml"
    file.write_text("<osm>" + "".join(
        f'<node id="{name}"><tag k="highway" v="traffic_signals"/>'
        + (f'<tag k="traffic_signals:direction" v="{side}"/>' if side else "") + "</node>"
        for name, _, side in (light.partition(":") for light in lights.split())) + "</osm>", encoding="utf-8")
    return file


@pytest.mark.parametrize(("roads", "at", "lights", "left", "reason"), [
    (NET, {}, "s t", "j k s t", ""),
    # 12 m of room on one branch and 40 m on the other: the junction stays as it is.
    (NET, {"s": (12, 3), "t": (40, -4)}, "s t", "f j k s t", "a light is too near"),
    # A light for the other direction stops nobody here.
    (NET, {}, "s t:backward", "f j k s t", "a branch leads into the junction without a light of its own"),
    # Cars wait where the road parts: the stop line stands there.
    (NET, {}, "f s t", "f j k s t", "its road has a light before"),
    # A slip road leaves the junction to its side, or comes back into it behind the lights.
    ("w>f f>s f>o s>j j>k k>j j>n k>e", {}, "s", "j k s", ""),
    ("w>f f>s f>k s>j j>k k>j j>n k>e", {}, "s", "f j k s", "a branch leads into the junction without a light of its own"),
    # Two forks in a row: at s the left branch parts again, 20 m before its own lights.
    ("w>f f>s f>t s>a s>b a>j b>j t>k j>k k>j j>n k>e", {"a": (40, 9), "b": (40, 5), "j": (50, 6), "k": (50, -6)}, "a b t", "a b j k t", ""),
    # Where the first has to stay the second one does, too.
    ("w>f f>s f>t s>a s>b a>j b>j t>k j>k k>j j>n k>e", {"a": (40, 9), "b": (40, 5), "t": (12, -4), "j": (50, 6), "k": (50, -6)}, "a b t",
     "a b f j k s t", "a light is too near / its road begins in the junction"),
    # Two junctions that only the fork holds together.
    ("w>f f>s f>t s>j t>k j>n j>m k>e k>o", {"m": (200, 90)}, "s t", "f j k s t", "the rest would fall apart"),
])
def test_what_is_left_of_a_join_where_a_road_parts(tmp_path: Path, roads: str, at: dict[str, tuple[float, float]], lights: str, left: str,
                                                  reason: str) -> None:
    members = sorted({*"fstjk", *(name for name in at if name in "ab")} - ({"t"} if "t" not in roads else set()))
    groups = [list(members)]
    forks = leave_forks_out(_net(roads, at), groups, [], _map(tmp_path, lights))
    assert groups == [left.split()]
    assert {fork["reason"] for fork in forks} == set(reason.split(" / "))
    assert all(fork["join"] == split_junctions.cluster_id(left.split()) for fork in forks)


@pytest.mark.parametrize(("metres", "two_lanes", "left"), [
    (13, "f>s", "j k s"),
    # No lane begins there, or the last piece has no room for a car.
    (13, "", "f j k s"), (13, "w>f f>s", "f j k s"), (7, "f>s", "f j k s"),
])
def test_a_road_gets_its_lanes_before_the_junction(tmp_path: Path, metres: int, two_lanes: str, left: str) -> None:
    groups = [[*"fjks"]]
    leave_forks_out(_net("w>f f>s s>j j>k k>j j>n k>e", {"s": (metres, 0)}, two_lanes), groups, [], _map(tmp_path, "s"))
    assert groups == [left.split()]


@pytest.mark.parametrize("roads", ["w>f f>w f>s j>f s>j j>k k>j j>n k>e", "j>f f>w w>f f>s s>j j>k k>j j>n k>e"])
def test_it_does_not_matter_which_direction_of_a_street_the_map_names_first(tmp_path: Path, roads: str) -> None:
    """The street gets a lane at f in both directions. Only on the way to the junction a light lies behind it."""
    groups = [[*"fjks"]]
    (fork,) = leave_forks_out(_net(roads, None, "f>s f>w"), groups, [], _map(tmp_path, "s"))
    assert groups == [[*"jks"]] and not fork["reason"]


@pytest.mark.parametrize("crosses", [False, True])
def test_a_road_that_comes_in_where_another_parts_keeps_the_place_in_the_junction(tmp_path: Path, crosses: bool) -> None:
    """Whether its cars drive into the same roads or only across them."""
    groups, net = [[*"fjkst"]], _net(NET + " o>f f>x", {"x": (0, 200)})
    if crosses:
        net.passenger_links.update({"1": {"2", "3"}, "10": {"11"}})
    assert leave_forks_out(net, groups, [], _map(tmp_path, "s t")) == [] and groups == [[*"fjkst"]]


@pytest.mark.parametrize(("more", "groups", "joins", "left"), [
    # Stop line and foot crossing were to be a join of their own.
    ("", ["fjks", "tx"], [], ["jkstx", ""]),
    # They are one already, or roads meet at the light: then it is a junction of its own.
    ("", ["fjks"], ["tx"], ["jks"]),
    (" t>m", ["fjks", "tx"], [], ["jks", "tx"]),
])
def test_lanes_that_pass_beside_the_junction_keep_their_light_in_it(tmp_path: Path, more: str, groups: list[str], joins: list[str],
                                                                   left: list[str]) -> None:
    """The right branch has its stop line t and a foot crossing x, and goes on beside the junction."""
    net = _net("w>f f>s f>t s>j j>n j>k k>j k>o t>x x>e" + more, {"x": (24, -5), "k": (30, 12), "m": (20, -90)})
    found = [[*group] for group in groups]
    (fork,) = leave_forks_out(net, found, joins, _map(tmp_path, "s t"))
    assert found == [[*group] for group in left]
    assert fork["lights"] == {"s": 20.4, "t": 20.4} and fork["join"] == split_junctions.cluster_id(left[0])


def test_a_fork_goes_back_where_the_lights_would_take_too_long() -> None:
    """First the one whose two branches are two approaches, then the rest; then nothing is left to put back."""
    def fork(node: str, lights: dict[str, float]) -> dict[str, Any]:
        return {"node": node, "nodes": [node], "lights": lights, "reason": "", "join": "cluster_a_b_c"}

    forks = [fork("f", {"a": 20.0, "b": 30.0}), fork("g", {"c": 20.0})]
    assert osm_network._forks_put_back([["a", "b", "c"]], {"cluster_x": 190.0}, forks) == {}
    assert osm_network._forks_put_back([["a", "b", "c"]], {"cluster_a_b_c": 190.0}, forks) == {"cluster_a_b_c": ["a", "b", "c", "f"]}
    assert [(row["reason"], row["join"]) for row in forks] == [(FORK_COSTS_A_STAGE, "cluster_a_b_c_f"), ("", "cluster_a_b_c_f")]
    assert osm_network._forks_put_back([["a", "b", "c", "f"]], {"cluster_a_b_c_f": 120.0}, forks) == {"cluster_a_b_c_f": ["a", "b", "c", "f", "g"]}
    assert osm_network._forks_put_back([["a", "b", "c", "f", "g"]], {"cluster_a_b_c_f_#1more": 120.0}, forks) == {}
