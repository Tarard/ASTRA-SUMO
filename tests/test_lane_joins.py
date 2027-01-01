from __future__ import annotations

import random
import shutil
import subprocess
from pathlib import Path

import pytest
import sumolib

from astra_sumo.core.lane_joins import (crossed_lane_connections, dead_lane_connections, lane_count_connections, lane_joins,
                                        drivable_review, lanes_without_a_way, lost_painted_turns, painted_arrows, painted_lane_connections,
                                        held_turn_connections, held_turns, parted_road_connections,
                                        reference_connections_for, roads_without_a_way_through, turns_against_osm,
                                        turns_osm_names,
                                        read_lane_net, shared_exit_connections, thin_node_shapes, undrivable_paths)

needs_sumo = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
CAR, FOOT = "passenger bus", "pedestrian"
def painted_at_random(net) -> None:
    pick = random.Random(len(net.car_links("mid")))
    for _ in range(4):
        arrows = {"mid": [set(pick.choice(["L", "T", "R", "TR", "LT", ""])) for _ in net.car_lanes("mid")]}
        painted_lane_connections(net, arrows)


RULES = (painted_at_random, crossed_lane_connections, shared_exit_connections, dead_lane_connections, lane_count_connections,
         parted_road_connections)


def _net(path: Path, edges: dict[str, tuple[str, str, list[str]]], links: list[tuple[str, int, str, int]],
         *, node_types: dict[str, str] | None = None, inside: dict[str, float] | None = None,
         shapes: dict[str, list[str]] | None = None) -> Path:
    """A net as the rules read it: edges (from, to, the classes of each lane), connections by lane, node types and
    the length of the car lane inside a node."""
    rows = []
    for edge_id, (start, end, lanes) in edges.items():
        lane_rows = "".join(
            f'<lane id="{edge_id}_{index}" index="{index}" allow="{allow}" length="100" width="3" '
            f'shape="{(shapes or {}).get(edge_id, ["0,0 100,0"] * len(lanes))[index]}"/>'
            for index, allow in enumerate(lanes))
        rows.append(f'<edge id="{edge_id}" from="{start}" to="{end}">{lane_rows}</edge>')
    for node_id, length in (inside or {}).items():
        rows.append(f'<edge id=":{node_id}_0" function="internal"><lane id=":{node_id}_0_0" index="0" '
                    f'allow="{CAR}" length="{length}" shape="0,0 1,0"/></edge>')
    nodes = {node for start, end, _ in edges.values() for node in (start, end)}
    rows += [f'<junction id="{node}" type="{(node_types or {}).get(node, "priority")}" x="0" y="0"/>' for node in sorted(nodes)]
    rows += [f'<connection from="{a}" to="{b}" fromLane="{i}" toLane="{j}" dir="s" state="M"/>' for a, i, b, j in links]
    path.write_text("<net>" + "".join(rows) + "</net>", encoding="utf-8")
    return path


def test_lanes_that_cross_into_one_road_are_connected_in_their_order(tmp_path: Path) -> None:
    edges = {"in": ("a", "j", [CAR] * 2), "out": ("j", "b", [CAR] * 4), "side": ("j", "c", [CAR])}
    crossed = [("in", 0, "out", 0), ("in", 0, "out", 2), ("in", 0, "out", 3), ("in", 1, "out", 1), ("in", 1, "side", 0)]
    file = _net(tmp_path / "n.net.xml", edges, crossed)
    net = read_lane_net(file)

    rows = crossed_lane_connections(net)

    assert [(row["from"], row["to"], row["removed"], row["added"]) for row in rows] == [
        ("in", "out", [[0, 3], [1, 1]], [[0, 1], [1, 3]])]
    # The turn into the other road stays, and a second pass finds nothing that crosses.
    assert net.car_links("in") == {0: {("out", 0), ("out", 1), ("out", 2)}, 1: {("out", 3), ("side", 0)}}
    assert crossed_lane_connections(net) == []
    assert crossed_lane_connections(read_lane_net(file), banned_turns=[("in", "out")]) == []


def test_lanes_that_spread_or_merge_without_crossing_keep_their_connections(tmp_path: Path) -> None:
    edges = {"in": ("a", "j", [CAR] * 2), "out": ("j", "b", [CAR] * 3)}
    net = _net(tmp_path / "n.net.xml", edges, [("in", 0, "out", 0), ("in", 0, "out", 1), ("in", 1, "out", 1), ("in", 1, "out", 2)])

    assert crossed_lane_connections(read_lane_net(net)) == []


def test_a_turn_back_and_lanes_that_all_lead_everywhere_are_not_reordered(tmp_path: Path) -> None:
    edges = {"in": ("a", "j", [CAR] * 2), "back": ("j", "a", [CAR] * 2), "out": ("j", "b", [CAR] * 2)}
    links = [("in", 0, "back", 1), ("in", 1, "back", 0), *(("in", i, "out", j) for i in (0, 1) for j in (0, 1))]

    assert crossed_lane_connections(read_lane_net(_net(tmp_path / "n.net.xml", edges, links))) == []


# Seen by a driver on "in" (due east): one road straight on, one to the right, one to the left.
WAYS = {"in": "0,0 100,0", "ahead": "120,0 220,0", "right": "110,-10 110,-110", "left": "110,10 110,110"}


def _approach(path: Path, lanes: int, ahead: int, links: list[tuple[int, str, int]], *, side: int = 1, node_type: str = "traffic_light",
              more: tuple[dict, list] = ({}, []), **shapes: str):
    """An approach of ``lanes`` lanes to node j. ``side`` -1 mirrors everything: left-hand traffic."""
    ways = {**WAYS, **shapes}
    edges = {"in": ("a", "j", [CAR] * lanes), "ahead": ("j", "b", [CAR] * ahead), "right": ("j", "c", [CAR]), "left": ("j", "d", [CAR]), **more[0]}

    def drawn(shape: str) -> str:
        return " ".join(f"{x},{side * float(y)}" for x, y in (point.split(",") for point in shape.split()))

    file = _net(path, edges, [("in", start, end, lane) for start, end, lane in links] + more[1], node_types={"j": node_type},
                shapes={edge: [drawn(ways.get(edge, ways["in"]))] * len(row[2]) for edge, row in edges.items()})
    if side < 0:
        file.write_text(file.read_text(encoding="utf-8").replace("<net>", '<net lefthand="true">'), encoding="utf-8")
    return read_lane_net(file)


def _ways(net) -> dict[int, list[str]]:
    return {lane: sorted(f"{to}{at}" for to, at in targets) for lane, targets in net.car_links("in").items()}


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("ahead, before, after", [
    # One lane leads into three lanes of a road, the two beside it nowhere.
    (3, {0: ["ahead0", "ahead1", "ahead2"]}, {0: ["ahead0"], 1: ["ahead1"], 2: ["ahead2"]}),
    (3, {1: ["ahead0", "ahead1", "ahead2"]}, {0: ["ahead0"], 1: ["ahead1"], 2: ["ahead2"]}),
    # One lane leads into two roads (in left-hand traffic the road "right" lies on the left, at the kerb side as well): the dead lane takes the one on its side.
    (1, {0: ["right0", "ahead0"]}, {0: ["right0"], 1: ["ahead0"], 2: []}),
    # The lane between the two moves over.
    (2, {0: ["right0", "ahead0"], 1: ["ahead1"]}, {0: ["right0"], 1: ["ahead0"], 2: ["ahead1"]}),
    # Between a lane with two roads and one with three lanes of a road, the latter gives: no turn loses its lane.
    (3, {0: ["right0", "ahead0"], 2: ["ahead1", "ahead2"]}, {0: ["ahead0", "right0"], 1: ["ahead1"], 2: ["ahead2"]}),
])
def test_a_dead_lane_takes_a_share_of_the_ways_on_near_it(tmp_path: Path, side: int, ahead: int, before: dict, after: dict) -> None:
    net = _approach(tmp_path / "n.net.xml", 3, ahead, [(lane, name[:-1], int(name[-1])) for lane, names in before.items() for name in names],
                    side=side)

    shared_exit_connections(net)

    assert _ways(net) == after


