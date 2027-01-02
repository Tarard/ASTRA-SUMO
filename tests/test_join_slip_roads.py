"""A free slip road round a corner stays a road beside the joined junction: a small map through the import, and the rule on small nets."""

from __future__ import annotations

import math
from pathlib import Path
import shutil

import pytest

from astra_sumo.core import osm_network
from astra_sumo.core.lane_joins import read_lane_net
from astra_sumo.core.osm_network import build_osm_network
from astra_sumo.core.split_junctions import NetView, cluster_id, leave_forks_out
from test_join_forks import _map, _net
from test_join_lost_ways import _osm

ROAD = {"highway": "secondary"}
ONE_WAY = {**ROAD, "oneway": "yes", "lanes": "2"}


@pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
def test_cars_turn_right_beside_the_light(tmp_path: Path) -> None:
    """The road from the west (10) parts 14 m before its light: two lanes lead to it, and a slip road (13) round the corner to the street to the
    south. It comes in 14 m before the stop line of those who come from there."""
    source = tmp_path / "area.osm.xml"
    source.write_text(_osm(
        {"1": (-200, 0), "2": (-26, 0), "3": (-12, 0), "4": (0, 0), "5": (200, 0), "6": (0, -200), "7": (0, 200), "8": (0, -11), "9": (0, 12),
         "10": (-19, -5), "11": (-10, -13), "12": (0, -25)},
        {"10": ("1 2", ONE_WAY), "11": ("2 3 4 5", ONE_WAY), "13": ("2 10 11 12", {**ONE_WAY, "lanes": "1"}),
         "20": ("6 12 8 4 9 7", {**ROAD, "lanes": "2"})}, "3 8 9", None), encoding="utf-8")
    report = build_osm_network(bbox="13.6,50.9,13.9,51.1", output_dir=tmp_path / "out", prefix="demo", source_osm_path=source,
                               netconvert_profile="multimodal", allowed_highways={"secondary", "footway"})
    assert report["status"] == "pass", report
    joining, net = report["netconvert_signal_grouping"]["split_junction_joins"], read_lane_net(Path(report["net_file"]))
    junction = cluster_id("3489")
    assert (net.edges["13"], net.edges["11#0"], net.edges["-20#1"]) == (("2", "12"), ("2", junction), (junction, "12"))
    assert [node for node, kind in net.node_types.items() if kind.startswith("traffic_light")] == [junction]
    (slip,) = joining["slip_roads_left_out"]
    assert (slip["node"], slip["from"], slip["nodes"], slip["road"], slip["join"]) == ("12", "2", ["12", "2"], "13", junction)
    assert (joining["join_count"], joining["dropped_joins"], joining["lost_way_joins"], joining["slip_roads_kept_in"]) == (1, [], {}, [])


# The road from w parts at p, 18 m before its light s at the junction j. The slip road goes over b and comes in at m, into the exit to o. Cars
# from c have their light at d.
AT = {"w": (-200, 0), "p": (-30, 0), "s": (-12, 0), "j": (0, 0), "e": (200, 0), "c": (0, 200), "d": (0, 12), "b": (-14, -14), "m": (0, -30),
      "o": (0, -200)}
NET = "w>p p>s s>j j>e c>d d>j j>m m>o p>b b>m"
STREET = "w>p p>s s>j j>e c>d d>j j>l l>m m>o o>m m>l l>j j>n p>b b>m"  # the exit is one direction of a street with its light at l
OUT = ["b", "m", "p"]


def _streets(roads: str, at: dict[str, tuple[float, float]]) -> NetView:
    """A net of roads with one lane, each to the right of the line between its ends: the two directions of a street lie side by side."""
    view = _net(roads, AT | {"l": (0, -12), "n": (8, 200)} | at)
    for road, ((x, y), (u, v)) in view.lines.items():
        aside = 1.6 / math.dist((x, y), (u, v))
        view.lines[road] = [(x + (v - y) * aside, y - (u - x) * aside), (u + (v - y) * aside, v - (u - x) * aside)]
        view.sides[road] = [view.lines[road]] * 2
    return view


