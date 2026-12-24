"""Roads that end at the map's signal node, on small made-up networks built by netconvert."""

from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest
from pyproj import Transformer

from astra_sumo.core import osm_workflow
from astra_sumo.core.candidate_contracts import file_sha256
from astra_sumo.core.command_runner import run_command
from astra_sumo.core.stop_lines import _loop_place, end_roads_at_signal_nodes, read_signal_net
from native_sumo import start_sumo

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

ORIGIN = (550000.0, 5800000.0)
PLACES = {"far": (-300, 0), "w": (-200, 0), "mid": (-20, 0), "e": (200, 0), "s": (0, -200), "n": (0, 200)}
ROAD = "100#1"
WIDE = "-20,-20 20,-20 20,20 -20,20"


def _lonlat(x: float, y: float) -> tuple[float, float]:
    return Transformer.from_crs("EPSG:32632", "EPSG:4326", always_xy=True).transform(ORIGIN[0] + x, ORIGIN[1] + y)


def _run(*arguments: str) -> None:
    done = run_command(["netconvert", *arguments])
    assert done.returncode == 0, done.stderr


def _net(tmp_path: Path, *, first_piece_lanes: int = 1, lanes: int = 1, mid_type: str = "priority", short_piece: bool = False,
         two_way: bool = True, shape: str | None = None) -> Path:
    """A signalled crossing at (0, 0). Way 100 leads to it from the west, in two pieces that meet at w or, 20 m before the
    crossing, at mid. The other ways are 200 to the east, 300 to the south and 400 to the north."""
    nodes, edges = ET.Element("nodes"), ET.Element("edges")
    for name, place in (*PLACES.items(), ("centre", (0, 0))):
        x, y = _lonlat(*place)
        kind = {"centre": "traffic_light", "mid": mid_type}.get(name, "priority")
        if name == "mid" and not short_piece:
            continue
        ET.SubElement(nodes, "node", id=name, x=f"{x:.9f}", y=f"{y:.9f}", type=kind)
    split = "mid" if short_piece else "w"
    roads = [("90", "far", "w", 1), ("100#0", "w", "mid", first_piece_lanes), (ROAD, "mid", "centre", 1)] if short_piece else [
        ("100#0", "far", "w", first_piece_lanes), (ROAD, "w", "centre", lanes)]
    if two_way:
        roads += [("-100#1", "centre", split, 1), *([("-100#0", "mid", "w", 1)] if short_piece else [])]
    for way, end in (("200", "e"), ("300", "s"), ("400", "n")):
        roads += [(way, "centre", end, 1), (f"-{way}", end, "centre", 1)]
    for road, start, end, lanes in roads:
        ET.SubElement(edges, "edge", {"id": road, "from": start, "to": end, "numLanes": str(lanes), "speed": "13.89"})
    for name, root in (("n", nodes), ("e", edges)):
        ET.ElementTree(root).write(tmp_path / f"{name}.xml")
    net = tmp_path / "net.net.xml"
    _run("-n", str(tmp_path / "n.xml"), "-e", str(tmp_path / "e.xml"), "--proj.utm", "true", "--no-turnarounds", "true",
         "--precision", "6", "-o", str(net))
    if shape:
        x, y = (float(ET.parse(net).find("junction[@id='centre']").get(key)) for key in "xy")
        points = " ".join(f"{float(a) + x},{float(b) + y}" for a, b in (point.split(",") for point in shape.split()))
        (tmp_path / "shape.xml").write_text(f'<nodes><node id="centre" shape="{points}"/></nodes>')
        _run("-s", str(net), "-n", str(tmp_path / "shape.xml"), "--precision", "6", "-o", str(tmp_path / "wide.net.xml"))
        return tmp_path / "wide.net.xml"
    return net


def _lengths(net: Path) -> dict[str, float]:
    return {edge.get("id"): float(edge.find("lane").get("length")) for edge in ET.parse(net).iter("edge") if not edge.get("function")}


def _shapes(net: Path) -> dict[str, list[str]]:
    return {edge.get("id"): [lane.get("shape") for lane in edge.findall("lane")]
            for edge in ET.parse(net).iter("edge") if not edge.get("function")}