def test_the_giving_lane_keeps_a_way_that_has_room_for_both_unless_its_paint_names_another(tmp_path: Path) -> None:
    links = [(0, "right", 0), (0, "ahead", 0)]

    def dealt(painted: list[set[str]] | None) -> dict[int, list[str]]:
        net = _approach(tmp_path / "n.net.xml", 2, 2, links)
        arrows = {} if painted is None else {"in": painted}
        shared_exit_connections(net, (), arrows)
        dead_lane_connections(net, (), arrows)
        return _ways(net)

    both = {0: ["ahead0", "right0"], 1: ["ahead1"]}
    assert dealt(None) == both and dealt([{"R", "T"}, {"T"}]) == both
    assert dealt([{"R"}, {"T"}]) == {0: ["right0"], 1: ["ahead0"]}


def test_lanes_that_still_lead_nowhere_are_listed_with_their_paint(tmp_path: Path) -> None:
    net = _approach(tmp_path / "n.net.xml", 3, 1, [(1, "ahead", 0)])
    assert lanes_without_a_way(net, {"in": [set(), {"T"}, {"L"}]}) == [
        {"edge": "in", "lane": 2, "arrows": "L"}, {"edge": "in", "lane": 0, "arrows": ""}]


def test_no_share_is_dealt_across_a_forbidden_turn_or_from_connections_that_cross(tmp_path: Path) -> None:
    fan = _approach(tmp_path / "fan.net.xml", 2, 2, [(0, "ahead", 0), (0, "ahead", 1)])
    assert shared_exit_connections(fan, banned_turns=[("in", "ahead")]) == []
    crossed = _approach(tmp_path / "crossed.net.xml", 3, 1, [(0, "ahead", 0), (0, "left", 0), (1, "right", 0)])
    assert shared_exit_connections(crossed) == []


def test_the_turn_back_stays_with_the_lane_next_to_the_middle_of_the_road(tmp_path: Path) -> None:
    more = ({"back": ("j", "a", [CAR])}, [("in", 0, "back", 0)])
    net = _approach(tmp_path / "n.net.xml", 2, 1, [(0, "right", 0), (0, "ahead", 0)], more=more, back="100,5 0,5")

    shared_exit_connections(net)

    assert net.car_links("in") == {0: {("right", 0)}, 1: {("ahead", 0), ("back", 0)}}


def test_a_forbidden_turn_back_is_not_dealt_to_another_lane(tmp_path: Path) -> None:
    # The build takes the rows of a forbidden turn out of the plain files before it adds those of the rules.
    file = tmp_path / "n.net.xml"
    more = ({"back": ("j", "a", [CAR])}, [("in", 0, "back", 0)])
    net = _approach(file, 2, 1, [(0, "right", 0), (0, "ahead", 0)], more=more, back="100,5 0,5")

    shared_exit_connections(net, [("in", "back")])

    assert net.car_links("in") == {0: {("right", 0), ("back", 0)}, 1: {("ahead", 0)}}
    rows = lane_joins(file, banned_turns=[("in", "back")])
    assert [(row["to"], row["fromLane"]) for row in rows["connections"]] == [("ahead", "1")]


def test_a_lane_that_only_a_forbidden_turn_leaves_leads_nowhere(tmp_path: Path) -> None:
    # Seebahnstrasse, Zurich: netconvert gives the left lane the forbidden left turn only, and the right lane both ways on.
    file = tmp_path / "n.net.xml"
    _approach(file, 2, 1, [(0, "right", 0), (0, "ahead", 0), (1, "left", 0)])

    rows = lane_joins(file, banned_turns=[("in", "left")])

    assert [(row["to"], row["fromLane"]) for row in rows["connections"]] == [("ahead", "1")]
    assert [(row["to"], row["fromLane"]) for row in rows["removed_connections"]] == [("ahead", "0")]
    assert rows["lanes_without_a_way"]["lane_count"] == 0
    # Where the turn is allowed the lane has its way.
    assert lane_joins(file)["connections"] == []


def test_painted_arrows_decide_who_gets_a_way_on(tmp_path: Path) -> None:
    links = [(0, "right", 0), (0, "ahead", 0)]
    # A lane painted for a left turn beside one painted straight on: the network has no road on the left for it.
    left = {"in": [{"R"}, {"T"}, {"L"}]}
    net = _approach(tmp_path / "left.net.xml", 3, 1, links)
    assert [row["added"] for row in shared_exit_connections(net, (), left)] == [[[1, 0]]] and not net.car_links("in")[2]
    # At a fork without a straight lane a left arrow may bend a little.
    fork = _approach(tmp_path / "fork.net.xml", 2, 1, links)
    assert len(shared_exit_connections(fork, (), {"in": [{"R"}, {"L"}]})) == 1
    # The free lane beside is not given to a lane painted for another way either.
    free = _approach(tmp_path / "free.net.xml", 2, 2, [(0, "ahead", 0)])
    assert dead_lane_connections(free, (), {"in": [{"T"}, {"L"}]}) == []
    assert len(dead_lane_connections(free, (), {"in": [{"T"}, {"T"}]})) == 1
    # Where one road just goes on, without a signal, its arrows speak of the next junction.
    passing = _approach(tmp_path / "passing.net.xml", 2, 2, [(0, "ahead", 0)], node_type="priority")
    assert len(dead_lane_connections(passing, (), {"in": [{"T"}, {"L"}]})) == 1


@pytest.mark.parametrize("side", [1, -1])
def test_the_lanes_of_an_approach_lead_where_they_are_painted(tmp_path: Path, side: int) -> None:
    # Painted from lane 0 at the kerb: kerb side, straight on, straight on, far side. ``side`` -1 is left-hand traffic.
    near, far = ("R", "L") if side > 0 else ("L", "R")
    painted = {"in": [{near}, {"T"}, {"T"}, {far}]}
    net = _approach(tmp_path / "n.net.xml", 4, 2, [(0, "right", 0), (0, "ahead", 0), (1, "ahead", 1), (2, "left", 0)], side=side)

    rows = painted_lane_connections(net, painted)

    assert _ways(net) == {0: ["right0"], 1: ["ahead0"], 2: ["ahead1"], 3: ["left0"]}
    assert {row["to"]: row["removed"] for row in rows} == {"ahead": [[0, 0], [1, 1]], "left": [[2, 0]]}
    assert painted_lane_connections(net, painted) == []


def test_paint_is_followed_only_where_it_is_plain(tmp_path: Path) -> None:
    links = [(0, "right", 0), (0, "ahead", 0)]

    def changed(painted: list[set[str]], *, ahead: int = 2, **options) -> bool:
        net = _approach(tmp_path / "n.net.xml", len(painted), ahead, links, **options)
        return bool(painted_lane_connections(net, {"in": painted}))

    assert changed([{"R"}, {"T"}, {"T"}])
    assert not changed([{"R"}, {"T"}, set()])  # a lane without an arrow
    assert not changed([{"T"}, {"R"}, {"T"}])  # painted so that the ways cross
    assert not changed([{"R"}, {"T"}, {"T"}], ahead=1)  # the road ahead has no second lane
    assert not changed([{"R"}, {"T"}, {"T"}], right="110,10 110,110")  # two ways on, but none to the right
    fed = ({"cross": ("e", "j", [CAR])}, [("cross", 0, "ahead", 1)])
    assert changed([{"R"}, {"T"}, {"T"}], more=fed) and not changed([{"R"}, {"T"}, {"T"}], more=fed, node_type="priority")
    net = _approach(tmp_path / "n.net.xml", 3, 2, links)
    assert painted_lane_connections(net, {"in": [{"R"}, {"T"}, {"T"}]}, banned_turns=[("in", "right")]) == []


