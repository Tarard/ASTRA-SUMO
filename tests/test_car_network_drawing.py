"""Roads lie on their line, exits begin at their lanes, and a road that only runs on loses no ground: on small networks."""

from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.car_network import drawing
from astra_sumo.core.car_network.model import Net, Roads, line_of, points_of
from astra_sumo.core.car_network.surface import shared_ground
from astra_sumo.core.car_network.turns import lanes_across
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

CENTRE = 'spreadType="center"'
THIN = 'priority" shape="199,-7 199,7 201,7 201,-7'  # a fork without ground, as the master draws them (lane_joins.thin_node_shapes)


def _net(tmp_path: Path, nodes: dict[str, tuple[float, float, str]], edges: dict[str, tuple[str, str, int, str]],
         links: list[tuple[str, int, str, int]], *options: str) -> Net:
    """``nodes``: x, y, type. ``edges``: from, to, lanes, further attributes."""
    texts = {
        "nod": "<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}" type="{kind}"/>' for n, (x, y, kind) in nodes.items()) + "</nodes>",
        "edg": "<edges>" + "".join(f'<edge id="{n}" from="{a}" to="{b}" numLanes="{count}" speed="13.89" disallow="pedestrian" {more}/>'
                                   for n, (a, b, count, more) in edges.items()) + "</edges>",
        "con": "<connections>" + "".join(f'<connection from="{a}" to="{b}" fromLane="{i}" toLane="{j}"/>' for a, i, b, j in links) + "</connections>"}
    for kind, text in texts.items():
        (tmp_path / f"in.{kind}.xml").write_text(text)
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "-x", str(tmp_path / "in.con.xml"),
                        "--no-turnarounds", "true", "--offset.disable-normalization", "true", *options, "-o", str(tmp_path / "in.net.xml")])
    assert done.returncode == 0, done.stderr
    return Net(tmp_path / "in.net.xml", tmp_path / "out.net.xml", 60.0)


def _start(net: Net, name: str) -> tuple[float, float]:
    """Where the middle of a road begins."""
    lanes = [points_of(lane.get("shape", ""))[0] for lane in Roads(net.root).edges[name].findall("lane")]
    return sum(x for x, _ in lanes) / len(lanes), sum(y for _, y in lanes) / len(lanes)


def _end(net: Net, name: str) -> tuple[float, float]:
    lanes = [points_of(lane.get("shape", ""))[-1] for lane in Roads(net.root).edges[name].findall("lane")]
    return sum(x for x, _ in lanes) / len(lanes), sum(y for _, y in lanes) / len(lanes)


def _crossings(net: Net) -> int:
    return sum(pairs.total() for pairs in drawing._crossed(Roads(net.root), drawing._ways_inside(net.root)).values())


def _motorway_exit(tmp_path: Path, *options: str, extra: dict | None = None, side: float = -1.0, exit_to: tuple[float, float] = (400, 40)) -> Net:
    """Three lanes; the outer one leads into an exit whose line begins in the middle of the road."""
    nodes = {"a": (0, 0, "priority"), "f": (200, 0, THIN), "m": (400, 0, "priority"), "x": (exit_to[0], side * exit_to[1], "priority")}
    edges = {"trunk": ("a", "f", 3, CENTRE), "main": ("f", "m", 2, CENTRE), "exit": ("f", "x", 1, CENTRE)}
    for name, (more_nodes, edge) in (extra or {}).items():
        nodes |= more_nodes
        edges[name] = edge
    return _net(tmp_path, nodes, edges, [("trunk", 0, "exit", 0), ("trunk", 1, "main", 0), ("trunk", 2, "main", 1)], *options)


