from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import sumolib

from astra_sumo.core.lane_joins import (crossed_lane_connections, dead_lane_connections, lane_count_connections, lane_joins,
                                        painted_arrows, painted_lane_connections, read_lane_net, thin_node_shapes)

needs_sumo = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
CAR, FOOT = "passenger bus", "pedestrian"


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


def _deichtor(path: Path, *, length: int = 7, fed: bool = False, node_type: str = "priority") -> Path:
    """A short approach of three lanes: straight on into ``ahead`` from all three, right into ``right`` from one."""
    edges = {"77": ("a", "j", [CAR] * 3), "ahead": ("j", "b", [CAR] * 3), "right": ("j", "c", [CAR] * 2), "other": ("d", "j", [CAR])}
    shapes = {"77": ["0,0 100,0"] * 3, "ahead": ["110,5 200,20"] * 3, "right": ["110,-5 200,-60"] * 2}
    links = [("77", 0, "ahead", 0), ("77", 1, "ahead", 1), ("77", 2, "ahead", 2), ("77", 0, "right", 0)]
    file = _net(path, edges, [*links, ("other", 0, "right", 1)] if fed else links, shapes=shapes,
                node_types={"j": node_type})
    file.write_text(file.read_text(encoding="utf-8").replace('length="100"', f'length="{length}"'), encoding="utf-8")
    return file


def test_a_lane_painted_for_a_turn_gets_it_where_the_exit_has_a_free_lane(tmp_path: Path) -> None:
    osm = tmp_path / "extract.osm"
    osm.write_text('<osm><way id="77"><nd ref="1"/><tag k="turn:lanes" v="slight_left|slight_left;slight_right|slight_right;right"/>'
                   '</way><way id="78"><tag k="turn:lanes" v="left|merge_to_left"/></way></osm>', encoding="utf-8")
    arrows = painted_arrows(osm, ["77", "78", "-77", "79"])
    # The lane with a merge arrow says nothing about a turn, and the other direction of 77 is not described.
    assert arrows == {"77": [{"L"}, {"L", "R"}, {"R"}]}
    net = read_lane_net(_deichtor(tmp_path / "n.net.xml"))

    rows = painted_lane_connections(net, arrows)

    # Lanes count from the right: the middle lane is painted for the right turn too.
    assert [(row["from_lane"], row["to"], row["to_lane"]) for row in rows] == [(1, "right", 1)]
    assert painted_lane_connections(net, arrows) == []
    long, fed = (read_lane_net(_deichtor(tmp_path / f"{name}.net.xml", **case)) for name, case in
                 (("long", {"length": 80}), ("fed", {"fed": True})))
    assert painted_lane_connections(long, arrows) == [] and painted_lane_connections(fed, arrows) == []
    # At a signal the other road leads into that lane in its own green.
    signal = read_lane_net(_deichtor(tmp_path / "t.net.xml", fed=True, node_type="traffic_light"))
    assert [(row["from_lane"], row["to_lane"]) for row in painted_lane_connections(signal, arrows)] == [(1, 1)]
    three_sides = {"77": [{"L"}, {"T"}, {"R"}]}  # the network has two exits: which arrow means which is open
    assert painted_lane_connections(read_lane_net(_deichtor(tmp_path / "s.net.xml")), three_sides) == []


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