def _links(net: Path) -> set[tuple[str | None, ...]]:
    return {tuple(row.get(key) for key in ("from", "to", "fromLane", "toLane", "tl", "linkIndex", "state"))
            for row in ET.parse(net).iter("connection") if not row.get("from").startswith(":")}


def _programs(net: Path) -> list[list[tuple[str | None, str | None]]]:
    return [[(phase.get("duration"), phase.get("state")) for phase in program] for program in ET.parse(net).iter("tlLogic")]


def _end_place(net: Path, road: str) -> tuple[float, float]:
    """Where a road ends, in metres from the middle of the crossing."""
    root = ET.parse(net).getroot()
    lane = next(edge for edge in root.iter("edge") if edge.get("id") == road).find("lane")
    middle = root.find("junction[@id='centre']")
    return tuple(float(value) - float(middle.get(key)) for value, key in zip(lane.get("shape").split()[-1].split(","), "xy"))


def _end(net: Path) -> float:
    return _end_place(net, ROAD)[0]


def _osm(tmp_path: Path, x: float, ways: tuple[str, ...] = ("100",), y: float = 0.0, others_of: Path | None = None) -> Path:
    """The map: a signal node at (x, y) in the middle of each of the named ways, and with ``others_of`` a signal node at the
    end of each other approach of that net."""
    root = ET.Element("osm", version="0.6")
    places = {"signal": (x, y), "begin": (-300, 0), "end": (300, 0)}
    if others_of is not None:
        places |= {way: _end_place(others_of, f"-{way}") for way in ("200", "300", "400")}
    numbers = {name: str(number) for number, name in enumerate(places, 1)}
    for name, place in places.items():
        lon, lat = _lonlat(*place)
        node = ET.SubElement(root, "node", id=numbers[name], lon=f"{lon:.9f}", lat=f"{lat:.9f}")
        if name not in ("begin", "end"):
            ET.SubElement(node, "tag", k="highway", v="traffic_signals")
    for way, signal in [*((way, "signal") for way in ways), *((name, name) for name in places if name.isdigit())]:
        element = ET.SubElement(root, "way", id=way)
        for name in ("begin", signal, "end"):
            ET.SubElement(element, "nd", ref=numbers[name])
        ET.SubElement(element, "tag", k="highway", v="primary")
    path = tmp_path / "map.osm.xml"
    ET.ElementTree(root).write(path)
    return path


def _row(report: dict, road: str = ROAD) -> dict:
    return next(row for row in report["roads"] if row["road"] == road)


def _others_unchanged(before: Path, after: Path, but: set[str]) -> None:
    old, new = _lengths(before), _lengths(after)
    assert old.keys() - but == new.keys() - but
    assert all(abs(old[road] - new[road]) <= 0.1 for road in old.keys() - but)
    assert _programs(before) == _programs(after)


def test_an_end_on_the_signal_node_stays(tmp_path: Path) -> None:
    net = _net(tmp_path)
    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, _end(net), others_of=net), output_dir=tmp_path / "out")
    assert (report["status"], report["net_file"]) == ("no_effect", str(net))
    assert _row(report)["state"] == "in_place"


def test_a_move_under_three_metres_is_listed_and_not_built(tmp_path: Path) -> None:
    net = _net(tmp_path)
    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, _end(net) - 2, others_of=net), output_dir=tmp_path / "out")
    row = _row(report)
    assert (row["state"], row["move_m"], row["reasons"]) == ("not_moved", pytest.approx(-2, abs=0.05), ["move_under_3_m"])
    assert report["counts"] == {"in_place": 3, "not_moved": 1} and report["reasons"] == {"move_under_3_m": 1}
    assert (report["status"], report["net_file"]) == ("no_effect", str(net))


