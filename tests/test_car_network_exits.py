"""An exit behind a light begins with as many lanes as one approach leads into it, on small networks built by netconvert."""

from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest
import shapely

from astra_sumo.core.car_network import exits, one_road_for_cars
from astra_sumo.core.car_network.exits import WIDE_M, seen_from, widen_exits
from astra_sumo.core.car_network.model import Net, Roads, cars_only, points_of
from astra_sumo.core.command_runner import run_command
from test_car_network_turns import CROSS, NODES, _city, _links

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

LEFT_HAND = ("--lefthand", "true")
Roadmap = tuple[dict[str, tuple[float, float, str]], dict[str, tuple[str, str, str]], list[tuple[str, int, str, int]]]


def _street(metres: float = 150.0, lanes: str = "cc", out: str = "c", on: str = "c", *, side: bool = True) -> Roadmap:
    """A road from the west, ``in``, that goes on behind the light at ``j`` in ``out`` and after ``metres`` in ``on``, where a side street leaves
    it (``side``). Lanes from the kerb: ``c`` for cars, ``b`` for buses. All lanes for cars lead into the only one, or the last ones, of ``out``."""
    nodes = {"w": (-300, 0, "priority"), "j": (0, 0, "traffic_light"), "m": (metres, 0, "priority"), "e": (metres + 250, 0, "priority"),
             "s": (metres, -200, "priority"), "n": (0, 200, "priority"), "z": (0, -200, "priority")}
    roads = {"in": ("w", "j", lanes), "out": ("j", "m", out), "on": ("m", "e", on), "down": ("n", "j", "c"), "off": ("j", "z", "c")}
    links = [("down", 0, "off", 0), *(("in", lane, "out", min(lane, len(out) - 1)) for lane in range(len(lanes)))]
    links += [("out", min(lane, len(out) - 1), "on", min(lane, len(on) - 1)) for lane in range(max(len(out), len(on)))]
    if side:
        roads["side"] = ("m", "s", "c")
        links.append(("out", out.index("c"), "side", 0))
    return nodes, roads, links


def _net(tmp_path: Path, street: Roadmap, *options: str) -> Net:
    nodes, roads, links = street
    lane = {"c": 'disallow="pedestrian"', "b": 'allow="bus"'}
    there = {(start, end) for start, end, _lanes in roads.values()}
    texts = {
        "nod": "<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}" type="{kind}"/>' for n, (x, y, kind) in nodes.items()) + "</nodes>",
        "edg": "<edges>" + "".join(
            f'<edge id="{n}" from="{a}" to="{b}" numLanes="{len(lanes)}" speed="13.89" spreadType="{"right" if (b, a) in there else "center"}">'
            + "".join(f'<lane index="{index}" {lane[kind]}/>' for index, kind in enumerate(lanes)) + "</edge>"
            for n, (a, b, lanes) in roads.items()) + "</edges>",
        "con": "<connections>" + "".join(f'<connection from="{a}" fromLane="{i}" to="{b}" toLane="{j}"/>' for a, i, b, j in dict.fromkeys(links))
               + "</connections>"}
    for kind, text in texts.items():
        (tmp_path / f"in.{kind}.xml").write_text(text)
    file = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "-x", str(tmp_path / "in.con.xml"),
                        "--no-turnarounds", "true", "--offset.disable-normalization", "true", *options, "-o", str(file)])
    assert done.returncode == 0, done.stderr
    net = Net(file, tmp_path / "work.net.xml", 60.0)
    cars_only(net.root)
    net.start_places(Roads(net.root))
    return net


def _cars(roads: Roads, name: str) -> list[int]:
    return [lane for lane, kinds in enumerate(roads.lanes[name]) if "passenger" in kinds]


def _links_of(net: Net, start: str, kind: str = "passenger") -> set[tuple[int, str, int]]:
    """Lane, road that follows and the lane entered, for one class."""
    return {link[1:] for link, kinds in Roads(net.root).links.items() if link[0] == start and kind in kinds}


def _seen_from(net: Net, start: str) -> set[float]:
    """From how far the cars on the lanes of a road see those they meet at its end; 0.0: from where SUMO lets them."""
    return {float(link.get("visibility", "0")) for link in net.root.findall("connection") if link.get("from") == start}