@pytest.mark.parametrize(("roads", "at", "lights", "reason"), [
    (NET, {}, "s d", ""),
    # The last light of its road is 45 m away, or the next one 80 m.
    (NET.replace("w>p", "w>v v>p"), {"v": (-75, 0)}, "v s d", ""), (NET, {"p": (-92, 0), "b": (-60, -14)}, "s d", ""),
    # Where the exit is a street in both directions 12 m are enough: the car network moves the place on. Two cars need 15 m on a one-way one.
    (STREET, {"m": (0, -24)}, "s d l", ""), (STREET, {"m": (0, -21), "b": (-12, -9)}, "s d l", "it comes in too near to the junction"),
    (NET, {"m": (0, -14), "b": (-16, -10)}, "s d", "it comes in too near to the junction"),
    (NET, {"s": (-21, 0)}, "s d", "it leaves too near to the junction"),
    # Cars that come towards it may turn onto it, too.
    ("w>p p>w p>s s>p s>j j>s j>e c>d d>j j>m m>o p>b b>m", {}, "s d", ""),
    # It is drawn 4 m beside the road and the exit: nothing lies between them.
    (NET, {"b": (-4, -4)}, "s d", "no ground lies beside it: it is a lane"),
    # The exit leads back to the junction on the other side.
    (NET.replace("m>o", "m>q q>o q>j"), {"q": (10, -60)}, "s d", "the road that it comes into leads back into the junction"),
    (NET, {}, "p s d", None), (NET, {}, "b s d", None), (NET, {}, "d", None),  # a light at the place, one on the slip road, none ahead
    (NET.replace("w>p", "w>v v>p"), {"v": (-65, 0)}, "v s d", None), (NET, {"p": (-97, 0), "b": (-60, -14)}, "s d", None),
    (NET + " x>p", {"x": (-30, 90)}, "s d", None),  # another road comes in where it leaves
    (NET + " x>p y>p p>v", {"x": (-50, 90), "y": (-10, 90), "v": (-190, 20)}, "s d", None),
    (NET, {"b": (-90, -90)}, "s d", None), (NET, {"m": (0, -85), "b": (-30, -60)}, "s d", None),  # too long, or it comes in too far away
    # From the other side it would cross the cars that come towards it.
    (STREET, {"w": (200, 0), "p": (30, 0), "s": (12, 0), "e": (-200, 0), "b": (14, -14)}, "s d l", None),
])
def test_which_slip_roads_go_out_with_both_their_ends(tmp_path: Path, roads: str, at: dict[str, tuple[float, float]], lights: str,
                                                      reason: str | None) -> None:
    members = sorted({*"bdjmps", *(name for name in "lq" if name in roads)})
    groups = [list(members)]
    slips = [row for row in leave_forks_out(_streets(roads, at), groups, [], _map(tmp_path, lights)) if "slip_road_m" in row]
    assert [row["reason"] for row in slips] == ([] if reason is None else [reason])
    if reason == "":
        assert groups == [[name for name in members if name not in OUT]]
        assert [(row["node"], row["from"], row["nodes"], row["join"]) for row in slips] == [("m", "p", OUT, cluster_id(groups[0]))]
    elif reason is not None:
        assert groups == [members]


def test_the_two_ends_may_lie_in_two_joins(tmp_path: Path) -> None:
    groups = [[*"djps"], [*"bm"]]
    leave_forks_out(_streets(NET, {}), groups, [], _map(tmp_path, "s d"))
    assert groups == [[*"djs"], []]


def test_a_slip_road_that_leaves_in_an_earlier_join_stays(tmp_path: Path) -> None:
    groups = [[*"bdjms"]]
    (slip,) = leave_forks_out(_streets(NET, {}), groups, [[*"px"]], _map(tmp_path, "s d"))
    assert groups == [[*"bdjms"]] and slip["reason"] == "it leaves in another junction"


def test_its_ends_stay_out_of_the_joins_of_a_later_round(tmp_path: Path) -> None:
    """There only one of them may have come to a group, and the slip road would not be seen."""
    groups = [[*"djps"]]
    assert leave_forks_out(_streets("w>p p>s s>j j>e c>d d>j j>m m>o", {}), groups, [], _map(tmp_path, "s d"), gone=OUT) == []
    assert groups == [[*"djs"]]


def test_a_slip_road_is_not_put_back_where_the_lights_take_too_long() -> None:
    """It is no approach to them."""
    slip = {"node": "m", "nodes": ["m", "p"], "lights": {"s": 18.0}, "reason": "", "join": "cluster_d_j_s", "slip_road_m": 40.0}
    assert osm_network._forks_put_back([["d", "j", "s"]], {"cluster_d_j_s": 190.0}, [slip]) == {} and not slip["reason"]