def test_a_road_that_ends_late_is_shortened_and_nothing_else_changes(tmp_path: Path) -> None:
    net = _net(tmp_path)
    osm = _osm(tmp_path, _end(net) - 6, others_of=net)
    inputs = [file_sha256(net), file_sha256(osm)]
    report = end_roads_at_signal_nodes(net_file=net, osm_file=osm, output_dir=tmp_path / "out")
    built = Path(report["net_file"])
    assert report["status"] == "measured" and built != net
    assert _end(built) == pytest.approx(_end(net) - 6, abs=0.05)
    assert _lengths(built)[ROAD] == pytest.approx(_lengths(net)[ROAD] - 6, abs=0.05)
    _others_unchanged(net, built, {ROAD})
    assert _links(built) == _links(net)
    # The approaches that end at their node are in the file as they were.
    assert [_row(report, road)["state"] for road in ("-200", "-300", "-400")] == ["in_place"] * 3
    assert {road: shape for road, shape in _shapes(built).items() if road != ROAD} == {
        road: shape for road, shape in _shapes(net).items() if road != ROAD}
    row = _row(report)
    assert (row["state"], row["node"], row["move_m"]) == ("moved", "1", pytest.approx(-6, abs=0.05))
    assert row["length_before_m"] - row["length_after_m"] == pytest.approx(6, abs=0.05)
    assert [file_sha256(net), file_sha256(osm)] == inputs
    assert report["inputs"]["net_file"]["sha256"] == inputs[0] and report["net_file_sha256"] == file_sha256(built)


def test_the_end_moves_past_the_start_of_a_short_last_piece(tmp_path: Path) -> None:
    net = _net(tmp_path, short_piece=True)
    assert _lengths(net)[ROAD] < 13
    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, _end(net) - 13.5, others_of=net), output_dir=tmp_path / "out")
    built = Path(report["net_file"])
    assert report["status"] == "measured" and _row(report)["joined_pieces"] == ["100#0"]
    assert _end(built) == pytest.approx(_end(net) - 13.5, abs=0.5)
    _others_unchanged(net, built, {ROAD, "100#0"})
    # The road before leads into the joined road, and every way on over the crossing is there with its signal.
    expected = {(start, ROAD if end == "100#0" else end, *rest) for start, end, *rest in _links(net) if start != "100#0"}
    assert _links(built) == expected


@pytest.mark.parametrize(("variant", "reason"), [
    ({"mid_type": "traffic_light", "two_way": False}, "signal_between_the_pieces"),
    ({"first_piece_lanes": 2}, "other_lanes_on_the_piece_before"),
])
def test_pieces_that_differ_or_have_a_signal_between_them_stay_apart(tmp_path: Path, variant: dict, reason: str) -> None:
    net = _net(tmp_path, short_piece=True, **variant)
    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, _end(net) - 13.5, others_of=net), output_dir=tmp_path / "out")
    row = _row(report)
    assert (row["state"], row["reasons"]) == ("not_built", [reason])
    assert _lengths(Path(report["net_file"]))[ROAD] == _lengths(net)[ROAD]


@pytest.mark.parametrize(("place", "ways", "reason"), [
    ("centre", ("100",), "node_of_several_approaches"),
    ("centre", ("100", "300"), "car_roads_cross_at_the_node"),
    (-25, ("100",), "move_over_20_m"),
    (-6, ("555",), "node_on_another_osm_way"),
])
def test_the_rule_is_silent_where_the_node_does_not_speak_for_this_road(tmp_path: Path, place, ways, reason: str) -> None:
    net = _net(tmp_path)
    x = 0.0 if place == "centre" else _end(net) + place
    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, x, ways), output_dir=tmp_path / "out")
    row = _row(report)
    assert row["state"] == "silent" and reason in row["reasons"]
    assert (report["status"], report["net_file"]) == ("no_effect", str(net))


def test_a_road_without_a_signal_node_on_its_way_is_listed(tmp_path: Path) -> None:
    net = _net(tmp_path)
    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, _end(net) - 6, y=-30), output_dir=tmp_path / "out")
    assert {row["road"]: row["reasons"] for row in report["roads"]} == dict.fromkeys(
        (ROAD, "-200", "-300", "-400"), ["no_signal_node_on_the_way"])


def test_a_road_that_ends_early_goes_on_to_the_node(tmp_path: Path) -> None:
    net = _net(tmp_path, shape=WIDE)
    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, _end(net) + 6, others_of=net), output_dir=tmp_path / "out")
    built = Path(report["net_file"])
    assert report["status"] == "measured" and _row(report)["state"] == "moved"
    assert _lengths(built)[ROAD] == pytest.approx(_lengths(net)[ROAD] + 6, abs=0.5)
    _others_unchanged(net, built, {ROAD})
    assert _links(built) == _links(net)