def _lane(net: Net, name: str) -> shapely.LineString:
    return shapely.LineString(points_of(next(lane.get("shape", "") for lane in net.root.iter("lane") if lane.get("id") == name)))


def _kind(net: Net, node: str) -> str | None:
    return next((junction.get("type") for junction in net.root.findall("junction") if junction.get("id") == node), None)


@pytest.mark.parametrize("left_hand", [False, True])
def test_two_lanes_into_one_go_on_side_by_side_and_meet_50_m_behind_the_light(tmp_path: Path, left_hand: bool) -> None:
    net = _net(tmp_path, _street(), *(LEFT_HAND if left_hand else ()))
    before = Roads(net.root)
    assert _links_of(net, "in") == {(0, "out", 0), (1, "out", 0)}
    report = widen_exits(net)
    roads = Roads(net.root)
    assert (report["status"], report["examples"], report["left"]) == ("measured", [["in", "out", 1, 2, WIDE_M]], [])
    assert len(roads.lanes["out#begin"]) == 2 and len(roads.lanes["out"]) == 1
    assert roads.length("out#begin") + roads.length("out") == pytest.approx(before.length("out") - 8, abs=1)
    assert roads.length("out#begin") == pytest.approx(WIDE_M - 4 - (before.length("out") < 149) * (150 - before.length("out")) / 2, abs=6)
    assert _links_of(net, "in") == {(0, "out#begin", 0), (1, "out#begin", 1)}
    assert _links_of(net, "out#begin") == {(0, "out", 0), (1, "out", 0)}
    assert _links_of(net, "out") == {(0, "on", 0), (0, "side", 0)}
    assert _kind(net, "out#begin") == "zipper" and [*_seen_from(net, "out#begin")] == [pytest.approx(13.89 + 13.89 ** 2 / 9 + 5, abs=0.01)]
    assert {(start, lane) for start, lane, _end, _to in roads.lit} == {(start, lane) for start, lane, _end, _to in before.lit}
    # the lane that goes on lies in one line, the new one beside it on the side of the kerb
    (_x, on), (_x, goes_on), (_x, new) = (_lane(net, name).coords[end] for name, end in (("out_0", 0), ("out#begin_1", -1), ("out#begin_0", -1)))
    assert goes_on == pytest.approx(on, abs=0.1) and new - goes_on == pytest.approx(3.2 if left_hand else -3.2, abs=0.1)


@pytest.mark.parametrize("out", ["c", "cc"])
@pytest.mark.parametrize("left_hand", [False, True])
def test_a_turn_from_the_kerb_keeps_to_the_kerb_and_one_from_the_other_side_to_the_inner_lanes(tmp_path: Path, left_hand: bool, out: str) -> None:
    nodes, roads, links = _street(lanes="ccc", out=out)
    roads |= {"up": ("z", "j", "cc"), "down": ("n", "j", "cc"), "off": ("j", "w2", "c")}
    last = len(out) - 1
    links = [link for link in links if link[2] != "off"] + [(start, lane, "out", min(lane, last)) for start in ("up", "down") for lane in (0, 1)]
    net = _net(tmp_path, ({**nodes, "w2": (-300, 60, "priority")}, roads, [*links, ("up", 1, "off", 0)]), *(LEFT_HAND if left_hand else ()))
    assert widen_exits(net)["examples"] == [["in", "out", len(out), 3, WIDE_M]]
    kerb, other = ("down", "up") if left_hand else ("up", "down")
    into = {start: {(lane, to) for lane, end, to in _links_of(net, start) if end == "out#begin"} for start in ("in", "up", "down")}
    assert into == {"in": {(0, 0), (1, 1), (2, 2)}, kerb: {(0, 0), (1, 1)}, other: {(0, 1), (1, 2)}}


def test_a_bus_lane_at_the_kerb_stays_outside(tmp_path: Path) -> None:
    net = _net(tmp_path, _street(lanes="bcc", out="bc", on="bc"))
    assert widen_exits(net)["lanes_added"] == 1
    roads = Roads(net.root)
    assert (_cars(roads, "out#begin"), _cars(roads, "out")) == ([1, 2], [1])
    assert _links_of(net, "in", "bus") == {(0, "out#begin", 0), (1, "out#begin", 1), (2, "out#begin", 2)}
    assert _links_of(net, "out#begin", "bus") == {(0, "out", 0), (1, "out", 1), (2, "out", 1)}