def test_a_one_way_road_lies_on_its_line() -> None:
    root = ET.fromstring("""<net><junction id="a" x="0" y="0"/><junction id="b" x="100" y="0"/><junction id="c" x="200" y="0"/>
        <junction id="d" x="300" y="0"/>
        <edge id="alone" from="a" to="b"><lane index="0" shape="0,-1.6 100,-1.6"/></edge>
        <edge id="there" from="b" to="c"><lane index="0" shape="100,-1.6 200,-1.6"/></edge>
        <edge id="back" from="c" to="b"><lane index="0" shape="200,1.6 100,1.6"/></edge>
        <edge id="far_side" from="b" to="a" shape="100,0 50,20 0,0"><lane index="0" shape="100,0 50,20 0,0"/></edge>
        <edge id="near" from="c" to="d" shape="200,0 205,-1.5 295,-1.5 300,0"><lane index="0" shape="200,0 300,0"/></edge>
        <edge id="near_back" from="d" to="c" shape="300,0 295,1.5 205,1.5 200,0"><lane index="0" shape="300,0 200,0"/></edge></net>""")
    assert drawing.on_their_line(root) == 2
    assert {edge.get("id"): edge.get("spreadType") for edge in root.findall("edge")} == {
        "alone": "center", "there": None, "back": None, "far_side": "center",  # a road back on a line of its own is another road
        "near": None, "near_back": None}  # two carriageways of 3.2 m on lines 3 m apart would lie on each other
    assert drawing.on_their_line(root) == 0


@pytest.mark.parametrize("left_hand", [False, True])
def test_an_exit_begins_where_its_lane_ends(tmp_path: Path, left_hand: bool) -> None:
    side = 1.0 if left_hand else -1.0
    net = _motorway_exit(tmp_path, *(["--lefthand", "true"] if left_hand else []), side=side)
    links, length = Roads(net.root).links, Roads(net.root).length("exit")
    assert _crossings(net) > 0 and shared_ground(Roads(net.root))
    report = drawing.draw_anew(net)
    assert report["status"] == "measured" and report["exits_and_entries"]["forks"] == 1
    assert _crossings(net) == 0 and not shared_ground(Roads(net.root))
    assert _start(net, "exit")[1] == pytest.approx(side * 3.2, abs=0.6)  # the outer of three lanes
    assert _start(net, "main")[1] == pytest.approx(side * -1.6, abs=0.3)
    roads = Roads(net.root)
    assert roads.links == links and roads.length("exit") == pytest.approx(length, abs=4)
    assert line_of(roads, "exit")[-1] == pytest.approx((400, side * 40), abs=2.5)  # and it ends where it did


def test_an_exit_that_crosses_until_it_is_drawn_at_its_lane_gives_no_reason_to_change_lanes(tmp_path: Path) -> None:
    """The step that deals out the lanes comes before this one. It looks at the ways as they will be (``turns.lanes_across``)."""
    net = _motorway_exit(tmp_path)
    for_good, for_now = lanes_across(net)
    assert not for_good and {link[:3] for pair in for_now for link in pair} == {("trunk", 0, "exit"), ("trunk", 1, "main")}


def test_an_entry_ends_where_its_lane_begins(tmp_path: Path) -> None:
    net = _net(tmp_path, {"m": (0, 0, "priority"), "e": (0, -40, "priority"), "f": (200, 0, THIN), "b": (400, 0, "priority")},
               {"main": ("m", "f", 2, CENTRE), "entry": ("e", "f", 1, CENTRE), "trunk": ("f", "b", 3, CENTRE)},
               [("entry", 0, "trunk", 0), ("main", 0, "trunk", 1), ("main", 1, "trunk", 2)])
    assert _crossings(net) > 0
    report = drawing.draw_anew(net)
    assert report["exits_and_entries"]["examples"][0][0] == "entries to"
    assert _crossings(net) == 0 and _end(net, "entry")[1] == pytest.approx(-3.2, abs=0.6)


