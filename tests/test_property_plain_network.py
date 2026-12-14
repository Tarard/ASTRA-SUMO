"""Property tests of the plain-XML edit and compile step (core/plain_network.py)."""
from __future__ import annotations

import hashlib
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from astra_sumo.core.plain_network import PLAIN_KINDS, compile_command, compile_plain, plain_files, remove_passenger_turns

_EDGES = ("a", "b", "-c#1", "d.12", ":j_0")
_PERMISSIONS = ("", "", "", ' allow="passenger"', ' allow="bus taxi"', ' allow="all"', ' allow="pedestrian bicycle"',
                ' disallow="passenger"', ' disallow="pedestrian"', ' disallow="all"', ' disallow="tram passenger"')
_OTHER_LINES = (
    '<?xml version="1.0" encoding="UTF-8"?>', "", "   ", '<connections version="1.20">', "</connections>",
    '<!-- <connection from="a" to="b" fromLane="0" toLane="0"/> -->',
    '    <prohibition prohibitor="a-&gt;b" prohibited="b-&gt;a"/>',
    '    <crossing node="n" edges="a b" priority="1"/>', '    <delete from="a" to="b"/>',
    '    <walkingArea node="n" edges="a"/>', "    <!-- straße -->")


@st.composite
def _connection_rows(draw) -> str:
    start, end = draw(st.sampled_from(_EDGES)), draw(st.sampled_from(_EDGES))
    attributes = [f'from="{start}"', f'to="{end}"', f'fromLane="{draw(st.integers(0, 3))}"',
                  f'toLane="{draw(st.integers(0, 3))}"']
    if draw(st.booleans()):
        attributes = draw(st.permutations(attributes))
    extra = draw(st.sampled_from(["", ' pass="1"', ' dir="s" state="M"', ' tl="joinedS_1_2" linkIndex="3"']))
    return (draw(st.sampled_from(["", "    ", "\t"])) + "<connection " + " ".join(attributes)
            + draw(st.sampled_from(_PERMISSIONS)) + extra + draw(st.sampled_from(["/>", " />", "/>  "])))


@st.composite
def _connection_files(draw):
    lines = draw(st.lists(st.one_of(_connection_rows(), st.sampled_from(_OTHER_LINES)), max_size=14))
    ending = draw(st.sampled_from(["\n", "\r\n"]))
    text = ending.join(lines) + (ending if lines and draw(st.booleans()) else "")
    turns = draw(st.lists(st.tuples(st.sampled_from(_EDGES), st.sampled_from(_EDGES)), max_size=5))
    return text, turns


def _row(line: str) -> dict[str, str] | None:
    """The attributes of a line that is one self-closing connection row, read by an XML parser."""
    stripped = line.strip()
    if not stripped.startswith("<connection "):
        return None
    return dict(ET.fromstring(stripped).attrib)


def _for_passenger_cars(row: dict[str, str]) -> bool:
    if "allow" in row:
        return bool({"passenger", "all"} & set(row["allow"].split()))
    return not {"passenger", "all"} & set(row.get("disallow", "").split())


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@given(_connection_files())
@settings(max_examples=80)
def test_removing_turns_takes_out_their_passenger_rows_and_copies_every_other_line(case) -> None:
    """3528111c, 9c8b45ff: the edited connection file is the input without the rows that let passenger cars take a
    named turn. Every other line (rows of other turns, rows only other classes may use, comments, deletions,
    crossings) is copied byte for byte and in order; the input file is not changed; the report counts the rows and
    names the turns no row was found for."""
    text, turns = case
    lines = text.splitlines(keepends=True)
    wanted = set(turns)
    kept, removed, other_classes = [], [], 0
    for line in lines:
        row = _row(line)
        if row is not None and (row["from"], row["to"]) in wanted:
            if _for_passenger_cars(row):
                removed.append((row["from"], row["to"]))
                continue
            other_classes += 1
        kept.append(line)
    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder) / "plain.con.xml", Path(folder) / "new" / "edited.con.xml"
        source.write_bytes(text.encode("utf-8"))
        report = remove_passenger_turns(source, target, turns)
        assert source.read_bytes() == text.encode("utf-8")
        written = target.read_bytes()
    assert written == "".join(kept).encode("utf-8")
    assert report["removed_row_count"] == len(removed) and report["kept_rows_for_other_classes"] == other_classes
    assert report["removed_turns"] == [{"from": start, "to": end, "rows": removed.count((start, end))}
                                       for start, end in sorted(set(removed))]
    assert report["turns_without_a_row"] == [{"from": start, "to": end} for start, end in sorted(wanted - set(removed))]
    assert report["source"]["sha256"] == _sha256(text.encode("utf-8")) and report["output"]["sha256"] == _sha256(written)