@pytest.mark.parametrize("on", ["cc", "ccc"])
def test_a_short_exit_gets_its_lanes_up_to_the_wider_road_it_goes_on_in(tmp_path: Path, on: str) -> None:
    net = _net(tmp_path, _street(40.0, on=on, side=False))
    before = set(Roads(net.root).edges)
    report = widen_exits(net)
    assert report["examples"] == [["in", "out", 1, 2, "on"]] and report["cut"] == 0
    roads = Roads(net.root)
    assert set(roads.edges) == before and len(roads.lanes["out"]) == 2 and _kind(net, "m") == "priority"
    assert _links_of(net, "in") == {(0, "out", 0), (1, "out", 1)}
    assert _links_of(net, "out") == ({(0, "on", 0), (1, "on", 1)} if on == "cc" else {(0, "on", 0), (1, "on", 1), (1, "on", 2)})


def test_a_short_exit_gets_its_lanes_up_to_a_road_with_fewer_and_they_meet_there(tmp_path: Path) -> None:
    net = _net(tmp_path, _street(40.0, side=False))
    assert widen_exits(net)["examples"] == [["in", "out", 1, 2, "on"]]
    assert _links_of(net, "out") == {(0, "on", 0), (1, "on", 0)}
    metres = Roads(net.root).length("out")
    assert _kind(net, "m") == "zipper"
    assert [*_seen_from(net, "out")] == [pytest.approx(metres - 5, abs=0.01)]  # not from before the junction


@pytest.mark.parametrize("kmh, metres, seen", [(50, 90, 40), (30, 90, 21), (70, 90, 66), (50, 30, 25)])
def test_cars_see_each_other_from_where_they_can_stop_and_never_from_before_the_junction(kmh: float, metres: float, seen: float) -> None:
    assert seen_from(kmh / 3.6, metres) == pytest.approx(seen, abs=1)


@pytest.mark.parametrize("turn", [True, False])
def test_cars_that_turn_round_where_the_lanes_end_are_named(tmp_path: Path, turn: bool) -> None:
    """For netconvert a node is a zipper as a whole: the road that comes the other way lets in those that turn round, too."""
    nodes, roads, links = _street(40.0, side=False)
    roads |= {"-on": ("e", "m", "c"), "-out": ("m", "j", "c")}
    links += [("-on", 0, "-out", 0), ("-out", 0, "off", 0), *([("out", 0, "-out", 0)] if turn else [])]
    opened = exits._Exit("out", "in", 2, 1, 0.0, "on")
    assert exits._let_in_as_well(Roads(_net(tmp_path, (nodes, roads, links)).root), [opened]) == ([["out", "-on"]] if turn else [])


def _two_lights(metres: float) -> Roadmap:
    """The street in two directions, with a second light at its other end; from there, too, two lanes lead into one."""
    nodes, roads, links = _street(metres, side=False)
    nodes |= {"m": (metres, 0, "traffic_light"), "n2": (metres, 200, "priority"), "z2": (metres, -200, "priority")}
    roads |= {"-in": ("j", "w", "c"), "-out": ("m", "j", "c"), "-on": ("e", "m", "cc"), "down2": ("n2", "m", "c"), "off2": ("m", "z2", "c")}
    return nodes, roads, [*links, ("-on", 0, "-out", 0), ("-on", 1, "-out", 0), ("-out", 0, "-in", 0), ("down2", 0, "off2", 0)]


def test_a_road_in_two_directions_is_cut_in_both_and_each_gets_its_lanes(tmp_path: Path) -> None:
    net = _net(tmp_path, _two_lights(260.0))
    old = {name: _lane(net, f"{name}_0") for name in ("out", "-out")}
    report = widen_exits(net)
    assert sorted(row[:4] for row in report["examples"]) == [["-on", "-out", 1, 2], ["in", "out", 1, 2]] and report["left"] == []
    roads = Roads(net.root)
    for name, start, end in (("out", "j", "m"), ("-out", "m", "j")):
        way = [next(road for road in roads.outgoing[start] if road.lstrip("-").startswith("out"))]
        while roads.end(way[-1]) != end:
            way.append(next(road for road in roads.ways[way[-1]] if road.startswith("-") == name.startswith("-")))
        assert [len(roads.lanes[road]) for road in way] == [2, 1, 1] and way[-1] == name
        assert all(roads.start(road) == roads.end(before) for before, road in zip(way, way[1:]))
        # whatever was bound to the road before is found on one of its three parts
        row = net.old_edges(roads)[name]
        parts = [row, *row["also"]]
        assert {part["edge"] for part in parts} == set(way) and row["to_m"] - row["from_m"] == max(part["to_m"] - part["from_m"] for part in parts)
        for part in parts:
            for at in (part["from_m"], part["to_m"]):
                place = _lane(net, f"{part['edge']}_{len(roads.lanes[part['edge']]) - 1}").interpolate(at)
                assert place.distance(old[name].interpolate(at - part["shift_m"])) < 1


