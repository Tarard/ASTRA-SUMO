"""`astra network check-change`: faults an edit made, changes outside the declared list, and silence where nothing broke."""

import json
import os
from pathlib import Path
import random
import subprocess
import xml.etree.ElementTree as ET

import pytest

from astra_sumo import cli
from astra_sumo.core.network.change_check import LEFT_OUT, NOT_COMPARED, TOLERANCES, check_network_change, read_declared

ARMS = {"w": (-200, 0), "e": (200, 0), "s": (0, -200), "n": (0, 200)}


def _netconvert() -> str:
    sumo = pytest.importorskip("sumo")
    binary = Path(sumo.__file__).parent / "bin" / ("netconvert.exe" if os.name == "nt" else "netconvert")
    if not binary.is_file():
        pytest.skip("The SUMO package binaries are required.")
    return str(binary)


def _build(directory: Path, *, cut: bool = False) -> Path:
    """One signalled crossing of two-lane roads in from w, e, s and n; ``cut`` parts the road from w in two."""
    directory.mkdir(parents=True)
    nodes = {**ARMS, **({"m": (-100, 0)} if cut else {})}
    ways = [(f"{arm}_in", arm, "c") for arm in ARMS] + [(f"{arm}_out", "c", arm) for arm in ARMS]
    if cut:
        ways = [way for way in ways if way[0] != "w_in"] + [("w_in", "w", "m"), ("w_in2", "m", "c")]
    (directory / "n.nod.xml").write_text('<nodes><node id="c" x="0" y="0" type="traffic_light"/>' + "".join(
        f'<node id="{name}" x="{x}" y="{y}"/>' for name, (x, y) in nodes.items()) + "</nodes>", encoding="utf-8")
    (directory / "n.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{name}" from="{start}" to="{end}" numLanes="2" speed="13.89"/>' for name, start, end in ways)
        + "</edges>", encoding="utf-8")
    subprocess.run([_netconvert(), "--node-files", "n.nod.xml", "--edge-files", "n.edg.xml", "--no-turnarounds", "true",
                    "--output-file", "x.net.xml"], cwd=directory, check=True, capture_output=True)
    return directory / "x.net.xml"


@pytest.fixture(scope="module")
def net(tmp_path_factory) -> Path:
    return _build(tmp_path_factory.mktemp("net") / "plain")


def _edited(net: Path, target: Path, edit) -> Path:
    tree = ET.parse(net)
    edit(tree.getroot())
    tree.write(target)
    return target


def _links(root: ET.Element, start: str, end: str) -> list[ET.Element]:
    return [link for link in root.iter("connection") if (link.get("from"), link.get("to")) == (start, end)]


def _set_states(root: ET.Element, change) -> None:
    for phase in root.iter("phase"):
        phase.set("state", "".join(change(index, letter) for index, letter in enumerate(phase.get("state"))))


def _check(tmp_path: Path, before: Path, after: Path, declared: str = "", **options) -> dict:
    declared_file = None
    if declared:
        declared_file = tmp_path / "declared.csv"
        declared_file.write_text("kind,id,to,why\n" + declared, encoding="utf-8")
    return check_network_change(before_file=before, after_file=after, output_dir=tmp_path / "out",
                                declared_file=declared_file, **options)


def _faults(report: dict) -> set[tuple[str, str]]:
    return {(row["check"], row["road"]) for row in report["faults"]}


def test_the_same_network_passes_and_the_report_is_written(net, tmp_path):
    report = _check(tmp_path, net, net)
    assert report["status"] == "pass" and not report["faults"] and not report["changes_outside_declared"]
    assert json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))["before_sha256"] == report["after_sha256"]


def test_a_road_cut_in_two_loses_no_way(net, tmp_path):
    report = _check(tmp_path, net, _build(tmp_path / "cut", cut=True), "road,w_in*,,cut in two\n")
    assert not report["faults"]
    assert report["changes_declared"]["road new"] == 1


def test_a_lost_way_is_a_fault_even_at_a_declared_road(net, tmp_path):
    def edit(root):
        for link in _links(root, "w_in", "n_out"):
            root.remove(link)

    after = _edited(net, tmp_path / "after.net.xml", edit)
    report = _check(tmp_path, net, after, "road,w_in,,new lanes\n")
    assert ("way lost", "w_in") in _faults(report) and not report["changes_outside_declared"]


