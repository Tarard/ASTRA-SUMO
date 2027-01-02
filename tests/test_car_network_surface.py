"""Two roads on one level never lie on the same ground: small networks built by netconvert."""

from __future__ import annotations

import itertools
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import shapely

from astra_sumo.core.car_network import surface
from astra_sumo.core.car_network.model import Net, Point, Roads, line_of, points_of, set_line
from astra_sumo.core.car_network.surface import keep_roads_apart, shared_ground
from astra_sumo.core.command_runner import run_command

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

CENTRE = 'spreadType="center"'


def _net(folder: Path, nodes: dict[str, tuple[float, float, str]], edges: dict[str, tuple[str, str, int, str]],
         tags: dict[str, dict[str, str]] | None = None, *options: str) -> Net:
    """``nodes``: x, y, type. ``edges``: from, to, lanes, further attributes."""
    texts = {
        "nod": "<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}" type="{kind}"/>' for n, (x, y, kind) in nodes.items()) + "</nodes>",
        "edg": "<edges>" + "".join(
            f'<edge id="{n}" from="{a}" to="{b}" numLanes="{count}" speed="13.89" disallow="pedestrian" {more}>'
            + "".join(f'<param key="{key}" value="{value}"/>' for key, value in (tags or {}).get(n, {}).items()) + "</edge>"
            for n, (a, b, count, more) in edges.items()) + "</edges>"}
    for kind, text in texts.items():
        (folder / f"in.{kind}.xml").write_text(text)
    done = run_command(["netconvert", "-n", str(folder / "in.nod.xml"), "-e", str(folder / "in.edg.xml"), "--no-turnarounds", "true",
                        *options, "-o", str(folder / "in.net.xml")])
    assert done.returncode == 0, done.stderr
    return Net(folder / "in.net.xml", folder / "out.net.xml", 120.0)


def _ended(net: Net, lines: dict[str, list[Point]]) -> Net:
    """The network with roads that have ends of their own, as the steps before this one leave it."""
    net.keep_ends()
    roads = Roads(net.root)
    for name, line in lines.items():
        set_line(roads.edges[name], line)
    tree = net.convert()
    assert tree is not None
    net.take(tree)
    return net


def _apart(net: Net) -> tuple[dict, Roads, Roads]:
    before = Roads(net.copy().root)
    report = keep_roads_apart(net)
    assert report["pairs_before"], "the roads have to share ground before"
    after = Roads(net.root)
    assert after.links == before.links and after.lit == before.lit
    return report, before, after


def _shared_m2(roads: Roads) -> float:
    return sum(row.m2 for row in shared_ground(roads, beside_only=False))


def _lane(roads: Roads, name: str, lane: int = 0) -> list[Point]:
    return points_of(roads.edges[name].findall("lane")[lane].get("shape", ""))


def _as_before(before: Roads, after: Roads, name: str) -> bool:
    return [lane.get("shape") for lane in before.edges[name].findall("lane")] == [lane.get("shape") for lane in after.edges[name].findall("lane")]


def _two_directions(folder: Path, lanes: int = 2, apart_m: float = 5.0, *options: str, tags: dict[str, dict[str, str]] | None = None) -> Net:
    """Two roads in opposite directions, drawn ``apart_m`` from each other."""
    return _net(folder, {"a": (0, 0, "priority"), "b": (400, 0, "priority"), "c": (400, apart_m, "priority"), "d": (0, apart_m, "priority")},
                {"east": ("a", "b", lanes, CENTRE), "west": ("c", "d", lanes, CENTRE)}, tags, *options)


def _merge(folder: Path, main: int, ramp: int, on: int) -> Net:
    """A motorway and a ramp that meet at 11 degrees and go on in one road, each drawn to the end of its line."""
    net = _net(folder, {"a": (0, 0, "priority"), "r": (0, -60, "priority"), "m": (300, 0, "priority"), "b": (600, 0, "priority")},
               {"main": ("a", "m", main, f'{CENTRE} priority="9"'), "ramp": ("r", "m", ramp, f'{CENTRE} priority="5"'),
                "on": ("m", "b", on, f'{CENTRE} priority="9"')})
    return _ended(net, {"main": [(0, 0), (297, 0)], "ramp": [(0, -60), (297, -0.6)], "on": [(303, 0), (600, 0)]})