def test_cars_of_the_map_that_turn_back_are_no_approach(tmp_path: Path) -> None:
    nodes, roads, links = _two_lights(260.0)
    links = [link for link in links if link[:3:2] not in {("in", "out"), ("-on", "-out")}]
    links += [("in", 0, "out", 0), ("in", 1, "off", 0), ("-on", 0, "-out", 0), ("-on", 1, "off2", 0), ("-in", 0, "in", 0), ("-in", 0, "in", 1)]
    assert widen_exits(_net(tmp_path, (nodes, roads, links)))["status"] == "no_effect"


def _stands(what: str) -> Roadmap:
    if what == "a second light":
        return _two_lights(60.0)
    if what == "fewer lanes":  # where the two carriageways of a road meet
        nodes, roads, links = _street(75.0, "ccc", "cc", side=False)
        return {**nodes, "b": (-20.0, 30.0, "priority")}, {**roads, "-on": ("e", "m", "c"), "back": ("m", "b", "c")}, [*links, ("-on", 0, "back", 0)]
    if what == "the other direction ends early":
        nodes, roads, links = _street()
        return nodes, {**roads, "-out": ("m", "j", "c")}, [*links, ("-out", 0, "off", 0)]
    return _street(30.0 if what == "too short" else 150.0)


@pytest.mark.parametrize("what, reason", [("a second light", "cars stand at the end of it"), ("fewer lanes", "cars stand at the end of it"),
                                          ("too short", "only "), ("a roundabout", "a roundabout"),
                                          ("the other direction ends early", "the other direction would get a part that is too short")])
def test_an_exit_where_more_lanes_are_no_help_stays_and_is_named(tmp_path: Path, what: str, reason: str) -> None:
    net = _net(tmp_path, _stands(what))
    if what == "a roundabout":
        ET.SubElement(net.root, "roundabout", {"nodes": "j m", "edges": "out"})
    if what == "the other direction ends early":  # its stop line lies 60 m before the junction
        next(lane for lane in net.root.iter("lane") if lane.get("id") == "-out_0").set("shape", "150.00,1.60 60.00,1.60")
    before = ET.tostring(net.root)
    report = widen_exits(net)
    assert report["status"] == "no_effect" and ET.tostring(net.root) == before
    assert {row[1] for row in report["left"]} == ({"out", "-out"} if what == "a second light" else {"out"})
    assert all(row[4].startswith(reason) for row in report["left"])


@pytest.mark.parametrize("paint, lanes", [("through|through;right", 2), ("through|right", 1), ("left|through", 1), ("through|", 2), (None, 1)])
def test_the_paint_tells_which_lanes_are_for_the_exit(tmp_path: Path, paint: str | None, lanes: int) -> None:
    """Both lanes from the west lead eastwards in the network; southwards leads the one at the kerb, northwards the other one."""
    ways = {**CROSS, 10: ([2, 1], {"lanes": "3", "lanes:forward": "2", "lanes:backward": "1"})}
    net, osm = _city(tmp_path, NODES, ways, lights=[1], links=_links("10", (0, "40", 0), (0, "20", 0), (1, "20", 0), (1, "30", 0)),
                     paint={10: {"turn:lanes:forward": paint}} if paint else None)
    report = widen_exits(net, osm)
    roads = Roads(net.root)
    assert len(roads.lanes["20#begin" if "20#begin" in roads.edges else "20"]) == lanes
    assert report["not_known"] == ([["10", "20", 2, 1]] if paint is None else [])