def test_an_expected_fault_is_told_apart_and_an_unanswered_line_is_named(net, tmp_path):
    def edit(root):
        for link in _links(root, "w_in", "n_out"):
            root.remove(link)

    after = _edited(net, tmp_path / "after.net.xml", edit)
    report = _check(tmp_path, net, after, "road,w_in,,left turn closed\nway lost,w_in,n_out,left turn closed\nroad,e_in,,a slip\n")
    assert report["status"] == "pass"
    assert [row["why"] for row in report["expected_faults"]] == ["left turn closed"]
    assert [line["id"] for line in report["declared_but_unchanged"]] == ["e_in"]


def test_a_link_that_never_gets_green(net, tmp_path):
    def edit(root):
        dark = {int(link.get("linkIndex")) for link in _links(root, "s_in", "n_out")}
        _set_states(root, lambda index, letter: "r" if index in dark else letter)

    report = _check(tmp_path, net, _edited(net, tmp_path / "after.net.xml", edit))
    assert _faults(report) == {("never green", "s_in")}
    assert [row["what"] for row in report["changes_outside_declared"]] == ["program"]


def test_half_of_the_planned_green_taken(net, tmp_path):
    def edit(root):
        taken = {int(link.get("linkIndex")) for link in _links(root, "w_in", "e_out")}
        for logic in root.iter("tlLogic"):
            for phase in list(logic.findall("phase")):
                if any(phase.get("state")[index] == "G" for index in taken):
                    half = str(float(phase.get("duration")) / 2)
                    second = ET.Element("phase", {**phase.attrib, "duration": half, "state": "".join(
                        "r" if index in taken else letter for index, letter in enumerate(phase.get("state")))})
                    phase.set("duration", half)
                    logic.insert(list(logic).index(phase) + 1, second)

    report = _check(tmp_path, net, _edited(net, tmp_path / "after.net.xml", edit))
    assert _faults(report) == {("planned green lost", "w_in")}


def test_two_crossing_streams_with_full_green(net, tmp_path):
    def edit(root):
        both = {int(link.get("linkIndex")) for pair in (("w_in", "e_out"), ("s_in", "n_out")) for link in _links(root, *pair)}
        first = next(root.iter("phase"))
        first.set("state", "".join("G" if index in both else letter for index, letter in enumerate(first.get("state"))))

    report = _check(tmp_path, net, _edited(net, tmp_path / "after.net.xml", edit))
    assert ("two crossing streams green", "s_in") in _faults(report)


def test_a_junction_that_forgets_that_a_left_turn_crosses_the_opposite_stream(net, tmp_path):
    def edit(root):
        junction = next(item for item in root.iter("junction") if item.get("id") == "c")
        for request in junction.findall("request"):
            request.set("foes", "0" * len(request.get("foes")))
            request.set("response", "0" * len(request.get("response")))

    report = _check(tmp_path, net, _edited(net, tmp_path / "after.net.xml", edit))
    assert {row["check"] for row in report["faults"]} == {"crossing streams no longer give way"}
    assert any(row["road"] == "e_in" and row["to"] == "s_out / w_in > e_out" for row in report["faults"])


def _forget(root: ET.Element, *streams: tuple[str, str]) -> None:
    """Take the crossing of two streams out of the table of junction c."""
    junction = next(item for item in root.iter("junction") if item.get("id") == "c")
    lanes = junction.get("intLanes").split()
    onward = {f"{link.get('from')}_{link.get('fromLane')}": link.get("via") for link in root.iter("connection")
              if link.get("from").startswith(":")}
    rows = []
    for stream in streams:
        found = []
        for link in _links(root, *stream):
            via = link.get("via")
            while via not in lanes:
                via = onward[via]
            found.append(lanes.index(via))
        rows.append(found)
    requests = {int(request.get("index")): request for request in junction.findall("request")}
    for one, others in ((rows[0], rows[1]), (rows[1], rows[0])):
        for index in one:
            for table in ("foes", "response"):
                bits = list(requests[index].get(table))
                for other in others:
                    bits[-1 - other] = "0"
                requests[index].set(table, "".join(bits))