def test_two_carriageways_share_the_move(tmp_path: Path) -> None:
    report, before, after = _apart(_two_directions(tmp_path))
    assert report["status"] == "measured" and report["m2_before"] > 400 and report["m2_after"] == 0 == _shared_m2(after)
    assert -1.0 < line_of(after, "east")[1][1] < -0.5 and 5.5 < line_of(after, "west")[1][1] < 6.0
    assert all(after.length(name) == pytest.approx(before.length(name), abs=2.0) for name in ("east", "west"))


def test_a_second_time_there_is_nothing_to_do(tmp_path: Path) -> None:
    net = _two_directions(tmp_path)
    assert keep_roads_apart(net)["status"] == "measured"
    assert keep_roads_apart(net) == {"status": "no_effect", "pairs_before": 0, "m2_before": 0}


def test_a_later_netconvert_keeps_the_places(tmp_path: Path) -> None:
    net = _merge(tmp_path, 2, 2, 2)
    _report, _before, after = _apart(net)
    again = net.convert()
    assert again is not None
    assert all(_as_before(after, Roads(again.getroot()), name) for name in after.edges)


@pytest.mark.parametrize("left_hand", [False, True])
def test_two_directions_on_one_line_keep_to_the_side_of_the_traffic(tmp_path: Path, left_hand: bool) -> None:
    net = _two_directions(tmp_path, 1, 0.0, *(("--lefthand", "true") if left_hand else ()))
    report, _before, after = _apart(net)
    assert report["m2_after"] == 0
    east, west = line_of(after, "east")[1][1], line_of(after, "west")[1][1]
    assert (east > 1.5 and west < -1.5) if left_hand else (east < -1.5 and west > 1.5)


def test_a_bridge_over_a_road_is_no_shared_ground(tmp_path: Path) -> None:
    net = _two_directions(tmp_path, tags={"east": {"bridge": "yes", "layer": "1"}})
    assert keep_roads_apart(net) == {"status": "no_effect", "pairs_before": 0, "m2_before": 0}


def test_two_approaches_of_one_light_stay_side_by_side(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "f": (200, 0, "priority"), "l": (290, 0, "traffic_light"), "n": (290, 100, "priority"),
                          "s": (290, -100, "priority"), "b": (400, 0, "priority")},
               {"in": ("a", "f", 2, ""), "ahead": ("f", "l", 2, 'priority="5"'), "right": ("f", "l", 1, 'shape="200,0 215,-3 290,-3"'),
                "north": ("n", "l", 1, ""), "out": ("l", "b", 2, ""), "south": ("l", "s", 1, "")})
    report, before, after = _apart(net)
    assert report["m2_before"] > 100 and _shared_m2(after) == 0 and report["roads_ended_where_clear"] == []
    assert all(after.length(name) > before.length(name) - 5 for name in ("ahead", "right"))
    assert _lane(after, "right")[-1][1] < _lane(after, "ahead", 0)[-1][1] - 3.0


def test_a_ramp_without_a_lane_of_its_own_ends_where_it_is_clear(tmp_path: Path) -> None:
    report, before, after = _apart(_merge(tmp_path, 2, 2, 2))
    assert report["m2_before"] > 50 and _shared_m2(after) == 0 and report["roads_ended_where_clear"] == ["ramp"]
    assert before.length("ramp") - 50 < after.length("ramp") < before.length("ramp") - 10
    assert all(abs(y) < 0.2 for _x, y in line_of(after, "main"))


def test_a_ramp_with_a_lane_of_its_own_is_drawn_in_front_of_it(tmp_path: Path) -> None:
    report, before, after = _apart(_merge(tmp_path, 3, 1, 4))
    assert report["m2_before"] > 30 and _shared_m2(after) == 0 and report["roads_ended_where_clear"] == []
    assert after.length("ramp") == pytest.approx(before.length("ramp"), abs=5)
    assert _lane(after, "ramp")[-1][1] == pytest.approx(_lane(after, "on", 0)[0][1], abs=1.0)
    assert _lane(after, "main", 2)[-1][1] == pytest.approx(_lane(after, "on", 3)[0][1], abs=1.0)


def test_two_roads_in_a_row_are_taken_back(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "m": (100, 0, "priority"), "b": (200, 0, "priority"), "c": (200, -80, "priority")},
               {"first": ("a", "m", 2, CENTRE), "second": ("m", "b", 2, CENTRE), "off": ("m", "c", 1, CENTRE)})
    report, before, after = _apart(_ended(net, {"first": [(0, 0), (102, 0)], "second": [(99, 0), (200, 0)], "off": [(108, -7), (200, -80)]}))
    assert report["m2_before"] > 10 and _shared_m2(after) == 0
    assert _lane(after, "second")[0][0] - _lane(after, "first")[-1][0] >= 1.9
    assert all(before.length(name) - after.length(name) < 9 for name in ("first", "second"))