def test_an_exit_to_the_left_goes_to_the_left(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "f": (200, 0, THIN), "m": (400, 0, "priority"), "x": (400, 40, "priority")},
               {"trunk": ("a", "f", 4, CENTRE), "main": ("f", "m", 2, CENTRE), "ramp": ("f", "x", 2, CENTRE)},
               [("trunk", 0, "main", 0), ("trunk", 1, "main", 1), ("trunk", 2, "ramp", 0), ("trunk", 3, "ramp", 1)])
    assert _crossings(net) > 0
    drawing.draw_anew(net)
    assert _crossings(net) == 0 and not shared_ground(Roads(net.root))
    assert _start(net, "main")[1] == pytest.approx(-3.2, abs=0.6) and _start(net, "ramp")[1] == pytest.approx(3.2, abs=0.8)


def test_an_exit_with_more_lanes_than_lead_into_it_begins_beside_the_road(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "f": (200, 0, THIN), "m": (400, 0, "priority"), "x": (400, -60, "priority")},
               {"trunk": ("a", "f", 3, CENTRE), "main": ("f", "m", 2, CENTRE), "exit": ("f", "x", 2, CENTRE)},
               [("trunk", 0, "exit", 0), ("trunk", 0, "exit", 1), ("trunk", 1, "main", 0), ("trunk", 2, "main", 1)])
    assert _crossings(net) > 0
    drawing.draw_anew(net)
    assert _crossings(net) == 0 and _start(net, "exit")[1] < -4.0  # its left lane at the lane that leads there, the other beside it


def test_an_exit_that_another_road_feeds_stays(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "f": (200, 0, THIN), "m": (400, 0, "priority"), "x": (400, -40, "priority"),
                          "s": (200, -200, "priority")},
               {"trunk": ("a", "f", 3, CENTRE), "main": ("f", "m", 2, CENTRE), "exit": ("f", "x", 1, CENTRE), "side": ("s", "f", 1, CENTRE)},
               [("trunk", 0, "exit", 0), ("trunk", 1, "main", 0), ("trunk", 2, "main", 1), ("side", 0, "exit", 0)])
    before = _start(net, "exit")
    report = drawing.draw_anew(net)["exits_and_entries"]
    assert _start(net, "exit") == pytest.approx(before, abs=0.3) and "'exit'" not in str(report)


def test_beside_a_third_road_the_exit_is_refused_and_listed(tmp_path: Path) -> None:
    """There is no room to the right: a service road runs there."""
    net = _motorway_exit(tmp_path, extra={"service": ({"s": (150, -5.0, "priority"), "t": (400, -5.0, "priority")}, ("s", "t", 1, CENTRE))},
                         exit_to=(400, 2))
    before = ET.tostring(net.root)
    report = drawing.draw_anew(net)["exits_and_entries"]
    assert report["status"] == "no_effect" and "service" in report["left"][0][-1] and "share ground" in report["left"][0][-1]
    assert ET.tostring(net.root) == before or _crossings(net) > 0


@pytest.mark.parametrize("fault", ["link", "shorter", "corner", "bend", "no gain"])
def test_every_check_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    net = _motorway_exit(tmp_path)
    convert = Net.convert

    def spoilt(self: Net, *options: str, **patch: object) -> ET.ElementTree | None:
        tree = convert(self, *options, **patch)  # type: ignore[arg-type]
        assert tree is not None
        edges = {edge.get("id"): edge for edge in tree.getroot().findall("edge")}
        if fault == "link":
            link = next(link for link in tree.getroot().findall("connection") if link.get("from") == "trunk")
            tree.getroot().remove(link)
        elif fault == "shorter":
            edges["main"].find("lane").set("length", "100.00")  # type: ignore[union-attr]
            edges["main"].findall("lane")[1].set("length", "100.00")
        elif fault == "corner":
            for lane in (edge.find("lane") for name, edge in edges.items() if name.startswith(":f")):
                x, y = points_of(lane.get("shape", ""))[0]  # type: ignore[union-attr]
                lane.set("shape", f"{x},{y} {x + 1},{y + 6} {x + 2},{y}")  # type: ignore[union-attr]
        elif fault == "bend":
            lane = edges["exit"].find("lane")
            points = points_of(lane.get("shape", ""))  # type: ignore[union-attr]
            lane.set("shape", " ".join(f"{x},{y}" for x, y in [points[0], (260, -30), (262, -60), points[-1]]))  # type: ignore[union-attr]
        else:
            tree = convert(Net(self.work.with_name("in.net.xml"), self.work, 60.0))
        return tree

    monkeypatch.setattr(Net, "convert", spoilt)
    report = drawing._exits_begin_at_their_lanes(net, drawing._Drawn(net.root))[1]
    words = {"link": "a link changed", "shorter": "shorter", "corner": "sharper corner", "bend": "bend", "no gain": "cross all the same"}
    assert report["status"] == "no_effect" and words[fault] in report["left"][0][-1]