def test_a_forgotten_crossing_is_found_behind_a_road_cut_before_the_light(net, tmp_path):
    cut = _build(tmp_path / "cut", cut=True)
    after = _edited(cut, tmp_path / "after.net.xml", lambda root: _forget(root, ("e_in", "s_out"), ("w_in2", "e_out")))
    report = _check(tmp_path, net, after, "road,w_in*,,cut in two\n")
    assert [(row["check"], row["road"], row["to"]) for row in report["faults"]] == [
        ("crossing streams no longer give way", "e_in", "s_out / w_in > e_out")]
    assert not report["crossings_not_compared"]


def test_a_crossing_that_is_new_is_a_change(net, tmp_path):
    before = _edited(net, tmp_path / "before.net.xml", lambda root: _forget(root, ("e_in", "s_out"), ("w_in", "e_out")))
    report = _check(tmp_path, before, net)
    assert not report["faults"]
    assert [(row["what"], row["id"], row["detail"]) for row in report["changes_outside_declared"]] == [
        ("crossing new", "e_in", "s_out / w_in > e_out")]


def test_a_crossing_that_cannot_be_compared_is_named(net, tmp_path):
    def edit(root):
        for road in root.iter("edge"):
            if road.get("id") == "w_in":
                road.set("id", "renamed")
        for link in root.iter("connection"):
            if link.get("from") == "w_in":
                link.set("from", "renamed")

    report = _check(tmp_path, net, _edited(net, tmp_path / "after.net.xml", edit))
    assert {row["network"] for row in report["crossings_not_compared"]} == {"before", "after"}
    assert all("w_in" in (row["road"] + row["to"]) for row in report["crossings_not_compared"] if row["network"] == "before")


def test_a_change_nobody_ordered_is_named_and_the_ordered_one_is_only_counted(net, tmp_path):
    def edit(root):
        for road in root.iter("edge"):
            if road.get("id") in ("w_out", "e_out"):
                for lane in road.findall("lane"):
                    lane.set("speed", "27.78")
            if road.get("id") == "s_in":
                ET.SubElement(road.findall("lane")[0], "stopOffset", value="4", exceptions="bicycle")

    after = _edited(net, tmp_path / "after.net.xml", edit)
    report = _check(tmp_path, net, after, "road,w_out,,faster\n")
    assert not report["faults"] and report["status"] == "review_required"
    assert {(row["what"], row["id"]) for row in report["changes_outside_declared"]} == {
        ("speed", "e_out"), ("stop line set back", "s_in")}
    assert report["changes_declared"] == {"speed": 1}


def _road(root: ET.Element, road_id: str) -> ET.Element:
    return next(road for road in root.iter("edge") if road.get("id") == road_id)


def _first_link(root: ET.Element, start: str, end: str, **attributes: str) -> None:
    _links(root, start, end)[0].attrib.update(attributes)


def _inside(root: ET.Element, start: str, end: str) -> ET.Element:
    via = _links(root, start, end)[0].get("via")
    return next(lane for lane in root.iter("lane") if lane.get("id") == via)


def _first_request(root: ET.Element, start: str, end: str) -> ET.Element:
    junction = next(item for item in root.iter("junction") if item.get("id") == "c")
    index = junction.get("intLanes").split().index(_links(root, start, end)[0].get("via"))
    return next(request for request in junction.findall("request") if int(request.get("index")) == index)