def _side_street(folder: Path, length_m: float, x: float = 100.0) -> Net:
    """A side street that is drawn on over the road it leads into."""
    net = _net(folder, {"a": (0, 0, "priority"), "s": (x, length_m, "priority"), "m": (100, 0, "priority"), "b": (200, 0, "priority")},
               {"main": ("a", "m", 2, f'{CENTRE} priority="9"'), "side": ("s", "m", 1, f'{CENTRE} priority="3"'),
                "on": ("m", "b", 2, f'{CENTRE} priority="9"')})
    return _ended(net, {"main": [(0, 0), (103, 0)], "side": [(x, length_m), (x, -1)], "on": [(106, 0), (200, 0)]})


def test_a_side_street_ends_before_the_road_it_leads_into(tmp_path: Path) -> None:
    report, before, after = _apart(_side_street(tmp_path, 100))
    assert report["m2_before"] > 10 and report["m2_after"] == 0 and report["roads_ended_where_clear"] == ["side"]
    assert _as_before(before, after, "main") and 3.2 < _lane(after, "side")[-1][1] < 5.0


def test_a_side_street_too_short_to_end_earlier_stays(tmp_path: Path) -> None:
    report, before, after = _apart(_side_street(tmp_path, 9, 94))
    assert report["status"] == "no_effect" and report["refused"][0][3] == "they cross, and neither can end before the other"
    assert all(_as_before(before, after, name) for name in before.edges)


def test_two_directions_round_a_corner_part_on_both_sides_of_it(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (100, -60, "priority"), "c": (100, -58, "priority"), "d": (0, 2, "priority")},
               {"out": ("a", "b", 1, f'{CENTRE} shape="0,0 50,0 50,-60 100,-60"'),
                "back": ("c", "d", 1, f'{CENTRE} shape="100,-58 52,-58 52,2 0,2"')})
    report, before, after = _apart(net)
    assert report["m2_before"] > 100 and report["m2_after"] == 0 and report["refused"] == []
    assert all(after.length(name) == pytest.approx(before.length(name), abs=3) for name in ("out", "back"))


def test_a_junction_gets_an_outline_where_netconvert_covers_the_roads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = itertools.cycle([99.0, 1.0])  # first for the junction as netconvert drew it, then for the outline
    monkeypatch.setattr(surface, "_covered_m2", lambda _outline, _roads: next(answers))
    report, _before, after = _apart(_merge(tmp_path, 3, 1, 4))
    assert report["junctions_with_an_outline"] == ["m"] and report["m2_after"] == 0 == _shared_m2(after)
    assert _lane(after, "main")[-1][0] == pytest.approx(297, abs=0.5) and _lane(after, "on")[0][0] == pytest.approx(303, abs=0.5)


@pytest.mark.parametrize("at_a_light", [True, False])
def test_a_road_in_front_of_a_light_keeps_its_length(at_a_light: bool) -> None:
    """A bend that is moved to its inner side gets shorter; where cars queue the road begins earlier instead."""
    road = surface._Road(np.array([[0.0, 0.0], [30.0, 0.0], [30.0, -30.0]]), [(0.0, 3.2)], at_a_light)
    road.aside[:] = 0.8  # to the right, as the road bends
    assert shapely.LineString(road.drawn()).length == pytest.approx(60.0 if at_a_light else 58.4, abs=0.1)
    assert road.drawn()[-1] == pytest.approx([29.2, -30.0], abs=0.02)  # the stop line stays where it is


def test_two_roads_that_end_at_one_long_junction_can_still_run_beside_each_other(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "m": (100, 0, "priority"), "b": (200, 1, "priority"), "c": (100, 80, "priority")},
               {"east": ("a", "m", 1, CENTRE), "west": ("b", "m", 1, CENTRE), "on": ("m", "c", 1, CENTRE)})
    report, _before, after = _apart(_ended(net, {"east": [(0, 0), (99, 0)], "west": [(200, 1), (85, 1), (60, 20)], "on": [(104, 6), (100, 80)]}))
    assert report["m2_before"] > 20 and report["m2_after"] == 0 and report["refused"] == []
    assert after.length("east") > 95 and after.length("west") > 140


