from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.plain_network import compile_command, compile_plain, plain_files, remove_passenger_turns

CONNECTIONS = """<?xml version="1.0" encoding="UTF-8"?>
<connections>
    <connection from="in" to="left" fromLane="0" toLane="0"/>
    <connection from="in" to="left" fromLane="1" toLane="0" allow="bus bicycle"/>
    <connection from="in" to="left" fromLane="1" toLane="1" disallow="pedestrian tram"/>
    <connection from="in" to="ahead" fromLane="0" toLane="0"/>
    <connection from="side" to="left" fromLane="0" toLane="0" disallow="passenger"/>
    <crossing node="j" edges="in" priority="0"/>
</connections>
"""


def test_remove_passenger_turns_drops_only_the_rows_cars_may_use_and_copies_the_rest(tmp_path: Path) -> None:
    source = tmp_path / "plain.con.xml"
    source.write_text(CONNECTIONS, encoding="utf-8", newline="")
    report = remove_passenger_turns(source, tmp_path / "edited.con.xml",
                                    [("in", "left"), ("side", "left"), ("in", "nowhere")])

    edited = (tmp_path / "edited.con.xml").read_text(encoding="utf-8")
    # The two rows that let cars turn left from "in" go; the bus row and the row closed to cars stay.
    assert [line for line in CONNECTIONS.splitlines() if line not in edited.splitlines()] == [
        '    <connection from="in" to="left" fromLane="0" toLane="0"/>',
        '    <connection from="in" to="left" fromLane="1" toLane="1" disallow="pedestrian tram"/>']
    assert [line for line in edited.splitlines() if line not in CONNECTIONS.splitlines()] == []
    assert (report["removed_row_count"], report["kept_rows_for_other_classes"]) == (2, 2)
    assert report["removed_turns"] == [{"from": "in", "to": "left", "rows": 2}]
    # A turn with no row a car may use is named: nothing was there to remove.
    assert report["turns_without_a_row"] == [{"from": "in", "to": "nowhere"}, {"from": "side", "to": "left"}]
    assert source.read_text(encoding="utf-8") == CONNECTIONS
    with pytest.raises(ValueError, match="new path"):
        remove_passenger_turns(source, source, [])


def test_plain_files_and_compile_command_name_every_input(tmp_path: Path) -> None:
    for suffix in (".nod.xml", ".edg.xml", ".con.xml", ".tll.xml"):
        (tmp_path / f"area{suffix}").write_text("<x/>", encoding="utf-8")
    plain = plain_files(tmp_path / "area")
    assert sorted(plain) == ["connections", "edges", "nodes", "signals"]

    command = compile_command("netconvert", plain, tmp_path / "out.net.xml", edge_patches=[tmp_path / "widths.edg.xml"],
                              options=["--walkingareas"])
    assert command[command.index("--edge-files") + 1] == f"{plain['edges']},{tmp_path / 'widths.edg.xml'}"
    assert "--type-files" not in command and command[-3:] == ["--walkingareas", "--output-file", str(tmp_path / "out.net.xml")]
    (tmp_path / "area.con.xml").unlink()
    with pytest.raises(FileNotFoundError, match="area.con.xml"):
        plain_files(tmp_path / "area")


def test_compile_plain_reports_a_failed_compile_without_a_net(tmp_path: Path) -> None:
    for suffix in (".nod.xml", ".edg.xml", ".con.xml", ".tll.xml"):
        (tmp_path / f"area{suffix}").write_text("<x/>", encoding="utf-8")
    report = compile_plain(netconvert="netconvert", plain=plain_files(tmp_path / "area"), net_file=tmp_path / "out.net.xml",
                           command_runner=lambda command, **_: {"returncode": 1, "stderr": "Error: no nodes"})
    assert (report["status"], report["reason"], report["net_file"]) == ("blocked", "netconvert_did_not_write_the_net", None)
    assert "no nodes" in report["stderr_tail"]