# One planted change for each thing SUMO reads of a network that changes how a car drives.
SETTINGS = {
    "keep clear": lambda root: _first_link(root, "w_in", "e_out", keepClear="0"),
    "sight distance": lambda root: _first_link(root, "w_in", "e_out", visibility="30"),
    "indirect turn": lambda root: _first_link(root, "w_in", "n_out", indirect="1"),
    "own conflicts": lambda root: ET.SubElement(_links(root, "w_in", "e_out")[0], "conflict", foeIndex="0"),
    "speed in the junction": lambda root: _inside(root, "w_in", "e_out").set("speed", "3"),
    "length in the junction": lambda root: _inside(root, "w_in", "e_out").set("length", "60"),
    "lane change in the junction": lambda root: _inside(root, "w_in", "e_out").set("changeLeft", "bus"),
    "waits in the junction": lambda root: _first_request(root, "w_in", "e_out").set("cont", "1"),
    "lane change, lane 0": lambda root: _road(root, "w_in").find("lane").set("changeLeft", "emergency"),
    "friction, lane 0": lambda root: _road(root, "w_in").find("lane").set("friction", "0.5"),
    "acceleration lane, lane 0": lambda root: _road(root, "w_in").find("lane").set("acceleration", "1"),
    "lane width, lane 0": lambda root: _road(root, "w_in").find("lane").set("width", "2.5"),
    "lane type, lane 0": lambda root: _road(root, "w_in").find("lane").set("type", "slow"),
    "lane of the other direction, lane 0": lambda root: ET.SubElement(_road(root, "w_in").find("lane"), "neigh", lane="w_out_1"),
    "access of other classes, lane 0": lambda root: _road(root, "w_in").find("lane").set("disallow", "truck"),
    "priority": lambda root: _road(root, "w_in").set("priority", "9"),
    "road type": lambda root: _road(root, "w_in").set("type", "slow"),
    "routing type": lambda root: _road(root, "w_in").set("routingType", "slow"),
    "bidi": lambda root: _road(root, "w_in").set("bidi", "w_out"),
}


@pytest.mark.parametrize("what", SETTINGS)
def test_every_setting_that_changes_how_cars_drive_is_compared(net, tmp_path, what):
    report = _check(tmp_path, net, _edited(net, tmp_path / "after.net.xml", SETTINGS[what]))
    assert not report["faults"]
    assert [(row["what"], row["id"]) for row in report["changes_outside_declared"]] == [(what, "w_in")]


def test_settings_of_the_junction_and_of_the_whole_network(net, tmp_path):
    def edit(root):
        root.set("junctionHigherSpeed", "1")
        next(item for item in root.iter("junction") if item.get("id") == "c").set("type", "traffic_light_right_on_red")
        kind = ET.Element("type", id="slow")
        ET.SubElement(kind, "restriction", vClass="passenger", speed="5")
        root.insert(1, kind)
        root.append(ET.Element("roundabout", nodes="c", edges="w_in s_in"))

    after = _edited(net, tmp_path / "after.net.xml", edit)
    report = _check(tmp_path, net, after, "junction,c,,right turn on red\nnetwork,roundabout,,named\n")
    assert {(row["what"], row["id"]) for row in report["changes_outside_declared"]} == {
        ("network", "junctionHigherSpeed"), ("speed rules of a road type", "slow")}
    assert report["changes_declared"] == {"junction type": 1, "roundabout": 1} and not report["declared_but_unchanged"]


def test_a_second_program_and_another_signal_group(net, tmp_path):
    def edit(root):
        logic = next(root.iter("tlLogic"))
        root.insert(list(root).index(logic) + 1, ET.fromstring(ET.tostring(logic)))
        list(root.iter("tlLogic"))[1].set("programID", "night")

    report = _check(tmp_path, net, _edited(net, tmp_path / "second.net.xml", edit))
    assert [(row["what"], row["id"]) for row in report["changes_outside_declared"]] == [("program", "c")]

    def swap(root):
        first, second = _links(root, "w_in", "e_out")[0], _links(root, "s_in", "n_out")[0]
        one, two = first.get("linkIndex"), second.get("linkIndex")
        first.set("linkIndex", two)
        second.set("linkIndex", one)

    (tmp_path / "group").mkdir()
    report = _check(tmp_path / "group", net, _edited(net, tmp_path / "group.net.xml", swap))
    assert {row["id"] for row in report["changes_outside_declared"] if row["what"] == "signal group"} == {"w_in", "s_in"}


def test_a_way_whose_lane_inside_the_junction_is_closed_to_cars_is_lost(net, tmp_path):
    def edit(root):
        for link in _links(root, "w_in", "n_out"):
            lane = next(lane for lane in root.iter("lane") if lane.get("id") == link.get("via"))
            lane.set("allow", "bus")

    report = _check(tmp_path, net, _edited(net, tmp_path / "after.net.xml", edit))
    assert ("way lost", "w_in") in _faults(report)