@pytest.mark.parametrize(("lanes", "shape", "metres"), [(2, None, -6), (3, WIDE, 6)])
@pytest.mark.parametrize("point", [0, -1])
def test_a_road_is_not_moved_when_one_lane_stays_behind(
        tmp_path: Path, lanes: int, shape: str | None, metres: float, point: int) -> None:
    net = _net(tmp_path, first_piece_lanes=lanes, lanes=lanes, shape=shape)
    osm = _osm(tmp_path, _end(net) + metres, others_of=net)
    whole = end_roads_at_signal_nodes(net_file=net, osm_file=osm, output_dir=tmp_path / "whole")
    assert _row(whole)["state"] == "moved"
    before, after = (_shapes(Path(path))[ROAD][1].split() for path in (net, whole["net_file"]))
    assert float(after[-1].split(",")[0]) - float(before[-1].split(",")[0]) == pytest.approx(metres, abs=0.5)

    def one_lane_apart(command, **options):
        """netconvert, but the lane beside the middle one ends where it ended, or begins 5 m further on."""
        done = run_command(command, **options)
        if "--output-file" in command:
            output = Path(command[command.index("--output-file") + 1])
            tree = ET.parse(output)
            lane = next(edge for edge in tree.iter("edge") if edge.get("id") == ROAD).find("lane")
            points = lane.get("shape").split()
            x, y = _shapes(net)[ROAD][0].split()[point].split(",")
            points[point] = f"{float(x) + (5 if point == 0 else 0)},{y}"
            lane.set("shape", " ".join(points))
            tree.write(output)
        return done

    report = end_roads_at_signal_nodes(net_file=net, osm_file=osm, output_dir=tmp_path / "out", command_runner=one_lane_apart)
    row = _row(report)
    assert (row["state"], row["reasons"]) == ("not_built", ["lanes_do_not_move_together"])
    assert (report["status"], report["net_file"]) == ("no_effect", str(net))


def test_a_road_does_not_go_on_into_a_stream_that_crosses(tmp_path: Path) -> None:
    net = _net(tmp_path, shape=WIDE)
    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, _end(net) + 19, others_of=net), output_dir=tmp_path / "out")
    row = _row(report)
    assert (row["state"], row["reasons"]) == ("not_built", ["another_stream_crosses_before_the_node"])
    assert report["net_file"] == str(net)


def _net_with_a_lane_that_only_walkers_enter(tmp_path: Path) -> Path:
    """A road of 2 lanes and 28 m to an actuated signal. Cars enter its left lane; the right one begins at a walking area."""
    places = {"far": (-200, 0), "w": (-38, 0), "centre": (0, 0), "e": (200, 0), "s": (0, -200), "n": (0, 200)}
    rows = ['<nodes>']
    for name, place in places.items():
        x, y = _lonlat(*place)
        rows.append(f'<node id="{name}" x="{x:.9f}" y="{y:.9f}" type="{"traffic_light" if name == "centre" else "priority"}"/>')
    (tmp_path / "n.xml").write_text("\n".join([*rows, "</nodes>"]))
    roads = [("100#0", "far", "w", 1), (ROAD, "w", "centre", 2), ("200", "centre", "e", 1), ("-200", "e", "centre", 1),
             ("300", "centre", "s", 1), ("-300", "s", "centre", 1), ("400", "centre", "n", 1), ("-400", "n", "centre", 1)]
    (tmp_path / "e.xml").write_text("<edges>" + "".join(
        f'<edge id="{road}" from="{start}" to="{end}" numLanes="{lanes}" speed="13.89"/>' for road, start, end, lanes in roads) + "</edges>")
    (tmp_path / "c.xml").write_text(f'<connections><connection from="100#0" to="{ROAD}" fromLane="0" toLane="1"/></connections>')
    net = tmp_path / "net.net.xml"
    _run("-n", str(tmp_path / "n.xml"), "-e", str(tmp_path / "e.xml"), "-x", str(tmp_path / "c.xml"), "--proj.utm", "true",
         "--no-turnarounds", "true", "--walkingareas", "true", "--tls.default-type", "actuated", "--precision", "6", "-o", str(net))
    return net


def _sumo_loops(net: Path) -> set[tuple[str, float]]:
    """Where SUMO itself puts the loops of the actuated signals."""
    sumo = start_sumo(["sumo", "-n", str(net), "--no-step-log", "--no-warnings"], label=net.name)
    try:
        return {(sumo.inductionloop.getLaneID(loop), round(sumo.inductionloop.getPosition(loop), 1))
                for loop in sumo.inductionloop.getIDList()}
    finally:
        sumo.close()