def test_roads_without_room_stay_and_another_place_is_settled(tmp_path: Path) -> None:
    """Two times five lanes on one line would have to move 8 m each. Every place is settled or refused by itself."""
    net = _net(tmp_path, {"a": (0, 0, "priority"), "b": (400, 0, "priority"), "c": (400, 1, "priority"), "d": (0, 1, "priority"),
                          "e": (0, 500, "priority"), "f": (400, 500, "priority"), "g": (400, 505, "priority"), "h": (0, 505, "priority")},
               {"wide1": ("a", "b", 5, CENTRE), "wide2": ("c", "d", 5, CENTRE), "east": ("e", "f", 2, CENTRE), "west": ("g", "h", 2, CENTRE)})
    report, before, after = _apart(net)
    ((_m2, first, second, reason),) = report["refused"]
    assert (first, second) == ("wide1", "wide2") and ("no room" in reason or "would move" in reason)
    assert _as_before(before, after, "wide1") and _as_before(before, after, "wide2")
    assert report["pairs_after"] == 1 and [row[1:] for row in report["settled"]] == [["east", "west"]]


def test_a_piece_shorter_than_a_car_stays(tmp_path: Path) -> None:
    net = _net(tmp_path, {"a": (0, 0, "priority"), "m": (100, 0, "priority"), "n": (108, -2, "priority"), "b": (200, 0, "priority"),
                          "c": (200, -60, "priority")},
               {"in": ("a", "m", 2, CENTRE), "on": ("m", "b", 2, CENTRE), "piece": ("m", "n", 1, CENTRE), "off": ("n", "c", 1, CENTRE)})
    report, before, after = _apart(_ended(net, {"in": [(0, 0), (99, 0)], "on": [(100.5, 0), (200, 0)], "piece": [(100.5, -2), (106.5, -2)],
                                                "off": [(112, -6), (200, -60)]}))
    assert report["status"] == "no_effect" and [row[3] for row in report["refused"]] == ["a piece shorter than a car"]
    assert all(_as_before(before, after, name) for name in before.edges)


@pytest.mark.parametrize(("limit", "value", "reason"), [
    ("_BEND_DEG", -1.0, "would bend"), ("_MOST_M", 0.4, "would move"), ("_LOST_SHARE", -1.0, "would lose")])
def test_a_road_that_would_be_spoilt_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, value: float, reason: str) -> None:
    if limit == "_LOST_SHARE":
        monkeypatch.setattr(surface, "_LOST_M", -1.0)
    monkeypatch.setattr(surface, limit, value)
    report, before, after = _apart(_two_directions(tmp_path))
    assert report["status"] == "no_effect" and reason in report["refused"][0][3]
    assert all(_as_before(before, after, name) for name in before.edges)


def test_gaps_without_a_solution_count_as_no_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_end(*_args: object, **_more: object) -> None:
        raise RuntimeError("Maximum number of iterations reached.")

    monkeypatch.setattr(surface, "nnls", no_end)
    report, before, after = _apart(_two_directions(tmp_path))
    assert report["status"] == "no_effect" and "no room beside" in report["refused"][0][3]
    assert all(_as_before(before, after, name) for name in before.edges)


def test_a_road_that_netconvert_draws_elsewhere_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(surface, "_misdrawn", lambda plan, name, _after: {plan.nodes(name)[0]: "netconvert ends it 9 m from its place"})
    report, before, after = _apart(_two_directions(tmp_path))
    assert report["status"] == "no_effect" and "netconvert ends it" in report["refused"][0][3]
    assert all(_as_before(before, after, name) for name in before.edges)


def test_without_a_drawing_the_network_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net = _two_directions(tmp_path)
    monkeypatch.setattr(Net, "convert", lambda _self: None)
    report, before, after = _apart(net)
    assert report["status"] == "blocked" and report["reason"] == "netconvert_could_not_draw_the_roads"
    assert all(_as_before(before, after, name) for name in before.edges)


def test_a_drawing_that_changes_a_link_is_not_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    net, drawn = _merge(tmp_path, 2, 2, 2), Net.convert

    def without_a_link(self: Net) -> ET.ElementTree | None:
        tree = drawn(self)
        assert tree is not None
        tree.getroot().remove(next(link for link in tree.getroot().findall("connection") if link.get("from") == "ramp"))
        return tree

    monkeypatch.setattr(Net, "convert", without_a_link)
    report, _before, _after = _apart(net)
    assert report["status"] == "blocked" and report["reason"] == "a_link_between_two_roads_changed"