@given(_connection_files())
@settings(max_examples=80)
def test_an_edit_without_turns_is_a_copy_and_a_second_edit_changes_nothing(case) -> None:
    """3528111c: read and written without an edit, a plain connection file comes back byte for byte (line ends and
    a missing last newline included); removing the same turns from an edited file removes nothing more."""
    text, turns = case
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "plain.con.xml"
        source.write_bytes(text.encode("utf-8"))
        copied = remove_passenger_turns(source, Path(folder) / "copy.con.xml", [])
        assert (Path(folder) / "copy.con.xml").read_bytes() == text.encode("utf-8") and copied["removed_row_count"] == 0
        first = remove_passenger_turns(source, Path(folder) / "first.con.xml", turns)
        second = remove_passenger_turns(Path(folder) / "first.con.xml", Path(folder) / "second.con.xml", turns)
        assert (Path(folder) / "second.con.xml").read_bytes() == (Path(folder) / "first.con.xml").read_bytes()
    assert second["removed_row_count"] == 0 and second["output"]["sha256"] == first["output"]["sha256"]
    assert second["kept_rows_for_other_classes"] == first["kept_rows_for_other_classes"]


@given(_connection_files(), st.sampled_from(["plain.con.xml", "./plain.con.xml", "sub/../plain.con.xml"]))
@settings(max_examples=30)
def test_the_edited_file_is_never_written_over_the_input(case, spelled) -> None:
    """3528111c: however the output path is spelled, an edit that would write over its input is refused and the
    input keeps its bytes."""
    text, turns = case
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "sub").mkdir()
        source = Path(folder) / "plain.con.xml"
        source.write_bytes(text.encode("utf-8"))
        with pytest.raises(ValueError):
            remove_passenger_turns(source, Path(folder) / spelled, turns)
        assert source.read_bytes() == text.encode("utf-8")


_KINDS = sorted(PLAIN_KINDS)


@given(st.sets(st.sampled_from(_KINDS)), st.sampled_from(["demo_plain", "demo.v2_plain", "plain", "a b.net"]))
@settings(max_examples=60)
def test_plain_files_are_the_files_of_the_prefix_and_only_the_type_file_may_be_missing(present, name) -> None:
    """3528111c, 9c8b45ff: the plain files of a prefix are the prefix with each kind's suffix (a dot in the prefix
    is part of the name); the set is complete without the type file, and every other missing file is named."""
    with tempfile.TemporaryDirectory() as folder:
        prefix = Path(folder) / name
        for kind in present:
            Path(str(prefix) + PLAIN_KINDS[kind]).write_text("<x/>", encoding="utf-8")
        missing = sorted(set(_KINDS) - present - {"types"})
        if missing:
            with pytest.raises(FileNotFoundError) as raised:
                plain_files(prefix)
            assert all(str(prefix) + PLAIN_KINDS[kind] in str(raised.value) for kind in missing)
            assert not any(str(prefix) + PLAIN_KINDS[kind] in str(raised.value) for kind in present)
        else:
            assert plain_files(prefix) == {kind: Path(str(prefix) + PLAIN_KINDS[kind]) for kind in present}


_OPTIONS = st.lists(st.sampled_from(["--precision", "6", "--junctions.internal-link-detail", "25", "--lefthand",
                                     "--walkingareas", "--tls.default-type", "actuated",
                                     "--no-turnarounds.except-deadend", "--output.original-names"]), max_size=8)