def test_a_road_stays_when_its_signal_loop_would_land_where_no_car_drives(tmp_path: Path) -> None:
    net = _net_with_a_lane_that_only_walkers_enter(tmp_path)
    before = read_signal_net(net)
    assert _loop_place(before, f"{ROAD}_0")[0] == f"{ROAD}_0"
    # The road 6 m shorter, as netconvert builds it: SUMO sends the loop of the right lane back to the walking area.
    (tmp_path / "shorter.xml").write_text(f'<edges><edge id="{ROAD}" endOffset="6"/></edges>')
    shorter = tmp_path / "shorter.net.xml"
    _run("-s", str(net), "-e", str(tmp_path / "shorter.xml"), "--offset.disable-normalization", "true", "--precision", "6",
         "-o", str(shorter))
    after = read_signal_net(shorter)
    assert "_w" in _loop_place(after, f"{ROAD}_0")[0]
    # The rule read here is the one of the installed SUMO.
    for path, view in ((net, before), (shorter, after)):
        places = [_loop_place(view, lane) for road in view.edges for lane in view.signalled_car_lanes(road)]
        assert {(lane, round(place, 1)) for lane, place in places} == _sumo_loops(path)

    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, _end(net) - 6, others_of=net), output_dir=tmp_path / "out")
    row = _row(report)
    assert (row["state"], row["reasons"]) == ("not_built", ["signal_loop_where_no_car_drives"])
    assert (report["status"], report["net_file"]) == ("no_effect", str(net))


def test_a_failed_compile_keeps_the_net(tmp_path: Path) -> None:
    net = _net(tmp_path)
    before = file_sha256(net)
    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, _end(net) - 6, others_of=net), output_dir=tmp_path / "out",
                                       command_runner=lambda command, **_: {"returncode": 1, "stderr": "no"})
    assert (report["status"], report["net_file"]) == ("blocked", str(net))
    assert _row(report)["state"] == "not_built"
    assert file_sha256(net) == before and not list((tmp_path / "out").glob("*.net.xml"))


@pytest.mark.parametrize("damage", ["length", "link", "program"])
def test_a_net_that_changed_elsewhere_is_not_taken(tmp_path: Path, damage: str) -> None:
    net = _net(tmp_path)

    def damaging(command, **options):
        done = run_command(command, **options)
        output = Path(command[command.index("--output-file") + 1])
        tree = ET.parse(output)
        if damage == "length":
            next(edge for edge in tree.iter("edge") if edge.get("id") == "100#0").find("lane").set("length", "50")
        elif damage == "link":
            root = tree.getroot()
            root.remove(next(row for row in root.iter("connection") if row.get("from") == "-300"))
        else:
            tree.getroot().find("tlLogic").find("phase").set("duration", "77")
        tree.write(output)
        return done

    report = end_roads_at_signal_nodes(net_file=net, osm_file=_osm(tmp_path, _end(net) - 6, others_of=net), output_dir=tmp_path / "out",
                                       command_runner=damaging)
    assert report["net_file"] == str(net) and _row(report)["state"] == "not_built"


def test_the_build_moves_road_ends_only_when_asked(tmp_path: Path, monkeypatch) -> None:
    calls = []

    def moved(**request):
        calls.append(request)
        return {"status": "measured", "net_file": str(tmp_path / "moved.net.xml")}

    monkeypatch.setattr(osm_workflow.cleanup, "end_roads_at_signal_nodes", moved)
    for asked in (False, True):
        run = osm_workflow.cleanup._Run(net_file=tmp_path / "core.net.xml", osm_file=tmp_path / "map.osm.xml", output_dir=tmp_path,
                                        netconvert_binary="netconvert", sumo_binary="sumo", timeout_seconds=1.0,
                                        stop_lines_at_signal_nodes=asked)
        osm_workflow.cleanup._end_roads_at_signal_nodes(run)
        assert len(calls) == asked
        assert run.net_file == tmp_path / ("moved.net.xml" if asked else "core.net.xml")
        assert (run.stop_lines_report is None) is not asked
    assert calls[0]["net_file"] == tmp_path / "core.net.xml"