def test_crossing_streams_of_which_nobody_or_the_other_one_gives_way(net, tmp_path):
    def nobody(root):
        for request in next(item for item in root.iter("junction") if item.get("id") == "c").findall("request"):
            request.set("response", "0" * len(request.get("response")))

    def other(root):
        requests = next(item for item in root.iter("junction") if item.get("id") == "c").findall("request")
        requests.sort(key=lambda request: int(request.get("index")))
        table = [request.get("response")[::-1] for request in requests]
        for index, request in enumerate(requests):
            request.set("response", "".join(row[index] for row in table)[::-1])

    report = _check(tmp_path, net, _edited(net, tmp_path / "nobody.net.xml", nobody))
    assert {row["check"] for row in report["faults"]} == {"crossing streams no longer give way"}
    assert any("now nobody does" in row["detail"] and row["road"] == "e_in" for row in report["faults"])
    (tmp_path / "other").mkdir()
    report = _check(tmp_path / "other", net, _edited(net, tmp_path / "other.net.xml", other))
    assert not report["faults"]
    assert {row["what"] for row in report["changes_outside_declared"]} <= {"who gives way", "who gives way, by lane"}
    assert "s_out / w_in > e_out: before e_in, now w_in" in {row["detail"] for row in report["changes_outside_declared"]}


def _junction(root: ET.Element) -> ET.Element:
    return next(item for item in root.iter("junction") if item.get("id") == "c")


def _rows(root: ET.Element, start: str, end: str) -> list[int]:
    """The rows of a stream's links in the junction's table, lane by lane."""
    lanes = _junction(root).get("intLanes").split()
    onward = {f"{link.get('from')}_{link.get('fromLane')}": link.get("via") for link in root.iter("connection")
              if link.get("from").startswith(":")}
    found = []
    for link in _links(root, start, end):
        via = link.get("via")
        while via not in lanes:
            via = onward[via]
        found.append(lanes.index(via))
    return found


def _bit(root: ET.Element, table: str, row: int, other: int, value: str) -> None:
    request = next(item for item in _junction(root).findall("request") if int(item.get("index")) == row)
    bits = list(request.get(table))
    bits[-1 - other] = value
    request.set(table, "".join(bits))


def test_one_lane_that_no_longer_gives_way_is_not_hidden_by_the_lane_beside_it(net, tmp_path):
    def edit(root):
        turn, against = _rows(root, "e_in", "s_out"), _rows(root, "w_in", "e_out")
        assert len(against) == 2  # the turn still yields to the other lane, so the two roads look as before
        _bit(root, "response", turn[0], against[0], "0")

    report = _check(tmp_path, net, _edited(net, tmp_path / "after.net.xml", edit))
    assert [(row["check"], row["road"], row["to"]) for row in report["faults"]] == [
        ("crossing streams no longer give way", "e_in", "s_out / w_in > e_out")]
    assert "now nobody does" in report["faults"][0]["detail"] and not report["changes_outside_declared"]


def test_right_of_way_between_two_lanes_of_one_road_and_a_crossing_named_by_one_side_only(net, tmp_path):
    def own(root):
        first, second = _rows(root, "w_in", "e_out")[0], _rows(root, "w_in", "n_out")[0]
        _bit(root, "response", first, second, "1")

    report = _check(tmp_path, net, _edited(net, tmp_path / "own.net.xml", own))
    assert [(row["what"], row["id"]) for row in report["changes_outside_declared"]] == [("who gives way, by lane", "w_in")]

    def one_side(root):
        _bit(root, "foes", _rows(root, "w_in", "e_out")[0], _rows(root, "e_in", "s_out")[0], "0")

    (tmp_path / "side").mkdir()
    report = _check(tmp_path / "side", net, _edited(net, tmp_path / "side.net.xml", one_side))
    assert "only one of them" in report["changes_outside_declared"][0]["detail"]


def test_a_link_that_lost_its_row_and_one_that_is_named_as_its_own_foe(net, tmp_path):
    def no_row(root):
        lanes = _junction(root).get("intLanes").split()
        _junction(root).set("intLanes", " ".join(lanes[:-1]))

    report = _check(tmp_path, net, _edited(net, tmp_path / "row.net.xml", no_row))
    assert "row in the junction's table" in {row["what"] for row in report["changes_outside_declared"]}

    def itself(root):
        row = _rows(root, "w_in", "e_out")[0]
        _bit(root, "foes", row, row, "1")

    (tmp_path / "itself").mkdir()
    report = _check(tmp_path / "itself", net, _edited(net, tmp_path / "itself.net.xml", itself))
    assert "names itself" in report["changes_outside_declared"][0]["detail"]