def test_a_step_that_netconvert_refuses_is_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _motorway_exit(tmp_path)
    monkeypatch.setattr(Net, "convert", lambda self, *options, **patch: None)
    assert drawing.draw_anew(net)["reason"] == "netconvert_could_not_draw_the_exits"


def _gap(net: Net, name: str, following: str) -> float:
    return drawing._gap(drawing._Drawn(net.root), name, following)[0]


def _side_street(tmp_path: Path, *, leaves: bool, kind: str = "priority", lanes: int = 1, across: bool = False) -> Net:
    nodes = {"a": (0, 0, "priority"), "f": (200, 0, kind), "b": (400, 0, "priority"), "s": (200, -200, "priority")}
    edges = {"in": ("a", "f", 1, CENTRE), "on": ("f", "b", lanes, CENTRE), "side": ("f", "s", 1, CENTRE) if leaves else ("s", "f", 1, CENTRE)}
    links = [("in", 0, "on", number) for number in range(lanes)] + [("in", 0, "side", 0) if leaves else ("side", 0, "on", 0)]
    if across:
        nodes |= {"n": (200, 200, "priority")}
        edges |= {"north": ("s", "f", 1, CENTRE), "up": ("f", "n", 1, CENTRE)}
        links.append(("north", 0, "up", 0))
    return _net(tmp_path, nodes, edges, links)


def test_a_road_runs_on_past_a_side_street_that_leaves_it(tmp_path: Path) -> None:
    net = _side_street(tmp_path, leaves=True)
    assert _gap(net, "in", "on") > 6
    before = Roads(net.root)
    report = drawing.draw_anew(net)["roads_that_run_on"]
    after = Roads(net.root)
    assert report["roads"] == 1 and _gap(net, "in", "on") == pytest.approx(drawing.GROUND_M, abs=0.3)
    assert after.links == before.links and after.length("in") == pytest.approx(before.length("in"), abs=0.1)
    assert after.length("on") == pytest.approx(before.length("on") + report["metres"], abs=1.0)


@pytest.mark.parametrize("case", [{"leaves": False}, {"leaves": True, "kind": "traffic_light"}, {"leaves": True, "lanes": 2},
                                  {"leaves": True, "across": True}])
def test_a_place_that_needs_its_ground_keeps_it(tmp_path: Path, case: dict) -> None:
    """The mouth of a side street that joins, a light, lanes that begin, a stream that crosses."""
    net = _side_street(tmp_path, **case)
    gap = _gap(net, "in", "on")
    assert gap > 4 and drawing.draw_anew(net)["status"] == "no_effect" and _gap(net, "in", "on") == pytest.approx(gap)


