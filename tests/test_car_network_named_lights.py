"""A light stops those the map names and nobody else on their road, on small networks built by netconvert."""

from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.car_network import named_lights, one_road_for_cars
from astra_sumo.core.car_network.model import Net, Roads
from astra_sumo.core.car_network.named_lights import leave_the_other_direction_free, stop_at_the_own_light
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

Node = tuple[float, float, str]
# A road from west to east and a street from the north that meet at j. The stop line of those who come from the west stands at s, 40 m before.
NODES: dict[str, Node] = {"w": (-300, 0, "priority"), "s": (-40, 0, "traffic_light"), "j": (0, 0, "priority"), "e": (300, 0, "priority"),
                          "n": (0, 300, "priority")}
ROADS = ("w", "s"), ("s", "j"), ("j", "e"), ("j", "n")
FORWARD, BACKWARD = {"traffic_signals:direction": "forward"}, {"traffic_signals:direction": "backward"}


def _city(tmp_path: Path, lights: dict[tuple[float, float], dict[str, str]], *, nodes: dict[str, Node] = NODES, roads: tuple[tuple[str, str], ...] = ROADS,
          one_way: tuple[tuple[str, str], ...] = (), lanes: int = 1, links: str = "", turned: bool = False) -> tuple[Net, Path]:
    """The network, with a road in each direction named after its two nodes, and its map, both in metres. ``lights``: the stop lines of the
    map by their place on the road from west to east, with their tags. ``turned``: the map has that road drawn from east to west."""
    edges = [pair for pair in (*roads, *((b, a) for a, b in roads), *one_way)]
    texts = {"nod": "<nodes>" + "".join(f'<node id="{name}" x="{x}" y="{y}" type="{kind}"/>' for name, (x, y, kind) in nodes.items()) + "</nodes>",
             "edg": "<edges>" + "".join(f'<edge id="{a}_{b}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.89" disallow="pedestrian"/>'
                                        for a, b in edges) + "</edges>",
             "con": f"<connections>{links}</connections>"}
    for kind, text in texts.items():
        (tmp_path / f"in.{kind}.xml").write_text(text)
    net = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "-x", str(tmp_path / "in.con.xml"),
                        "--no-turnarounds", "true", "-o", str(net)])
    assert done.returncode == 0, done.stderr
    main = sorted({(x, y) for x, y, _kind in nodes.values() if y == 0} | set(lights), reverse=turned)
    osm = tmp_path / "map.osm.xml"
    osm.write_text("<osm>" + "".join(
        f'<node id="{number}" lon="{x}" lat="{y}">' + "".join(f'<tag k="{key}" v="{value}"/>' for key, value in (
            {"highway": "traffic_signals", **lights[x, y]} if (x, y) in lights else {}).items()) + "</node>" for number, (x, y) in enumerate(main))
        + '<way id="9">' + "".join(f'<nd ref="{number}"/>' for number in range(len(main))) + '<tag k="highway" v="primary"/></way></osm>')
    return Net(net, tmp_path / "out.net.xml", 60.0), osm


def _stopped(roads: Roads) -> set[str]:
    return {link[0] for link in roads.lit}


@pytest.mark.parametrize(("turned", "tags"), [(False, FORWARD), (True, BACKWARD)])
def test_who_leaves_a_junction_passes_the_stop_line_of_the_others(tmp_path: Path, turned: bool, tags: dict[str, str]) -> None:
    net, osm = _city(tmp_path, {(-40, 0): tags}, turned=turned)
    before = Roads(net.root)
    assert _stopped(before) == {"w_s", "j_s"}
    report = leave_the_other_direction_free(net, osm)
    after = Roads(net.root)
    assert (report["status"], report["roads_freed"], report["kept"], report["lights_gone"]) == ("measured", 1, [], [])
    assert [row[:2] for row in report["freed"]] == [["s", "j_s"]] and abs(report["freed"][0][2]) < 5
    assert _stopped(after) == {"w_s"} and after.lights == {"s"}
    assert after.links == before.links and after.lanes == before.lanes


def test_without_an_osm_file_nothing_is_done(tmp_path: Path) -> None:
    net, _osm = _city(tmp_path, {})
    report = leave_the_other_direction_free(net, None)
    assert (report["status"], report["reason"], report["freed"]) == ("no_effect", "no_osm_file", [])
    assert _stopped(Roads(net.root)) == {"w_s", "j_s"}