@pytest.mark.skipif(not shutil.which("netconvert"), reason="Native netconvert is required.")
def test_an_edit_of_the_plain_connections_is_what_the_next_compile_builds(tmp_path: Path) -> None:
    # A four-arm junction. The first compile guesses every turn and writes the plain files.
    (tmp_path / "in.nod.xml").write_text(
        '<nodes><node id="j" x="0" y="0"/><node id="w" x="-100" y="0"/><node id="e" x="100" y="0"/>'
        '<node id="n" x="0" y="100"/><node id="s" x="0" y="-100"/></nodes>', encoding="utf-8")
    (tmp_path / "in.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}{b}" from="{a}" to="{b}" numLanes="1" speed="13.9"/>'
        for a, b in (("w", "j"), ("j", "w"), ("e", "j"), ("j", "e"), ("n", "j"), ("j", "n"), ("s", "j"), ("j", "s"))) + "</edges>",
        encoding="utf-8")
    first = compile_plain(netconvert="netconvert", net_file=tmp_path / "first.net.xml", options=[
        "--plain-output-prefix", str(tmp_path / "plain")], plain={"nodes": tmp_path / "in.nod.xml", "edges": tmp_path / "in.edg.xml",
                                                                    "connections": _empty(tmp_path / "none.con.xml", "connections"),
                                                                    "signals": _empty(tmp_path / "none.tll.xml", "tlLogics")})
    assert first["status"] == "pass"
    plain = plain_files(tmp_path / "plain")
    edited = remove_passenger_turns(plain["connections"], tmp_path / "edited.con.xml", [("wj", "jn")])
    assert edited["removed_row_count"] == 1
    second = compile_plain(netconvert="netconvert", net_file=tmp_path / "second.net.xml",
                           plain={**plain, "connections": tmp_path / "edited.con.xml"})
    assert second["status"] == "pass"

    def turns(net: Path) -> set[tuple[str, str]]:
        return {(row.get("from"), row.get("to")) for row in ET.parse(net).getroot().findall("connection")
                if not row.get("from").startswith(":")}

    # Only the left turn from the west is gone.
    assert turns(tmp_path / "first.net.xml") - turns(tmp_path / "second.net.xml") == {("wj", "jn")}
    assert turns(tmp_path / "second.net.xml") <= turns(tmp_path / "first.net.xml")


def _empty(path: Path, tag: str) -> Path:
    path.write_text(f"<{tag}/>", encoding="utf-8")
    return path


def test_remove_passenger_turns_reads_escaped_and_single_quoted_attributes(tmp_path: Path) -> None:
    source = tmp_path / "plain.con.xml"
    source.write_text('<connections>\n'
                      '    <connection from="a&amp;b" to="c&amp;d" fromLane="0" toLane="0"/>\n'
                      '    <connection from="a&amp;b" to="c&amp;d" fromLane="1" toLane="1" allow="bicycle"/>\n'
                      "    <connection from='a&amp;b' to='e' fromLane='0' toLane='0'/>\n"
                      '</connections>\n', encoding="utf-8")
    report = remove_passenger_turns(source, tmp_path / "edited.con.xml", [("a&b", "c&d"), ("a&b", "e")])
    assert (report["removed_row_count"], report["kept_rows_for_other_classes"]) == (2, 1)
    assert (tmp_path / "edited.con.xml").read_text(encoding="utf-8").count("<connection ") == 1


def test_compile_plain_takes_edge_patches_from_a_generator(tmp_path: Path) -> None:
    for suffix in (".nod.xml", ".edg.xml", ".con.xml", ".tll.xml"):
        (tmp_path / f"area{suffix}").write_text("<x/>", encoding="utf-8")
    patch = _empty(tmp_path / "widths.edg.xml", "edges")
    commands: list[list[str]] = []

    def runner(command: list[str], **_more: object) -> dict[str, object]:
        commands.append(command)
        (tmp_path / "out.net.xml").write_text("<net/>", encoding="utf-8")
        return {"returncode": 0, "stderr": ""}

    report = compile_plain(netconvert="netconvert", plain=plain_files(tmp_path / "area"), net_file=tmp_path / "out.net.xml",
                           edge_patches=(path for path in [patch]), command_runner=runner)
    # The patch is in the command and in the inputs of the report, not used up by the first of the two.
    assert str(patch) in commands[0][commands[0].index("--edge-files") + 1]
    assert (report["status"], len(report["inputs"]["edge_patches"])) == ("pass", 1)