def test_where_only_the_other_direction_gets_a_lane_this_one_runs_on(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "f": (200, 0, "priority"), "b": (400, 0, "priority")},
               {"there": ("a", "f", 1, ""), "on": ("f", "b", 1, ""), "back": ("b", "f", 1, ""), "home": ("f", "a", 2, "")},
               [("there", 0, "on", 0), ("back", 0, "home", 0), ("back", 0, "home", 1)])
    gaps = _gap(net, "there", "on"), _gap(net, "back", "home")
    drawing.draw_anew(net)
    assert gaps[0] > 4 and _gap(net, "there", "on") == pytest.approx(drawing.GROUND_M, abs=0.3)
    assert _gap(net, "back", "home") == pytest.approx(gaps[1], abs=0.3)


def test_nothing_to_draw_is_no_effect_and_needs_no_netconvert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (200, 0, "priority")}, {"road": ("a", "b", 2, CENTRE)}, [])
    monkeypatch.setattr(Net, "convert", lambda self, *options, **patch: pytest.fail("netconvert was called"))
    assert drawing.draw_anew(net)["status"] == "no_effect"


def _sharp_right_turn(tmp_path: Path) -> Net:
    """From two lanes: the right one turns back sharply to the right, the left one goes on. The right turn swings out over the way beside."""
    nodes = {"a": (-200, 0, "priority"), "f": (20, 0, "priority"), "m": (150, -121, "priority"), "x": (-60, -106, "priority")}
    return _net(tmp_path, nodes, {"trunk": ("a", "f", 2, CENTRE + ' shape="-200,0 0,0"'), "main": ("f", "m", 1, CENTRE + ' shape="50,-21 150,-121"'),
                                  "sharp": ("f", "x", 1, CENTRE + ' shape="29,-17 -60,-106"')},
                [("trunk", 0, "sharp", 0), ("trunk", 1, "main", 0)], "--junctions.endpoint-shape", "true")


def test_a_way_that_swings_over_the_one_beside_it_is_drawn_tighter(tmp_path: Path) -> None:
    net = _sharp_right_turn(tmp_path)
    assert _crossings(net) == 1
    before = Roads(net.root)
    report = drawing.draw_the_ways(net)
    after = Roads(net.root)
    assert report["status"] == "measured" and 1 <= report["ways"] <= 2 and _crossings(net) == 0
    assert after.links == before.links and after.lit == before.lit
    ways = drawing._ways_inside(net.root)
    for link, way in ways.items():  # from lane to lane
        assert way[0] == pytest.approx(drawing._ends_of_lanes(after, link[0], True)[link[1]], abs=0.05)
        assert way[-1] == pytest.approx(drawing._ends_of_lanes(after, link[2], False)[link[3]], abs=0.05)
    net.take(net.convert())  # type: ignore[arg-type]
    assert drawing._ways_inside(net.root) == ways  # and a later netconvert keeps them
    assert drawing.draw_the_ways(net)["status"] == "no_effect"


def test_ways_whose_lanes_lie_the_wrong_way_round_are_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _net(tmp_path, {"a": (-200, 0, "priority"), "f": (0, 0, "priority"), "m": (200, 0, "priority"), "x": (0, -200, "priority")},
               {"trunk": ("a", "f", 2, CENTRE), "main": ("f", "m", 1, CENTRE), "right": ("f", "x", 1, CENTRE)},
               [("trunk", 1, "right", 0), ("trunk", 0, "main", 0)])
    assert _crossings(net) == 1
    monkeypatch.setattr(Net, "convert", lambda self, *options, **patch: pytest.fail("netconvert was called"))
    assert drawing.draw_the_ways(net)["status"] == "no_effect"