def _waiting_place(root: ET.Element) -> tuple[ET.Element, ET.Element, ET.Element]:
    """A left turn's lane before its waiting place, the one behind it, and the table of that place."""
    lanes = {lane.get("id"): lane for lane in root.iter("lane")}
    first = _links(root, "w_in", "n_out")[0].get("via")
    second = next(link.get("via") for link in root.iter("connection") if f"{link.get('from')}_{link.get('fromLane')}" == first)
    return lanes[first], lanes[second], next(item for item in root.iter("junction") if item.get("id") == second)


def _move_waiting_place(root):
    first, second, _ = _waiting_place(root)
    second.set("length", str(float(second.get("length")) + float(first.get("length")) - 3))
    first.set("length", "3")


def _bend(root):
    lane = _inside(root, "w_in", "s_out")
    points = [tuple(map(float, point.split(","))) for point in lane.get("shape").split()]
    lane.set("shape", " ".join(f"{x + 4 * (0 < index < len(points) - 1)},{y + 4 * (0 < index < len(points) - 1)}"
                               for index, (x, y) in enumerate(points)))


def _shorten_table(root):
    place = _waiting_place(root)[2]
    place.set("intLanes", " ".join(place.get("intLanes").split()[:1]))
    place.set("incLanes", place.get("incLanes").split()[0])


def _start_moved(root):
    for lane in _road(root, "w_in").findall("lane"):
        first, rest = lane.get("shape").split(" ", 1)
        x, y = map(float, first.split(","))
        lane.set("shape", f"{x + 15},{y} {rest}")


def _bus_link(root, *, gone: bool = False):
    """The second lane straight on is for buses; ``gone`` takes its link out."""
    link = _links(root, "w_in", "e_out")[1]
    for name in ("w_in", "e_out"):
        _road(root, name).findall("lane")[1].set("allow", "bus")
    next(lane for lane in root.iter("lane") if lane.get("id") == link.get("via")).set("allow", "bus")
    if gone:
        root.remove(link)


# What an independent reader planted and the first version of this check let pass in silence: found now, each by its name.
ONCE_SILENT = {
    "waiting place in the junction": _move_waiting_place,
    "drawn path in the junction": _bend,
    "whom the waiting place yields to": _shorten_table,
    "direction": lambda root: _first_link(root, "w_in", "n_out", dir="s"),
    "length of single lanes": lambda root: _road(root, "w_in").findall("lane")[0].set("length", "150"),
    "start moved": _start_moved,
    "program": lambda root: ET.SubElement(next(root.iter("tlLogic")), "condition", id="x", value="1"),
}


@pytest.mark.parametrize("what", ONCE_SILENT)
def test_a_change_that_once_passed_in_silence_is_found(net, tmp_path, what):
    report = _check(tmp_path, net, _edited(net, tmp_path / "after.net.xml", ONCE_SILENT[what]))
    assert what in {row["what"] for row in report["changes_outside_declared"]}


def test_a_link_hung_on_another_signal_with_an_equal_program(net, tmp_path):
    def twin(root):
        logic = next(root.iter("tlLogic"))
        root.insert(list(root).index(logic), ET.fromstring(ET.tostring(logic)))
        logic.set("id", "twin")

    before = _edited(net, tmp_path / "before.net.xml", twin)
    after = _edited(before, tmp_path / "after.net.xml", lambda root: _first_link(root, "w_in", "e_out", tl="twin"))
    report = _check(tmp_path, before, after)
    assert [(row["what"], row["id"]) for row in report["changes_outside_declared"]] == [("on another signal", "w_in")]


def test_a_link_for_buses_that_is_gone(net, tmp_path):
    before = _edited(net, tmp_path / "before.net.xml", _bus_link)
    after = _edited(net, tmp_path / "after.net.xml", lambda root: _bus_link(root, gone=True))
    report = _check(tmp_path, before, after)
    assert "links of other classes" in {row["what"] for row in report["changes_outside_declared"]}