@pytest.mark.parametrize("barred", [True, False])
def test_paint_does_not_take_the_last_way_into_a_lane_that_cars_may_not_change_into(tmp_path: Path, barred: bool) -> None:
    # Adlergestell, Berlin (way 318210358, turn:lanes=left|none|none|none): the left lane also goes straight on, into the
    # turning lane of the next junction. Lines on the road ahead (change:lanes) keep all others out of that lane.
    links = [(0, "ahead", 0), (1, "ahead", 1), (2, "ahead", 2), (3, "ahead", 3), (3, "left", 0)]
    _approach(tmp_path / "n.net.xml", 4, 4, links)
    file = tmp_path / "n.net.xml"
    if barred:
        file.write_text(file.read_text(encoding="utf-8").replace(
            '<lane id="ahead_2" ', '<lane id="ahead_2" changeLeft="authority" '), encoding="utf-8")
    net = read_lane_net(file)

    rows = painted_lane_connections(net, {"in": [set(), set(), set(), {"L"}]})

    assert bool(rows) != barred
    assert _ways(net)[3] == (["ahead3", "left0"] if barred else ["left0"])
    assert net.undone == (["in"] if barred else [])


def test_paint_is_followed_where_a_painted_side_has_no_road_or_two_ways_share_one(tmp_path: Path) -> None:
    links = [(0, "right", 0), (0, "ahead", 0)]
    net = _approach(tmp_path / "n.net.xml", 3, 2, links)
    # No road to the left: the lane painted for it is left to the rules for lanes that lead nowhere.
    assert painted_lane_connections(net, {"in": [{"R"}, {"T"}, {"L"}]}) and _ways(net) == {0: ["right0"], 1: ["ahead0"], 2: []}
    # Willy-Brandt-Strasse, Hamburg (way 142954643): the middle lane went straight on as well as left.
    fork = ({"left": ("j", "c", [CAR] * 2), "back": ("j", "d", [CAR])}, [("in", 2, "back", 0)])
    links = [(0, "ahead", 0), (1, "left", 0), (1, "ahead", 1), (2, "left", 1)]
    net = _approach(tmp_path / "m.net.xml", 3, 2, links, more=fork, left="100,10 100,110", back="95,10 40,110")
    assert painted_lane_connections(net, {"in": [{"T"}, {"T"}, {"L"}]})
    assert _ways(net) == {0: ["ahead0"], 1: ["ahead1"], 2: ["back0", "left1"]}


def test_paint_is_followed_where_all_lanes_go_on_as_well(tmp_path: Path) -> None:
    links = [(0, "right", 0), (0, "ahead", 0), (1, "ahead", 1)]
    painted = {"in": [{"R"}, {"T"}]}
    net = _approach(tmp_path / "n.net.xml", 2, 2, links)
    assert len(painted_lane_connections(net, painted)) == 1 and _ways(net) == {0: ["right0"], 1: ["ahead1"]}


def test_painted_lanes_handle_a_gap_in_the_middle_as_in_hamburg(tmp_path: Path) -> None:
    # Neuer Jungfernstieg, Hamburg (way 141050980): left|left|none|right|right, two ways on (-80 deg and +34 deg).
    more = ({"right": ("j", "c", [CAR] * 2), "left": ("j", "d", [CAR] * 3)}, [])
    links = [(0, "right", 1), (1, "left", 0), (2, "left", 1), (3, "left", 2)]
    painted = {"in": [{"R"}, {"R"}, set(), {"L"}, {"L"}]}
    net = _approach(tmp_path / "hh.net.xml", 5, 1, links, more=more, right="110,-10 127,-108", left="110,10 193,66")

    rows = painted_lane_connections(net, painted)

    assert _ways(net) == {0: ["right0"], 1: ["right1"], 2: ["left0"], 3: ["left1"], 4: ["left2"]}
    assert {row["to"] for row in rows} == {"right", "left"}
    assert painted_lane_connections(net, painted) == []

    # If the left road has only two lanes, the middle lane cannot keep its way without crossing or losing it.
    narrow = ({"right": ("j", "c", [CAR] * 2), "left": ("j", "d", [CAR] * 2)}, [])
    stuck = _approach(tmp_path / "narrow.net.xml", 5, 1, [(0, "right", 1), (1, "left", 0), (2, "left", 1)],
                      more=narrow, right="110,-10 127,-108", left="110,10 193,66")
    assert painted_lane_connections(stuck, painted) == []

    # Where a third road goes straight on and no painted lane claims it, an empty middle lane takes it safely.
    three = _approach(tmp_path / "three.net.xml", 3, 1, [(0, "right", 0), (0, "ahead", 0), (0, "left", 0)])
    assert len(painted_lane_connections(three, {"in": [{"R"}, set(), {"L"}]})) == 2
    assert _ways(three) == {0: ["right0"], 1: ["ahead0"], 2: ["left0"]}


def test_an_unpainted_lane_stays_untouched_when_straight_on_is_not_free(tmp_path: Path) -> None:
    # Lane 2 has no arrow and already turns left; lanes 0 and 1 follow their arrows while lane 2 keeps its turn.
    kept = _approach(tmp_path / "kept.net.xml", 3, 1, [(0, "right", 0), (0, "ahead", 0), (2, "left", 0)])
    assert len(painted_lane_connections(kept, {"in": [{"R"}, {"T"}, set()]})) == 1
    assert _ways(kept) == {0: ["right0"], 1: ["ahead0"], 2: ["left0"]}

    # Lane 2 has no arrow and no way, while painted lane 1 claims straight on: lane 2 stays untouched despite a free lane.
    claimed = _approach(tmp_path / "claimed.net.xml", 3, 2, [(0, "right", 0), (1, "ahead", 0)])
    assert painted_lane_connections(claimed, {"in": [{"R"}, {"T"}, set()]}) == []
    assert _ways(claimed) == {0: ["right0"], 1: ["ahead0"], 2: []}

    # Without a straight-on road, a dead empty lane between two painted turns stays untouched.
    more = ({"right": ("j", "c", [CAR] * 2), "left": ("j", "d", [CAR] * 2)}, [])
    no_straight = _approach(tmp_path / "no_straight.net.xml", 3, 1, [(0, "right", 0), (2, "left", 1)], more=more)
    assert painted_lane_connections(no_straight, {"in": [{"R"}, set(), {"L"}]}) == []
    assert _ways(no_straight) == {0: ["right0"], 1: [], 2: ["left1"]}


@pytest.mark.parametrize("side", [1, -1])
def test_painted_lanes_handle_an_empty_value_at_the_edge(tmp_path: Path, side: int) -> None:
    near, far = ("R", "L") if side > 0 else ("L", "R")
    # Empty lane at the kerb, dead: takes straight on, painted lane takes the far turn.
    kerb_dead = _approach(tmp_path / "kd.net.xml", 2, 1, [(1, "ahead", 0), (1, "left", 0)], side=side)
    assert len(painted_lane_connections(kerb_dead, {"in": [set(), {far}]})) == 1
    assert _ways(kerb_dead) == {0: ["ahead0"], 1: ["left0"]}

    # Empty lane at the kerb holding both ways while the painted turn lane is dead: keeps straight on, drops the full turn.
    kerb_both = _approach(tmp_path / "kb.net.xml", 2, 1, [(0, "ahead", 0), (0, "left", 0)], side=side)
    assert len(painted_lane_connections(kerb_both, {"in": [set(), {far}]})) == 1
    assert _ways(kerb_both) == {0: ["ahead0"], 1: ["left0"]}

    # Empty lane at the middle edge, dead: takes straight on beside a painted kerb turn.
    middle_dead = _approach(tmp_path / "md.net.xml", 2, 1, [(0, "right", 0), (0, "ahead", 0)], side=side)
    assert len(painted_lane_connections(middle_dead, {"in": [{near}, set()]})) == 1
    assert _ways(middle_dead) == {0: ["right0"], 1: ["ahead0"]}

    # A banned turn leaves the approach untouched.
    banned = _approach(tmp_path / "ban.net.xml", 2, 1, [(0, "ahead", 0), (0, "left", 0)], side=side)
    assert painted_lane_connections(banned, {"in": [set(), {far}]}, banned_turns=[("in", "left")]) == []