@given(st.sets(st.sampled_from(["signals", "types"])), st.lists(st.sampled_from(["w.edg.xml", "x y.edg.xml", "z.edg.xml"]),
                                                               unique=True, max_size=3), _OPTIONS)
def test_the_compile_command_loads_the_plain_files_the_patches_and_every_option(optional, patches, options) -> None:
    """9c8b45ff, 9d87bce3, log 2026-12-10 (the last compile step lost the actuated option): the compile loads the
    plain nodes, edges and connections, the edge patches after the plain edges (lane widths are not in the plain
    export), the signal and type files only when they are given, and passes every option of the import on, in
    order, before the output file."""
    plain = {kind: Path(f"/plain/demo{PLAIN_KINDS[kind]}") for kind in {"nodes", "edges", "connections", *optional}}
    command = compile_command("netconvert", plain, "/out/demo.net.xml", edge_patches=patches, options=options)
    assert command[0] == "netconvert" and command[-2:] == ["--output-file", "/out/demo.net.xml"]
    assert command[-2 - len(options):-2] == options
    loaded = dict(zip(command[1:-2 - len(options):2], command[2:-2 - len(options):2]))
    assert loaded.pop("--node-files") == str(plain["nodes"])
    assert loaded.pop("--connection-files") == str(plain["connections"])
    assert loaded.pop("--edge-files").split(",") == [str(plain["edges"]), *patches]
    assert loaded == {flag: str(plain[kind]) for kind, flag in (("signals", "--tllogic-files"), ("types", "--type-files"))
                      if kind in optional}


@given(st.sampled_from([0, 0, 1, -11, None]), st.booleans(), st.sets(st.sampled_from(["signals", "types"])),
       st.booleans(), _OPTIONS, st.booleans())
@settings(max_examples=50)
def test_a_compile_passes_only_with_a_written_net_and_leaves_its_inputs_alone(
    returncode, writes_net, optional, with_patch, options, as_object,
) -> None:
    """3528111c: compiling plain files passes exactly when netconvert returns 0 and the net file exists, else it is
    blocked with a reason; the report carries the SHA-256 of every input as it is on disk, and no input changes."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        plain = {}
        for kind in ("nodes", "edges", "connections", *sorted(optional)):
            plain[kind] = root / f"demo{PLAIN_KINDS[kind]}"
            plain[kind].write_text(f"<{kind}/>", encoding="utf-8")
        patches = [root / "widths.edg.xml"] if with_patch else []
        for patch in patches:
            patch.write_text("<edges><edge id='a'/></edges>", encoding="utf-8")
        before = {path: path.read_bytes() for path in (*plain.values(), *patches)}
        commands = []

        def netconvert(command, *, cwd, timeout_seconds):
            commands.append(command)
            if writes_net:
                Path(command[command.index("--output-file") + 1]).write_text("<net/>", encoding="utf-8")
            done = {"returncode": returncode, "stderr": "Error: something"}
            return type("Done", (), {"to_dict": lambda self: done})() if as_object else done

        report = compile_plain(netconvert="netconvert", plain=plain, net_file=root / "out.net.xml", edge_patches=patches,
                               options=options, cwd=root, command_runner=netconvert)
        passed = returncode == 0 and writes_net
        assert report["status"] == ("pass" if passed else "blocked")
        assert (report["reason"] is None) == passed and (report["net_file"] is not None) == passed
        assert report["command"] == commands[0] == compile_command("netconvert", plain, root / "out.net.xml",
                                                                    edge_patches=patches, options=options)
        assert {path: path.read_bytes() for path in before} == before
        for kind, path in plain.items():
            assert report["inputs"][kind] == {"path": str(path), "sha256": _sha256(before[path])}
        assert report["inputs"]["edge_patches"] == [{"path": str(path), "sha256": _sha256(before[path])} for path in patches]
        if passed:
            assert report["net_file"]["sha256"] == _sha256(b"<net/>")
        for path in before:
            with pytest.raises(ValueError):
                compile_plain(netconvert="netconvert", plain=plain, net_file=path, edge_patches=patches,
                              command_runner=netconvert)
        assert len(commands) == 1 and {path: path.read_bytes() for path in before} == before