def test_a_value_that_moves_less_than_a_tolerance_passes_and_every_tolerance_stands_in_the_report(net, tmp_path):
    def edit(root):
        lane = _inside(root, "w_in", "e_out")
        lane.set("speed", str(float(lane.get("speed")) - 0.29))
        lane.set("length", str(float(lane.get("length")) + 0.95))
        _road(root, "w_in").find("lane").set("width", "3.16")

    report = _check(tmp_path, net, _edited(net, tmp_path / "after.net.xml", edit))
    assert report["status"] == "pass" and report["tolerances"] == TOLERANCES and report["not_compared"] == list(NOT_COMPARED)
    assert TOLERANCES["speed inside a junction"] == "0.3 m/s" and "1.0 m" in TOLERANCES.values()


_LEFT_OUT = {(element, name) for element, names, _ in LEFT_OUT for name in names.split()}


def _elements_by_kind(root: ET.Element) -> dict[str, list[ET.Element]]:
    """Every element that the check speaks of, by the name it uses in ``LEFT_OUT``."""
    kinds: dict[str, list[ET.Element]] = {"network": [root]}

    def add(kind: str, *elements: ET.Element) -> None:
        kinds.setdefault(kind, []).extend(elements)

    for item in root:
        if item.tag == "edge" and item.get("function") in ("crossing", "walkingarea"):
            continue  # named as left out
        if item.tag == "edge":
            inside = item.get("function") == "internal"
            add("lane inside a junction" if inside else "lane", *item.findall("lane"))
            add("road inside a junction" if inside else "road", item)
        elif item.tag == "junction":
            add("waiting place" if item.get("type") == "internal" else "junction", item)
            add("row of a junction", *item.findall("request"))
        elif item.tag == "connection":
            add("connection inside a junction" if item.get("from").startswith(":") else "connection", item)
        elif item.tag == "tlLogic":
            add("program", item)
            add("phase", *item.findall("phase"))
        elif item.tag == "type":
            add("road type", item)
        else:
            add(item.tag, item)
    return kinds


# Attributes that the loader of SUMO 1.27.1 reads (NLHandler.cpp) and that netconvert does not write into every network.
READ_BY_SUMO = {
    "network": "lefthand junctionHigherSpeed", "road": "name routingType bidi distance",
    "road inside a junction": "priority type routingType name",
    "lane": "friction width changeLeft changeRight acceleration type allow outlineShape",
    "lane inside a junction": "friction width changeLeft changeRight acceleration type allow",
    "connection": "visibility keepClear indirect", "connection inside a junction": "visibility keepClear indirect",
    "phase": "minDur maxDur earliestEnd latestEnd next earlyTarget finalTarget name vehext yellow red type targetLanes",
}
_WORDS = {"dir": "slrtLR", "state": "MmOo", "type": ("priority", "right_before_left", "slow")}
_FLAGS = {"cont", "keepClear", "indirect", "acceleration", "lefthand", "junctionHigherSpeed"}


def _planted_value(draw: random.Random, element: ET.Element, name: str) -> str:
    """A value that differs from the one that stands there, by more than any tolerance."""
    old = element.get(name)
    if name in ("response", "foes"):
        place = draw.randrange(len(old))
        return old[:place] + ("1" if old[place] == "0" else "0") + old[place + 1:]
    if name in _FLAGS:
        default = name == "keepClear"
        return "0" if (old == "1" if old is not None else default) else "1"
    if name in ("incLanes", "intLanes", "edges"):
        lanes = old.split()
        lanes.pop(draw.randrange(len(lanes)))
        return " ".join(lanes)
    if name in _WORDS:
        return draw.choice([word for word in _WORDS[name] if word != old])
    if name == "shape":
        return " ".join(f"{float(x) + 7},{float(y) - 7}" for x, y in (point.split(",")[:2] for point in old.split()))
    if name in ("allow", "changeLeft", "changeRight"):
        return "bus"
    if name == "disallow":
        return f"{old} truck" if "truck" not in (old or "") else "bus"
    try:
        return str(round(float(old or 1) * 1.5 + 2, 2))
    except ValueError:
        return f"{old}x"


_NAMES_OF_THINGS = {"id", "index", "from", "to", "fromLane", "toLane", "via", "tl", "linkIndex", "function"}  # planted by hand above


def _planted_everywhere(net: Path) -> list[tuple[str, str]]:
    kinds = _elements_by_kind(ET.parse(net).getroot())
    return sorted({(kind, name) for kind, elements in kinds.items() for element in elements for name in element.attrib}
                  | {(kind, name) for kind, names in READ_BY_SUMO.items() for name in names.split()})