def test_arrows_are_read_for_the_car_lanes_of_the_edge_in_its_direction(tmp_path: Path) -> None:
    osm = tmp_path / "extract.osm"
    osm.write_text(
        '<osm><way id="77"><tag k="oneway" v="yes"/><tag k="turn:lanes" v="left;through|through||right"/>'
        '<tag k="vehicle:lanes" v="||no|"/></way>'
        '<way id="78"><tag k="turn:lanes:forward" v="left|merge_to_left"/><tag k="turn:lanes:backward" v="through|right|right"/></way></osm>',
        encoding="utf-8")
    edges = {"77#1": ("a", "b", [CAR, "bus", CAR, CAR]), "78": ("b", "c", [CAR] * 2), "-78": ("c", "b", [CAR] * 2)}
    net = read_lane_net(_net(tmp_path / "n.net.xml", edges, []))

    # From lane 0 at the kerb, without the bus lane; a merge arrow names no way; two car lanes cannot take three arrows.
    assert painted_arrows(osm, net) == {"77#1": [{"R"}, {"T"}, {"L", "T"}], "78": [set(), {"L"}]}


def test_a_painted_approach_with_another_number_of_lanes_is_named_where_cars_have_a_choice(tmp_path: Path) -> None:
    osm = tmp_path / "extract.osm"
    osm.write_text('<osm><way id="5"><tag k="oneway" v="yes"/><tag k="turn:lanes" v="left|through|right"/></way></osm>', encoding="utf-8")
    edges = {"5": ("a", "j", [CAR] * 2), "x": ("j", "b", [CAR]), "y": ("j", "c", [CAR])}
    unread: list[dict] = []
    net = read_lane_net(_net(tmp_path / "n.net.xml", edges, [("5", 0, "x", 0), ("5", 1, "y", 0)], shapes={
        "5": ["0,0 100,0"] * 2, "x": ["120,0 220,0"], "y": ["110,10 110,110"]}))
    assert painted_arrows(osm, net, unread) == {} and unread == [{"edge": "5", "painted_lanes": 3, "car_lanes": 2}]
    unread.clear()
    one_way_on = read_lane_net(_net(tmp_path / "m.net.xml", edges, [("5", 0, "x", 0)]))
    assert painted_arrows(osm, one_way_on, unread) == {} and unread == []


def test_a_lane_painted_for_two_turns_that_leads_into_one_is_counted_as_lost(tmp_path: Path) -> None:
    painted = {"in": [{"R", "T"}, {"T"}, {"L"}]}
    kept = _approach(tmp_path / "kept.net.xml", 3, 2, [(0, "right", 0), (0, "ahead", 0), (1, "ahead", 1), (2, "left", 0)])
    assert lost_painted_turns(kept, painted) == {"lane_count": 1, "lost_count": 0, "rows": [], "approaches_without_a_clear_match": 0}
    lost = _approach(tmp_path / "lost.net.xml", 3, 2, [(0, "right", 0), (1, "ahead", 1), (2, "left", 0)])
    assert lost_painted_turns(lost, painted)["rows"] == [{"edge": "in", "lane": 0, "painted": "RT", "lost": "T"}]
    # A painted turn without a road in the network is no loss of the lane.
    no_right = _approach(tmp_path / "none.net.xml", 3, 2, [(0, "ahead", 0), (1, "ahead", 1), (2, "left", 0)])
    assert lost_painted_turns(no_right, painted)["lane_count"] == 0
    # Oberbaumbruecke, Hamburg (way 142944258): straight on and slightly left, 1 and 29 degrees. Which road an arrow names is
    # a matter of their order, not of the angle alone.
    slight = _approach(tmp_path / "slight.net.xml", 3, 2, [(0, "ahead", 0), (1, "left", 0), (2, "left", 0)], left="110,10 197,58")
    assert lost_painted_turns(slight, {"in": [{"T"}, {"L", "T"}, {"L"}]})["rows"] == [{"edge": "in", "lane": 1, "painted": "LT", "lost": "T"}]
    # The rule mends what the count names.
    assert painted_lane_connections(lost, painted) and lost_painted_turns(lost, painted)["lost_count"] == 0


def test_at_a_signal_a_lane_that_another_road_feeds_is_free_for_a_dead_lane(tmp_path: Path) -> None:
    more = ({"cross": ("e", "j", [CAR])}, [("cross", 0, "ahead", 0)])
    at_signal, without = (_approach(tmp_path / f"{kind}.net.xml", 2, 2, [(1, "ahead", 1)], more=more, node_type=kind)
                          for kind in ("traffic_light", "priority"))
    assert [(row["from_lane"], row["to_lane"]) for row in dead_lane_connections(at_signal)] == [(0, 0)]
    assert dead_lane_connections(without) == []


def test_the_free_lane_is_not_taken_across_the_turn_of_the_lane_beside(tmp_path: Path) -> None:
    # Lane 0 goes straight on and to the left: a straight connection from lane 1 would cross that left turn.
    net = _approach(tmp_path / "n.net.xml", 2, 2, [(0, "ahead", 0), (0, "left", 0)])
    assert dead_lane_connections(net) == []


def test_a_dead_lane_beside_a_lane_that_goes_on_gets_the_free_lane_next_to_that_lanes_target(tmp_path: Path) -> None:
    edges = {"in": ("a", "j", [CAR] * 3), "out": ("j", "b", [CAR] * 3), "side": ("j", "c", [CAR])}
    net = read_lane_net(_net(tmp_path / "n.net.xml", edges, [("in", 1, "out", 1), ("in", 2, "out", 2), ("in", 2, "side", 0)]))

    rows = dead_lane_connections(net)

    assert [(row["node"], row["from"], row["from_lane"], row["to"], row["to_lane"]) for row in rows] == [("j", "in", 0, "out", 0)]
    # The connection is part of the view now: a second pass finds no dead lane.
    assert dead_lane_connections(net) == []


def test_a_dead_lane_is_left_alone_when_the_free_lane_is_fed_or_the_turn_is_forbidden(tmp_path: Path) -> None:
    edges = {"in": ("a", "j", [CAR] * 3), "out": ("j", "b", [CAR] * 3), "ramp": ("r", "j", [CAR])}
    fed = _net(tmp_path / "fed.net.xml", edges, [("in", 1, "out", 1), ("in", 2, "out", 2), ("ramp", 0, "out", 0)])
    assert dead_lane_connections(read_lane_net(fed)) == []

    free = _net(tmp_path / "free.net.xml", edges, [("in", 1, "out", 1), ("in", 2, "out", 2)])
    assert dead_lane_connections(read_lane_net(free), banned_turns=[("in", "out")]) == []
    assert len(dead_lane_connections(read_lane_net(free))) == 1


def test_a_lane_beside_the_one_that_turns_around_gets_no_turn_of_its_own(tmp_path: Path) -> None:
    # The road ends at j: the left lane turns back into the other direction, the right lane leads nowhere.
    edges = {"in": ("a", "j", [CAR] * 2), "back": ("j", "a", [CAR] * 2)}
    net = read_lane_net(_net(tmp_path / "n.net.xml", edges, [("in", 1, "back", 1)]))

    assert dead_lane_connections(net) == []


def test_a_lane_only_buses_use_is_neither_dead_nor_a_free_lane(tmp_path: Path) -> None:
    edges = {"in": ("a", "j", ["bus", CAR, CAR]), "out": ("j", "b", ["bus", CAR, CAR])}
    net = read_lane_net(_net(tmp_path / "n.net.xml", edges, [("in", 1, "out", 1), ("in", 2, "out", 2)]))

    assert dead_lane_connections(net) == []