def test_a_lane_drop_of_the_map_soon_behind_a_light_is_seen_late_and_one_further_on_is_not(tmp_path: Path) -> None:
    for metres, seen in ((60.0, 40.3), (150.0, 0.0)):
        nodes, roads, links = _street(metres, out="cc", side=False)
        net = _net(tmp_path, ({**nodes, "m": (metres, 0, "zipper")}, roads, links))
        report = widen_exits(net)
        assert (report["status"], report["zippers"]) == (("measured", ["out"]) if metres < 100 else ("no_effect", []))
        assert (drawn := net.convert()) is not None
        net.take(drawn)
        assert [*_seen_from(net, "out")] == [pytest.approx(seen, abs=0.1)]


@pytest.mark.parametrize("room_beside", [True, False])
def test_an_exit_is_opened_only_where_its_lanes_do_not_lie_on_another_road(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, room_beside: bool) -> None:
    """A street runs 4 m beside the exit. The new lane needs its ground: it can be moved aside, or it cannot."""
    nodes, roads, links = _street()
    nodes |= {"b1": (10, -4, "priority"), "b2": (140, -4, "priority")}
    roads["beside"] = ("b1", "b2", "c")
    net = _net(tmp_path, (nodes, roads, links))
    if not room_beside:
        monkeypatch.setattr(exits, "keep_roads_apart", lambda _net: {"status": "no_effect"})
    report = widen_exits(net)
    assert (report["exits"], report["left"]) == ((1, []) if room_beside else (0, [["in", "out", 2, 1, "beside lies there"]]))


def test_an_exit_that_would_lose_a_way_stays_and_the_other_one_is_opened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (nodes, roads, links), far = _street(), 1000.0
    nodes |= {f"{n}2": (x, y + far, kind) for n, (x, y, kind) in nodes.items()}
    links += [(f"{a}2", lane, f"{b}2", to) for a, lane, b, to in links]
    roads |= {f"{n}2": (f"{a}2", f"{b}2", lanes) for n, (a, b, lanes) in roads.items()}
    net, opened = _net(tmp_path, (nodes, roads, links)), exits._open

    def loses_the_side_street(net: Net, roads: Roads, links: exits._Links, exit: exits._Exit) -> None:
        opened(net, roads, links, exit)
        links.out.update(link for link in links.of("out") if link.get("to") == "side")

    monkeypatch.setattr(exits, "_open", loses_the_side_street)
    report = widen_exits(net)
    assert report["left"] == [["in", "out", 2, 1, "a way between two roads changed"]] and [row[1] for row in report["examples"]] == ["out2"]
    roads_now = Roads(net.root)
    assert "out#begin" not in roads_now.edges and "out2#begin" in roads_now.edges
    assert _links_of(net, "in") == {(0, "out", 0), (1, "out", 0)}


def test_a_step_that_netconvert_refuses_is_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _net(tmp_path, _street())
    before = ET.tostring(net.root)
    monkeypatch.setattr(Net, "convert", lambda self, *options, **patch: None)
    assert widen_exits(net)["status"] == "blocked" and ET.tostring(net.root) == before


def test_the_whole_chain_keeps_the_exit_and_a_green_lets_far_more_cars_through(tmp_path: Path) -> None:
    _net(tmp_path, _street(), "--tls.green.time", "20")
    report = one_road_for_cars(tmp_path / "in.net.xml", tmp_path / "out.net.xml")
    assert report["exits"]["lanes_added"] == 1 and not report["steps_blocked"]
    roads = Roads(ET.parse(tmp_path / "out.net.xml").getroot())
    assert [len(roads.lanes[name]) for name in ("out#begin", "out")] == [2, 1] and roads.length("out#begin") > 40

    def arrived(file: Path) -> int:
        (tmp_path / "cars.rou.xml").write_text('<routes><flow id="f" begin="0" end="900" period="1.5" departLane="best" departSpeed="max" from="in" to="on"/></routes>')
        done = run_command(["sumo", "-n", str(file), "-r", str(tmp_path / "cars.rou.xml"), "--end", "900", "--tripinfo-output", str(tmp_path / "trips.xml"),
                            "--time-to-teleport", "-1", "--no-step-log", "true"])
        assert done.returncode == 0, done.stderr
        return len(ET.parse(tmp_path / "trips.xml").getroot().findall("tripinfo"))

    assert arrived(tmp_path / "out.net.xml") > 1.4 * arrived(tmp_path / "in.net.xml")