@pytest.mark.parametrize("lights", [
    {(-40, 0): {}},  # the map does not say for whom
    {(-40, 0): {"traffic_signals:direction": "both"}},
    {(-44, 0): FORWARD, (-36, 0): BACKWARD},  # a foot crossing between two stop lines
    {(-100, 0): FORWARD},  # the stop line of another light
    {},
])
def test_a_light_that_is_not_for_one_direction_only_stops_both(tmp_path: Path, lights: dict[tuple[float, float], dict[str, str]]) -> None:
    net, osm = _city(tmp_path, lights)
    report = leave_the_other_direction_free(net, osm)
    assert (report["status"], report["freed"], report["kept"]) == ("no_effect", [], [])
    assert _stopped(Roads(net.root)) == {"w_s", "j_s"}


def test_where_roads_meet_the_light_is_for_all(tmp_path: Path) -> None:
    """The light stands at the junction. The map has only the stop line from the west; who comes from the east crosses the street from
    the north and waits all the same."""
    nodes = {**{name: node for name, node in NODES.items() if name != "s"}, "j": (0, 0, "traffic_light")}
    net, osm = _city(tmp_path, {(-8, 0): FORWARD}, nodes=nodes, roads=(("w", "j"), ("j", "e"), ("j", "n")))
    before = _stopped(Roads(net.root))
    report = leave_the_other_direction_free(net, osm)
    assert report["status"] == "no_effect" and not report["freed"]
    ((node, road, reason, others),) = report["kept"]
    assert (node, road, reason) == ("j", "e_j", "other roads cross its way or join it") and "n_j" in others
    assert _stopped(Roads(net.root)) == before == {"w_j", "e_j", "n_j"}


def test_a_light_that_stops_nobody_any_more_goes(tmp_path: Path) -> None:
    """The network has only the way out of the junction; the light on the map is for those who come in."""
    net, osm = _city(tmp_path, {(-40, 0): FORWARD}, roads=(("j", "e"), ("j", "n")), one_way=(("j", "s"), ("s", "w")))
    assert Roads(net.root).lights == {"s"}
    report = leave_the_other_direction_free(net, osm)
    assert (report["status"], report["roads_freed"], report["lights_gone"]) == ("measured", 1, ["s"])
    after = Roads(net.root)
    assert not after.lights and not net.root.findall("tlLogic") and set(after.ways["j_s"]) == {"s_w"}


def test_who_may_use_a_link_stays(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, {(-40, 0): FORWARD}, lanes=2, links='<connection from="j_s" to="s_w" fromLane="0" toLane="0" allow="bus taxi"/>'
                     '<connection from="j_s" to="s_w" fromLane="1" toLane="1"/>')
    before = Roads(net.root).links
    assert before["j_s", 0, "s_w", 0] == {"bus", "taxi"}
    assert leave_the_other_direction_free(net, osm)["roads_freed"] == 1
    after = Roads(net.root)
    assert after.links == before and _stopped(after) == {"w_s"}


TWO_ARMS = {**NODES, "t": (40, 0, "traffic_light")}
TWO_ROADS = ("w", "s"), ("s", "j"), ("j", "t"), ("t", "e"), ("j", "n")
TWO_LIGHTS = {(-40, 0): FORWARD, (40, 0): BACKWARD}