def test_an_ending_lane_merges_into_its_neighbours_lane_and_a_new_lane_gets_a_feeder(tmp_path: Path) -> None:
    drop = {"in": ("a", "j", [CAR] * 3), "out": ("j", "b", [CAR] * 2)}
    rows = lane_count_connections(read_lane_net(_net(tmp_path / "drop.net.xml", drop, [("in", 0, "out", 0), ("in", 1, "out", 1)])))
    assert [(row["merges"], row["feeders"], row["zipper"]) for row in rows] == [([[2, 1]], [], True)]

    gain = {"in": ("a", "j", [CAR] * 2), "out": ("j", "b", [CAR] * 3)}
    rows = lane_count_connections(read_lane_net(_net(tmp_path / "gain.net.xml", gain, [("in", 0, "out", 0), ("in", 1, "out", 1)])))
    assert [(row["merges"], row["feeders"], row["zipper"]) for row in rows] == [([], [[1, 2]], False)]


def test_two_lanes_that_end_or_begin_side_by_side_all_get_their_connection(tmp_path: Path) -> None:
    drop = {"in": ("a", "j", [CAR] * 4), "out": ("j", "b", [CAR] * 2)}
    rows = lane_count_connections(read_lane_net(_net(tmp_path / "drop.net.xml", drop, [("in", 2, "out", 0), ("in", 3, "out", 1)])))
    assert rows[0]["merges"] == [[1, 0], [0, 0]]

    gain = {"in": ("a", "j", [CAR] * 2), "out": ("j", "b", [CAR] * 4)}
    rows = lane_count_connections(read_lane_net(_net(tmp_path / "gain.net.xml", gain, [("in", 0, "out", 0), ("in", 1, "out", 1)])))
    assert rows[0]["feeders"] == [[1, 2], [1, 3]]


def test_a_lane_drop_is_no_zipper_where_a_path_or_a_signal_is_and_no_rule_where_a_road_joins(tmp_path: Path) -> None:
    drop = {"in": ("a", "j", [CAR] * 3), "out": ("j", "b", [CAR] * 2)}
    links = [("in", 0, "out", 0), ("in", 1, "out", 1)]
    with_path = _net(tmp_path / "path.net.xml", {**drop, "path": ("p", "j", [FOOT])}, links)
    assert [(row["merges"], row["zipper"]) for row in lane_count_connections(read_lane_net(with_path))] == [([[2, 1]], False)]

    signalised = _net(tmp_path / "tls.net.xml", drop, links, node_types={"j": "traffic_light"})
    assert [row["zipper"] for row in lane_count_connections(read_lane_net(signalised))] == [False]

    with_road = _net(tmp_path / "road.net.xml", {**drop, "ramp": ("r", "j", [CAR])}, [*links, ("ramp", 0, "out", 0)])
    assert lane_count_connections(read_lane_net(with_road)) == []


def test_both_directions_of_one_road_count_as_carriageways_that_pass_the_node(tmp_path: Path) -> None:
    edges = {"ab": ("a", "j", [CAR] * 2), "bc": ("j", "c", [CAR]), "cb": ("c", "j", [CAR]), "ba": ("j", "a", [CAR] * 2)}
    net = read_lane_net(_net(tmp_path / "n.net.xml", edges, [("ab", 0, "bc", 0), ("cb", 0, "ba", 0)]))

    rows = lane_count_connections(net)

    assert {(row["from"], row["to"]): (row["merges"], row["feeders"]) for row in rows} == {
        ("ab", "bc"): ([[1, 0]], []), ("cb", "ba"): ([], [[0, 1]])}


BUS = "bus"
# A bus lane begins between the car lanes of "bus": the lane right of it is the only one that turns right.
PARTED = {"in": ("a", "j", [CAR] * 3), "parted": ("j", "k", [CAR, BUS, CAR, CAR]), "right": ("k", "r", [CAR]),
          "ahead": ("k", "b", [CAR] * 2)}
PARTED_LINKS = [("in", 0, "parted", 1), ("in", 1, "parted", 2), ("in", 2, "parted", 3), ("parted", 0, "right", 0),
                ("parted", 2, "ahead", 0), ("parted", 3, "ahead", 1)]


def _drivable(net, start: str) -> set[tuple[str, ...]]:
    """Every row of roads a car can follow from ``start``, changing lane only between car lanes side by side."""
    def beside(edge: str, lane: int) -> set[int]:
        cars, group = set(net.car_lanes(edge)), {lane}
        while more := {at + step for at in group for step in (-1, 1)} & cars - group:
            group |= more
        return group

    found, todo = set(), [((start,), set(net.car_lanes(start)))]
    while todo:
        path, lanes = todo.pop()
        found.add(path)
        onward: dict[str, set[int]] = {}
        for lane in lanes:
            for to_edge, to_lane in net.car_links(path[-1])[lane]:
                onward.setdefault(to_edge, set()).update(beside(to_edge, to_lane))
        todo += [((*path, to_edge), reached) for to_edge, reached in onward.items() if to_edge not in path]
    return found


def test_a_turn_behind_a_bus_lane_that_begins_between_the_car_lanes_can_be_driven(tmp_path: Path) -> None:
    net = read_lane_net(_net(tmp_path / "n.net.xml", PARTED, PARTED_LINKS))
    way = ("in", "parted", "right")
    # Both turns are there, and no lane carries a car through them.
    assert undrivable_paths(net) == [way] and way not in _drivable(net, "in")

    dead_lane_connections(net)

    assert net.car_links("in")[0] == {("parted", 0)}
    assert undrivable_paths(net) == [] and way in _drivable(net, "in")


def test_a_turn_lane_that_begins_beyond_a_bus_lane_is_fed_across_it(tmp_path: Path) -> None:
    edges = {**PARTED, "in": ("a", "j", [BUS, CAR, CAR])}
    links = [("in", 0, "parted", 1), ("in", 1, "parted", 2), ("in", 2, "parted", 3), *PARTED_LINKS[3:]]
    net = read_lane_net(_net(tmp_path / "n.net.xml", edges, links))
    assert undrivable_paths(net) == [("in", "parted", "right")]

    lane_count_connections(net)

    assert net.car_links("in")[1] == {("parted", 0), ("parted", 2)} and ("in", "parted", "right") in _drivable(net, "in")


def test_a_road_fed_on_one_side_of_a_closed_lane_is_fed_on_the_other_side_too(tmp_path: Path) -> None:
    # Messeweg, Brunswick: a cycle lane between two car lanes, and side streets that lead into one of them only.
    edges = {"in": ("a", "j", [CAR] * 2), "side": ("s", "j", [CAR]), "mid": ("j", "k", [CAR, BUS, CAR]), "right": ("k", "r", [CAR]),
             "left": ("k", "l", [CAR])}
    links = [("in", 0, "mid", 2), ("side", 0, "mid", 0), ("mid", 0, "right", 0), ("mid", 2, "left", 0)]
    file = _net(tmp_path / "n.net.xml", edges, links)
    net = read_lane_net(file)

    rows = parted_road_connections(net)

    assert {(row["from"], row["from_lane"], row["to_lane"]) for row in rows} == {("in", 0, 0), ("side", 0, 2)}
    assert undrivable_paths(net) == [] and net.car_links("in") == {0: {("mid", 0), ("mid", 2)}, 1: set()}
    # Nothing leads to a turn that is forbidden anyway.
    assert [row["from"] for row in parted_road_connections(read_lane_net(file), [("mid", "right")])] == ["side"]