def test_a_change_drawn_at_random_in_every_attribute_is_found_or_named_as_left_out(net, tmp_path):
    draw, silent, tried = random.Random(20261225), [], 0
    for kind, name in _planted_everywhere(net):
        if name in _NAMES_OF_THINGS or kind == "phase" and name == "state":  # the letters of a program are planted above
            continue
        for _ in range(3):
            tried += 1

            def edit(root):
                places = [element for element in _elements_by_kind(root)[kind]
                          if element.get(name) is not None or name in READ_BY_SUMO.get(kind, "").split()]
                element = draw.choice([place for place in places if place.get(name) != ""] or places)
                element.set(name, _planted_value(draw, element, name))

            directory = tmp_path / str(tried)
            directory.mkdir()
            report = _check(directory, net, _edited(net, directory / "after.net.xml", edit))
            if report["status"] == "pass" and (kind, name.rsplit("}", 1)[-1]) not in _LEFT_OUT:
                silent.append((kind, name))
    assert tried > 150 and not silent


def test_an_attribute_or_an_element_nobody_thought_of_is_told(net, tmp_path):
    root = ET.parse(net).getroot()
    for number, kind in enumerate(_elements_by_kind(root)):
        if kind == "location":
            continue

        def edit(tree):
            _elements_by_kind(tree)[kind][0].set("newInSumo", "1")

        directory = tmp_path / str(number)
        directory.mkdir()
        report = _check(directory, net, _edited(net, directory / "after.net.xml", edit))
        assert report["status"] == "review_required", kind
    (tmp_path / "element").mkdir()
    after = _edited(net, tmp_path / "element.net.xml", lambda tree: tree.append(ET.Element("somethingNew", id="x")))
    report = _check(tmp_path / "element", net, after)
    assert [(row["what"], row["id"]) for row in report["changes_outside_declared"]] == [("other element", "somethingNew x")]


def _states(path: Path, net: Path, cycle: int, green: int, until: int = 7200) -> Path:
    """A drive in which every link is green for the first ``green`` seconds of each cycle."""
    width = len(next(ET.parse(net).getroot().iter("phase")).get("state"))
    rows = [f'    <tlsState time="{time + shift:.2f}" id="c" programID="0" phase="0" state="{letter * width}"/>'
            for time in range(0, until, cycle) for shift, letter in ((0, "G"), (green, "r"))]
    path.write_text("<tlsStates>\n" + "\n".join(rows) + "\n</tlsStates>\n", encoding="utf-8")
    return path


def test_green_and_cycle_as_driven(net, tmp_path):
    before, after = _states(tmp_path / "a.xml", net, 90, 45), _states(tmp_path / "b.xml", net, 150, 45)
    report = _check(tmp_path, net, net, before_signal_states=before, after_signal_states=after, hours=(0, 2))
    checks = {row["check"] for row in report["faults"]}
    assert checks == {"driven green lost", "driven cycle longer"}
    assert "50 > 30 %" in {row["detail"] for row in report["faults"]}


def test_a_drive_that_ends_before_the_compared_hours_is_refused(net, tmp_path):
    states = _states(tmp_path / "a.xml", net, 90, 45, until=1800)
    with pytest.raises(ValueError, match="before the compared hours"):
        _check(tmp_path, net, net, before_signal_states=states, after_signal_states=states, hours=(0, 2))


@pytest.mark.parametrize("line", ["road,w_in,,\n", "raod,w_in,,typing slip\n", "way lost,,n_out,no road\n"])
def test_a_declared_line_needs_a_known_kind_an_id_and_a_reason(tmp_path, line):
    path = tmp_path / "declared.csv"
    path.write_text("kind,id,to,why\n" + line, encoding="utf-8")
    with pytest.raises(ValueError, match="entry 1"):
        read_declared(path)


def test_command_exit_codes_and_no_overwriting(net, tmp_path, capsys):
    out = tmp_path / "out"
    assert cli.main(["network", "check-change", str(net), str(net), str(out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "pass"
    with pytest.raises(FileExistsError):
        check_network_change(before_file=net, after_file=net, output_dir=out)
