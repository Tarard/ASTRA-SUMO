"""`astra network check-change`: faults an edit made, changes outside the declared list, and silence where nothing broke."""

import json
import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

import pytest

from astra_sumo import cli
from astra_sumo.core.network.change_check import check_network_change, read_declared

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