def test_a_turn_that_only_a_closed_lane_has_goes_to_the_car_lane_beside_it(tmp_path: Path) -> None:
    # Limmatstrasse, Zurich: the left lane is for buses and trams, and netconvert gives it all the ways on.
    edges = {"in": ("a", "j", [CAR, BUS]), "ahead": ("j", "b", [CAR, BUS]), "right": ("j", "c", [CAR]), "left": ("j", "d", [CAR])}
    file = _net(tmp_path / "n.net.xml", edges, [("in", 1, "ahead", 1), ("in", 1, "right", 0), ("in", 1, "left", 0)])
    # A turn that a connection with its own rights leaves to bicycles is forbidden to cars.
    text = file.read_text(encoding="utf-8")
    file.write_text(text.replace('to="left" fromLane="1"', 'to="left" allow="bicycle" fromLane="1"'), encoding="utf-8")
    net = read_lane_net(file)
    assert held_turns(net) == [("in", "ahead"), ("in", "right")] and held_turns(net, [("in", "right")]) == [("in", "ahead")]
    assert drivable_review(net, net)["turns_held_by_closed_lanes_count"] == 2

    held_turn_connections(net)

    assert net.car_links("in") == {0: {("ahead", 0), ("right", 0)}} and held_turns(net) == []
    assert {(row["to"], row["fromLane"], row["toLane"]) for row in lane_joins(file)["connections"]} == {("ahead", "0", "0"), ("right", "0", "0")}


@pytest.mark.parametrize("here, there, opened", [
    # Boulevard Roosevelt, Luxembourg: no arrows, and the street goes straight on.
    ({"name": "Boulevard", "cycleway:right": "lane"}, {"name": "Boulevard"}, True),
    ({"ref": "N 50;N 4"}, {"ref": "N 50"}, True),
    ({"name": "Boulevard"}, {"name": "Rue"}, False),
    ({}, {}, False),
    # The arrows of the car lanes decide where there are any, whatever the street is called.
    ({"turn:lanes": "left|through"}, {}, True),
    ({"name": "Street", "turn:lanes": "left|right"}, {"name": "Street"}, False),
    # Osakaallee, Hamburg: the last arrow is that of the cycle lane at the kerb.
    ({"turn:lanes": "left|through|right", "cycleway:right": "lane"}, {}, True),
    ({"turn:lanes": "left|right|through", "cycleway:right": "lane"}, {}, False),
    ({"turn:lanes": "left|through|right"}, {}, False),
])
def test_a_turn_nobody_needs_is_opened_only_where_osm_shows_it_is_for_cars(tmp_path: Path, here: dict, there: dict, opened: bool) -> None:
    # Cars have a way on to the right, and "ahead" is entered from "side" as well: a bus lane's turn may be for buses only.
    edges = {"7": ("a", "j", ["bicycle", CAR, CAR]), "8": ("j", "b", [CAR]), "9": ("j", "c", [CAR]), "6": ("s", "j", [CAR])}
    file = _net(tmp_path / "n.net.xml", edges, [("7", 0, "8", 0), ("7", 1, "9", 0), ("6", 0, "8", 0)],
                shapes={"7": [WAYS["in"]] * 3, "8": [WAYS["ahead"]], "9": [WAYS["right"]], "6": [WAYS["in"]]})
    osm = tmp_path / "in.osm.xml"
    osm.write_text("<osm>" + "".join(
        f'<way id="{way}"><nd ref="1"/><nd ref="2"/><tag k="oneway" v="yes"/><tag k="lanes" v="2"/>'
        + "".join(f'<tag k="{key}" v="{value}"/>' for key, value in tags.items()) + "</way>" for way, tags in (("7", here), ("8", there)))
        + "</osm>", encoding="utf-8")
    net = read_lane_net(file)

    assert turns_osm_names(net, [("7", "8")], osm) == ({("7", "8")} if opened else set())
    held_turn_connections(net, (), osm)
    assert held_turns(net) == ([] if opened else [("7", "8")])
    # Without the map there is no evidence, and where cars need the turn none is asked for.
    assert held_turn_connections(read_lane_net(file)) == []
    alone = read_lane_net(_net(tmp_path / "alone.net.xml", edges, [("7", 0, "8", 0), ("7", 1, "9", 0)]))
    assert len(held_turn_connections(alone, (), osm)) == 1


def test_no_new_turn_is_given_where_a_restriction_speaks_of_the_road(tmp_path: Path) -> None:
    # TAVF Hamburg: only_right_turn, except=bicycle. The cycle lane leads straight on, and its connection does not say why.
    edges = {"7#0": ("a", "j", [CAR, "bicycle"]), "8": ("j", "b", [CAR]), "-9#1": ("j", "c", [CAR]), "5": ("j", "d", [CAR])}
    file = _net(tmp_path / "n.net.xml", edges, [("7#0", 1, "8", 0), ("7#0", 1, "-9#1", 0), ("7#0", 1, "5", 0)])

    def given(*relations: tuple[str, str]) -> set[str]:
        osm = tmp_path / "in.osm.xml"
        osm.write_text("<osm>" + "".join(
            f'<relation id="{at}"><member type="way" ref="7" role="from"/><member type="node" ref="1" role="via"/>'
            f'<member type="way" ref="{to}" role="to"/><tag k="type" v="restriction"/><tag k="restriction" v="{kind}"/>'
            f'<tag k="except" v="bicycle"/></relation>' for at, (kind, to) in enumerate(relations)) + "</osm>", encoding="utf-8")
        assert len(turns_against_osm(read_lane_net(file), osm)) == 3 - len(result := {
            row["to"] for row in lane_joins(file, osm_file=osm)["connections"]})
        return result

    assert given() == {"8", "-9#1", "5"}
    assert given(("only_right_turn", "9")) == {"-9#1"}
    assert given(("no_left_turn", "5")) == {"8", "-9#1"}


def test_a_road_left_with_its_turn_back_gets_its_ways_on_from_the_vehicle_build(tmp_path: Path) -> None:
    # Schröderstiftstraße, Hamburg: no_left_turn into a service road, except=emergency.
    edges = {"7#1": ("a", "j", [CAR] * 2), "-7#1": ("j", "a", [CAR] * 2), "8#0": ("j", "b", [CAR] * 2), "-9": ("j", "c", [CAR])}
    file = _net(tmp_path / "n.net.xml", edges, [("7#1", 1, "-7#1", 1)])
    reference = tmp_path / "reference.con.xml"
    reference.write_text('<connections><connection from="7" to="8" fromLane="0" toLane="0"/><connection from="7" to="8" fromLane="1" toLane="1"/>'
                         '<connection from="7" to="-9" fromLane="0" toLane="0"/><connection from="7" to="5" fromLane="1" toLane="0" allow="emergency"/>'
                         '</connections>', encoding="utf-8")
    net = read_lane_net(file)

    reference_connections_for(net, reference, [("7#1", "-9")])

    assert net.car_links("7#1") == {0: {("8#0", 0)}, 1: {("8#0", 1), ("-7#1", 1)}}
    # A road that has a way on is left as it is, whatever the other build says.
    assert reference_connections_for(net, reference) == []
    rows = lane_joins(file, reference_connections=reference)
    assert {(row["from"], row["to"]) for row in rows["connections"]} == {("7#1", "8#0"), ("7#1", "-9")}


def test_main_roads_without_a_way_through_are_named(tmp_path: Path) -> None:
    edges = {"in": ("a", "j", [CAR]), "mid": ("j", "k", [CAR]), "back": ("k", "j", [CAR]), "out": ("k", "b", [CAR]), "side": ("s", "k", [CAR])}
    links = [("in", 0, "mid", 0), ("mid", 0, "back", 0), ("side", 0, "out", 0)]

    def faults(links: list, road_class: str = "primary") -> dict[str, str]:
        file = _net(tmp_path / "n.net.xml", edges, links, shapes={name: ["100,0 0,0" if name == "back" else "0,0 100,0"] for name in edges})
        file.write_text(file.read_text(encoding="utf-8").replace("<edge ", f'<edge type="highway.{road_class}" '), encoding="utf-8")
        return {row["edge"]: row["fault"] for row in roads_without_a_way_through(read_lane_net(file))}

    # The turn back at k is no way on, and "back" leads nowhere either: j has no road out.
    assert faults(links) == {"mid": "no way out", "in": "no way to an exit", "back": "no way in"}
    assert faults(links, "residential") == {}
    # Ends of the network are no fault, and neither is a turn back beside a way on.
    assert faults([*links, ("mid", 0, "out", 0), ("back", 0, "mid", 0)]) == {"back": "no way in"}