def _turn_into_two_lanes_apart(tmp_path: Path) -> Net:
    """The left lane turns round, across the cars that come the other way, into the outer and into the inner lane of the road back, not into
    the middle one (Hamburg, Schlump). Cars wait for a gap inside the junction."""
    nodes = {"a": (-200, 0, "priority"), "f": (30, 3, "traffic_light"), "b": (250, 0, "priority"), "c": (250, 30, "priority"), "w": (-200, 30, "priority")}
    return _net(tmp_path, nodes, {
        "trunk": ("a", "f", 4, CENTRE + ' shape="-200,-4.8 0,-4.8"'), "on": ("f", "b", 3, CENTRE + ' shape="59,-7.9 250,-7.9"'),
        "opposite": ("c", "f", 3, CENTRE + ' shape="250,10 62,10"'), "back": ("f", "w", 3, CENTRE + ' shape="21.7,16.2 -200,16.2"')},
        [*(("trunk", lane, "on", lane) for lane in range(3)), ("trunk", 3, "back", 0), ("trunk", 3, "back", 2),
         *(("opposite", lane, "back", lane) for lane in range(3))], "--junctions.endpoint-shape", "true")


def _gaps(net: Net) -> dict[tuple, float]:
    """For every link the widest gap on its way, from the lane before it over the parts inside the junction to the lane after it."""
    roads = Roads(net.root)
    found = {}
    for link, parts in drawing._parts_inside(net.root).items():
        stops = [[drawing._ends_of_lanes(roads, link[0], True)[link[1]]], *parts, [drawing._ends_of_lanes(roads, link[2], False)[link[3]]]]
        found[link] = max(((before[-1][0] - after[0][0]) ** 2 + (before[-1][1] - after[0][1]) ** 2) ** 0.5 for before, after in zip(stops, stops[1:]))
    return found


def test_a_lane_that_leads_into_two_lanes_apart_keeps_ways_without_a_gap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _turn_into_two_lanes_apart(tmp_path)
    assert _crossings(net) > 0 and max(_gaps(net).values()) < 0.1
    before = ET.tostring(net.root)
    report = drawing.draw_the_ways(net)
    assert report["status"] == "no_effect" and report["ways"] == 0 and ET.tostring(net.root) == before
    assert report["left"][0][:4] == ["trunk", 3, "back", 2] and "a gap of 5" in report["left"][0][4]
    # That is what netconvert makes of the new way: without the check the network would have the gap.
    monkeypatch.setattr(drawing, "_not_as_asked", lambda after, curves: {})
    assert drawing.draw_the_ways(net)["ways"] == 1
    assert _gaps(net)["trunk", 3, "back", 2] > 5


def test_a_way_that_is_drawn_otherwise_than_asked_is_refused_and_the_others_stay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _sharp_right_turn(tmp_path)
    asked = drawing._ways_that_swing_out(drawing._Drawn(net.root))[0]
    link = next(iter(asked))
    monkeypatch.setattr(drawing, "_ways_that_swing_out", lambda drawn: ({link: [asked[link][0], (30.0, 40.0), asked[link][-1]]}, []))
    convert = Net.convert
    monkeypatch.setattr(Net, "convert", lambda self, *options, **patch: convert(self))
    assert "not be the one that was asked for" in drawing.draw_the_ways(net)["left"][0][4]


def test_a_way_without_length_is_a_way(tmp_path: Path) -> None:
    """Where two pieces of a road meet end to end the way from one to the next is one point."""
    net = _net(tmp_path, {"a": (0, 0, "priority"), "m": (200, 0, "priority"), "b": (400, 0, "priority")},
               {"one": ("a", "m", 1, CENTRE), "two": ("m", "b", 1, CENTRE + ' name="other"')}, [("one", 0, "two", 0)])
    for lane in (lane for edge in net.root.findall("edge") if edge.get("function") == "internal" for lane in edge.findall("lane")):
        lane.set("shape", "200.00,0.00 200.00,0.00")
    drawn = drawing._Drawn(net.root)
    assert drawn.ways["one", 0, "two", 0] == [(200.0, 0.0), (200.0, 0.0)] and drawn.corner(("one", 0, "two", 0)) < 1.0
    assert drawing.draw_anew(net)["status"] == "no_effect" and drawing.draw_the_ways(net)["status"] == "no_effect"