def test_a_place_where_a_link_would_be_lost_stays_and_the_others_are_mended(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net, osm = _city(tmp_path, TWO_LIGHTS, nodes=TWO_ARMS, roads=TWO_ROADS)
    before, element = Roads(net.root), named_lights._link_element
    monkeypatch.setattr(named_lights, "_link_element", lambda kind, link, **more: element("delete" if link[0] == "j_t" else kind, link, **more))
    report = leave_the_other_direction_free(net, osm)
    assert [row[1] for row in report["freed"]] == ["j_s"]
    assert report["kept"] == [["t", "j_t", "another link or lane would change"]]
    after = Roads(net.root)
    assert _stopped(after) == {"w_s", "e_t", "j_t"} and after.links == before.links


def test_a_network_that_netconvert_does_not_take_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net, osm = _city(tmp_path, TWO_LIGHTS, nodes=TWO_ARMS, roads=TWO_ROADS)
    before = ET.tostring(net.root)
    monkeypatch.setattr(Net, "convert", lambda self, *options, **patch: None)
    report = leave_the_other_direction_free(net, osm)
    assert (report["status"], report["reason"], report["freed"]) == ("blocked", "netconvert_could_not_set_the_links", [])
    assert ET.tostring(net.root) == before


def test_the_roads_stay_free_through_the_steps_that_follow(tmp_path: Path) -> None:
    """A junction between two stop lines, cleaned as a whole: every way over it passes one light."""
    net, osm = _city(tmp_path, TWO_LIGHTS, nodes=TWO_ARMS, roads=TWO_ROADS)
    report = one_road_for_cars(tmp_path / "in.net.xml", tmp_path / "clean.net.xml", osm_file=osm)
    assert report["status"] == "measured" and report["named_lights"]["roads_freed"] == 2
    roads = Roads(ET.parse(report["file"]).getroot())
    assert _stopped(roads) == {"w_s", "e_t"} and _stopped(Roads(net.root)) == {"w_s", "j_s", "e_t", "j_t"}


# The mirror of it: a road that runs free into a junction with a light

CROSSING: dict[str, Node] = {"w": (-300, 0, "priority"), "j": (0, 0, "traffic_light"), "e": (300, 0, "priority"), "n": (0, 300, "priority")}
ARMS = ("w", "j"), ("j", "e"), ("j", "n")
FREE = "".join(f'<connection from="w_j" to="{to}" fromLane="0" toLane="0" uncontrolled="true"/>' for to in ("j_e", "j_n"))


def test_a_road_stops_at_the_light_that_the_map_has_for_it(tmp_path: Path) -> None:
    net, osm = _city(tmp_path, {(-8, 0): FORWARD}, nodes=CROSSING, roads=ARMS, links=FREE)
    before = Roads(net.root)
    assert _stopped(before) == {"e_j", "n_j"}
    report = stop_at_the_own_light(net, osm)
    after = Roads(net.root)
    assert (report["status"], report["roads_stopped"], report["kept"]) == ("measured", 1, [])
    assert [row[:2] for row in report["stopped"]] == [["j", "w_j"]]
    assert _stopped(after) == {"w_j", "e_j", "n_j"} and after.links == before.links and after.lanes == before.lanes


@pytest.mark.parametrize("lights", [{}, {(-8, 0): BACKWARD}, {(-60, 0): FORWARD}])
def test_without_a_stop_line_of_its_own_a_road_stays_free(tmp_path: Path, lights: dict[tuple[float, float], dict[str, str]]) -> None:
    net, osm = _city(tmp_path, lights, nodes=CROSSING, roads=ARMS, links=FREE)
    assert stop_at_the_own_light(net, osm)["status"] == "no_effect"
    assert _stopped(Roads(net.root)) == {"e_j", "n_j"}
    assert stop_at_the_own_light(net, None)["reason"] == "no_osm_file"


def test_a_light_that_stopped_nobody_works_again(tmp_path: Path) -> None:
    links = "".join(f'<connection from="{a}" to="{b}" fromLane="0" toLane="0" uncontrolled="true"/>' for a, b in (("w_s", "s_j"), ("j_s", "s_w")))
    net, osm = _city(tmp_path, {(-40, 0): FORWARD}, links=links)
    assert Roads(net.root).lights == {"s"} and not net.root.findall("tlLogic")
    assert stop_at_the_own_light(net, osm)["roads_stopped"] == 1
    assert _stopped(Roads(net.root)) == {"w_s"} and len(net.root.findall("tlLogic")) == 1
    assert leave_the_other_direction_free(net, osm)["status"] == "no_effect"


def test_a_network_that_netconvert_does_not_take_stays_with_its_free_road(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net, osm = _city(tmp_path, {(-8, 0): FORWARD}, nodes=CROSSING, roads=ARMS, links=FREE)
    monkeypatch.setattr(Net, "convert", lambda self, *options, **patch: None)
    assert stop_at_the_own_light(net, osm)["status"] == "blocked" and _stopped(Roads(net.root)) == {"e_j", "n_j"}