def test_a_change_that_puts_a_turn_out_of_reach_is_undone_and_named(tmp_path: Path) -> None:
    # The dead lane beyond the bus lane could take "ahead" from the lane that has two ways: nobody arrives there.
    edges = {"in": ("a", "j", [CAR]), "mid": ("j", "k", [CAR, BUS, CAR]), "right": ("k", "r", [CAR]), "ahead": ("k", "b", [CAR])}
    links = [("in", 0, "mid", 0), ("mid", 0, "right", 0), ("mid", 0, "ahead", 0)]
    net = read_lane_net(_net(tmp_path / "n.net.xml", edges, links, shapes={name: [WAYS[name if name in WAYS else "in"]] * len(row[2])
                                                                          for name, row in edges.items()}))

    assert shared_exit_connections(net) == [] and net.undone == ["mid"]
    assert net.car_links("mid") == {0: {("right", 0), ("ahead", 0)}, 2: set()}


def test_a_path_of_any_length_that_a_change_would_cut_is_kept(tmp_path: Path) -> None:
    # Six roads in a row with a bus lane between their car lanes: cars from "in" stay on its right all the way.
    middle = [f"m{at}" for at in range(6)]
    edges = {"in": ("a", "n0", [CAR]), **{name: (f"n{at}", f"n{at + 1}", [CAR, BUS, CAR]) for at, name in enumerate(middle)},
             "right": ("n6", "r", [CAR]), "ahead": ("n6", "b", [CAR])}
    links = [("in", 0, "m0", 0), *((one, lane, two, lane) for one, two in zip(middle, middle[1:]) for lane in (0, 2)),
             ("m5", 0, "right", 0), ("m5", 0, "ahead", 0)]
    net = read_lane_net(_net(tmp_path / "n.net.xml", edges, links, shapes={name: [WAYS[name if name in WAYS else "in"]] * len(row[2])
                                                                          for name, row in edges.items()}))
    way = ("in", *middle, "ahead")
    assert way in _drivable(net, "in")

    shared_exit_connections(net)

    assert way in _drivable(net, "in") and net.undone == ["m5"]
    net.links["m5"] = {0: {("right", 0)}, 2: {("ahead", 0)}}
    assert way in undrivable_paths(net)


def test_the_review_names_lost_turns_and_paths_no_lane_carries_through(tmp_path: Path) -> None:
    opened = {**PARTED, "parted": ("j", "k", [CAR] * 4)}
    before = read_lane_net(_net(tmp_path / "before.net.xml", opened, PARTED_LINKS))
    assert drivable_review(before, before)["status"] == "no_effect"
    after = read_lane_net(_net(tmp_path / "after.net.xml", PARTED, PARTED_LINKS[:4]))

    review = drivable_review(before, after)
    assert (review["lost_turns"], review["undrivable_paths"]) == ([["parted", "ahead"]], [["in", "parted", "right"]])
    # A turn that OSM forbids is no loss.
    assert drivable_review(before, after, [("parted", "ahead")])["lost_turn_count"] == 0


def test_no_rule_takes_a_drivable_path_away(tmp_path: Path) -> None:
    """Random small networks of an approach, a middle road and three ways on, with bus lanes anywhere."""
    pick = random.Random(7)
    for case in range(400):
        width = {name: pick.randint(1, 4) for name in ("in", "mid", "right", "ahead", "left")}
        ends = {"in": ("a", "j"), "mid": ("j", "k"), "right": ("k", "r"), "ahead": ("k", "b"), "left": ("k", "l")}
        edges = {name: (*ends[name], [pick.choice([CAR, CAR, CAR, BUS]) for _ in range(width[name])]) for name in width}
        links = {(one, pick.randrange(width[one]), two, pick.randrange(width[two]))
                 for one, two in (("in", "mid"), ("mid", "right"), ("mid", "ahead"), ("mid", "left")) for _ in range(pick.randint(1, 4))}
        file = _net(tmp_path / f"{case}.net.xml", edges, sorted(links), node_types={"k": pick.choice(["priority", "traffic_light"])},
                    shapes={name: [WAYS.get(name, WAYS["in"])] * width[name] for name in width})
        for rule in RULES:
            net = read_lane_net(file)
            before = _drivable(net, "in") | _drivable(net, "mid")
            rule(net)
            assert before <= _drivable(net, "in") | _drivable(net, "mid"), (rule.__name__, case)


def _corners(row: dict) -> set[tuple[float, float]]:
    return {tuple(float(value) for value in point.split(",")) for point in row["shape"].split()}


def test_a_long_split_node_gets_a_band_across_the_single_edge_on_either_traffic_side(tmp_path: Path) -> None:
    edges = {"in": ("a", "j", [CAR, CAR]), "left": ("j", "b", [CAR]), "right": ("j", "c", [CAR])}
    links = [("in", 0, "right", 0), ("in", 1, "left", 0)]
    # Two lanes 3 m wide arrive at x = 100; lane 0 is on the right (y = -1.5) or, in left-hand traffic, on the left.
    right_hand = _net(tmp_path / "rht.net.xml", edges, links, inside={"j": 40.0},
                      shapes={"in": ["0,-1.5 100,-1.5", "0,1.5 100,1.5"]})
    left_hand = _net(tmp_path / "lht.net.xml", edges, links, inside={"j": 40.0},
                     shapes={"in": ["0,1.5 100,1.5", "0,-1.5 100,-1.5"]})

    rows = thin_node_shapes(read_lane_net(right_hand))

    assert [(row["node"], row["kind"], row["single_edge"], row["area_m"]) for row in rows] == [("j", "split", "in", 40.0)]
    assert _corners(rows[0]) == {(100.0, 3.0), (100.0, -3.0), (102.0, -3.0), (102.0, 3.0)}
    assert _corners(thin_node_shapes(read_lane_net(left_hand))[0]) == _corners(rows[0])


def test_a_short_split_node_and_one_that_a_path_meets_keep_their_shape(tmp_path: Path) -> None:
    edges = {"in": ("a", "j", [CAR, CAR]), "left": ("j", "b", [CAR]), "right": ("j", "c", [CAR])}
    links = [("in", 0, "right", 0), ("in", 1, "left", 0)]
    short = _net(tmp_path / "short.net.xml", edges, links, inside={"j": 12.0})
    with_path = _net(tmp_path / "path.net.xml", {**edges, "path": ("j", "p", [FOOT])}, links, inside={"j": 40.0})

    assert thin_node_shapes(read_lane_net(short)) == []
    assert thin_node_shapes(read_lane_net(with_path)) == []


def test_a_merge_node_takes_the_band_at_the_start_of_the_single_edge(tmp_path: Path) -> None:
    edges = {"left": ("b", "j", [CAR]), "right": ("c", "j", [CAR]), "out": ("j", "a", [CAR])}
    net = _net(tmp_path / "n.net.xml", edges, [("left", 0, "out", 0), ("right", 0, "out", 0)], inside={"j": 25.0},
               shapes={"out": ["100,0 200,0"]})

    row = thin_node_shapes(read_lane_net(net))[0]

    # The band lies before the start of the leaving edge: from x = 100 back towards the two arriving edges.
    assert row["kind"] == "merge" and _corners(row) == {(100.0, 1.5), (100.0, -1.5), (98.0, -1.5), (98.0, 1.5)}


def test_lane_joins_gives_the_rows_of_the_plain_files_and_does_not_change_the_net_it_reads(tmp_path: Path) -> None:
    edges = {"in": ("a", "j", [CAR] * 3), "out": ("j", "b", [CAR] * 2), "on": ("b", "k", [CAR] * 3), "far": ("k", "d", [CAR] * 3)}
    net = _net(tmp_path / "n.net.xml", edges, [("in", 0, "out", 0), ("in", 1, "out", 1), ("out", 0, "on", 0), ("out", 1, "on", 1),
                                              ("on", 1, "far", 1), ("on", 2, "far", 2)])
    before = net.read_bytes()

    report = lane_joins(net)

    assert report["status"] == "measured" and net.read_bytes() == before
    assert sorted((row["from"], row["fromLane"], row["to"], row["toLane"]) for row in report["connections"]) == [
        ("in", "2", "out", "1"), ("on", "0", "far", "0"), ("out", "1", "on", "2")]
    assert report["nodes"] == [{"id": "j", "type": "zipper"}]
    assert (report["dead_lanes"]["connection_count"], report["lane_counts"]["ending_lane_count"],
            report["lane_counts"]["beginning_lane_count"]) == (1, 1, 1)
    quiet = _net(tmp_path / "quiet.net.xml", {"in": ("a", "j", [CAR]), "out": ("j", "b", [CAR])}, [("in", 0, "out", 0)])
    assert lane_joins(quiet)["status"] == "no_effect"


def _import(folder: Path, nodes: str, edges: str, connections: str) -> tuple[Path, Path]:
    """An import master and its plain files, as the build keeps them."""
    folder.mkdir()
    for name, text in (("n.nod.xml", f"<nodes>{nodes}</nodes>"), ("e.edg.xml", f"<edges>{edges}</edges>"),
                       ("c.con.xml", f"<connections>{connections}</connections>")):
        (folder / name).write_text(text, encoding="utf-8")
    master = folder / "master.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--connection-files", str(folder / "c.con.xml"), "--no-turnarounds", "--plain-output-prefix",
                    str(folder / "plain"), "--output-file", str(master)], check=True, capture_output=True)
    return master, folder / "plain"


def _finish(master: Path, plain: Path, **options):
    from astra_sumo.core.osm_network import _finish_master_on_plain

    return _finish_master_on_plain(
        net_file=master, plain_prefix=plain, edited_connections=master.with_name("finished.con.xml"),
        staged_net=master.with_name("finished.net.xml"), turns=[], netconvert_binary="netconvert",
        options=["--no-turnarounds"], lane_join_nodes=master.with_name("lane_joins.nod.xml"), **options)


@needs_sumo
def test_the_finished_master_lets_the_ending_lane_merge_by_turns(tmp_path: Path) -> None:
    master, plain = _import(
        tmp_path / "build",
        '<node id="a" x="0" y="0"/><node id="j" x="300" y="0"/><node id="b" x="600" y="0"/>',
        '<edge id="in" from="a" to="j" numLanes="3" speed="13.9"/><edge id="out" from="j" to="b" numLanes="2" speed="13.9"/>',
        '<connection from="in" to="out" fromLane="0" toLane="0"/><connection from="in" to="out" fromLane="1" toLane="1"/>')
    assert not sumolib.net.readNet(str(master)).getEdge("in").getLane(2).getOutgoing()

    report = _finish(master, plain)

    net = sumolib.net.readNet(str(master))
    ending = net.getEdge("in").getLane(2).getOutgoing()
    assert [(link.getToLane().getID(), link.getState()) for link in ending] == [("out_1", "Z")]
    assert net.getNode("j").getType() == "zipper"
    joins = report["lane_joins"]
    assert (report["status"], joins["status"], joins["lane_counts"]["zipper_node_count"],
            joins["connections_not_in_the_master"]) == ("pass", "measured", 1, 0)
    assert (report["drivable"]["lost_turn_count"], report["drivable"]["undrivable_path_count"]) == (0, 0)


@needs_sumo
def test_the_finished_master_connects_crossed_lanes_in_their_order(tmp_path: Path) -> None:
    master, plain = _import(
        tmp_path / "build",
        '<node id="a" x="0" y="0"/><node id="j" x="300" y="0"/><node id="b" x="600" y="0"/>',
        '<edge id="in" from="a" to="j" numLanes="2" speed="13.9"/><edge id="out" from="j" to="b" numLanes="4" speed="13.9"/>',
        '<connection from="in" to="out" fromLane="0" toLane="0"/><connection from="in" to="out" fromLane="0" toLane="2"/>'
        '<connection from="in" to="out" fromLane="0" toLane="3"/><connection from="in" to="out" fromLane="1" toLane="1"/>')

    report = _finish(master, plain)

    lanes = sumolib.net.readNet(str(master)).getEdge("in").getLanes()
    assert [sorted(link.getToLane().getIndex() for link in lane.getOutgoing()) for lane in lanes] == [[0, 1, 2], [3]]
    assert (report["lane_joins"]["crossed_lanes"]["approach_count"], report["lane_joins"]["connections_not_in_the_master"]) == (1, 0)


@needs_sumo
def test_the_finished_master_keeps_the_two_edges_of_a_split_at_their_length(tmp_path: Path) -> None:
    # Two roads leave side by side at a flat angle: netconvert makes the stretch where they overlap one junction.
    master, plain = _import(
        tmp_path / "build",
        '<node id="a" x="0" y="0"/><node id="j" x="300" y="0"/><node id="b" x="600" y="12"/><node id="c" x="600" y="-12"/>',
        '<edge id="in" from="a" to="j" numLanes="2" speed="13.9"/><edge id="left" from="j" to="b" numLanes="1" speed="13.9"/>'
        '<edge id="right" from="j" to="c" numLanes="1" speed="13.9"/>', "")
    before = sumolib.net.readNet(str(master), withInternal=True)
    inside_before = max(lane.getLength() for edge in before.getEdges() if edge.getFunction() == "internal" for lane in edge.getLanes())
    assert inside_before >= 20

    report = _finish(master, plain)

    after = sumolib.net.readNet(str(master), withInternal=True)
    inside_after = max(lane.getLength() for edge in after.getEdges() if edge.getFunction() == "internal" for lane in edge.getLanes())
    assert report["lane_joins"]["thin_nodes"]["node_count"] == 1 and inside_after < 10
    for edge_id in ("left", "right"):
        assert after.getEdge(edge_id).getLength() > before.getEdge(edge_id).getLength() + 10


def test_a_master_that_does_not_compile_with_the_lane_joins_is_compiled_without_them(tmp_path: Path) -> None:
    from astra_sumo.core.osm_network import _finish_master_on_plain

    edges = {"in": ("a", "j", [CAR] * 3), "out": ("j", "b", [CAR] * 2)}
    master = _net(tmp_path / "master.net.xml", edges, [("in", 0, "out", 0), ("in", 1, "out", 1)])
    stated = '<connections>\n    <connection from="in" to="out" fromLane="0" toLane="0"/>\n</connections>\n'
    for suffix, text in ((".nod.xml", "<nodes/>"), (".edg.xml", "<edges/>"), (".tll.xml", "<tlLogics/>"), (".con.xml", stated)):
        (tmp_path / f"plain{suffix}").write_text(text, encoding="utf-8")
    commands = []

    def netconvert(command, **_):
        commands.append(command)
        if "lane_joins.nod.xml" in command[command.index("--node-files") + 1]:
            return {"returncode": 1, "stderr": "Error: the shape is not usable."}
        Path(command[command.index("--output-file") + 1]).write_text("<net compiled='1'/>", encoding="utf-8")
        return {"returncode": 0}

    report = _finish_master_on_plain(
        net_file=master, plain_prefix=tmp_path / "plain", edited_connections=tmp_path / "finished.con.xml",
        staged_net=tmp_path / "finished.net.xml", turns=[], netconvert_binary="netconvert", options=[],
        lane_join_nodes=tmp_path / "lane_joins.nod.xml", command_runner=netconvert)

    assert len(commands) == 2 and (report["status"], report["lane_joins"]["status"]) == ("pass", "blocked")
    assert report["lane_joins"]["reason"] == "netconvert_did_not_compile_the_lane_joins"
    # The second compile states the connections of the import only.
    assert (tmp_path / "finished.con.xml").read_text(encoding="utf-8") == stated
    assert master.read_text(encoding="utf-8") == "<net compiled='1'/>"
