from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from astra_sumo import cli
from astra_sumo.road_network.matsim_network import extract_matsim_region, read_network
from astra_sumo.road_network.matsim_sumo import (
    DEFAULT_MODE_MAP,
    find_netconvert,
    import_matsim_network,
    write_sumo_plain_xml,
)

CRS = "EPSG:25832"
SEPARATOR = "<!-- ====================================================================== -->\n"
needs_netconvert = pytest.mark.skipif(find_netconvert() is None, reason="netconvert required")


def _attributes(attrs: list[tuple[str, str, str]]) -> str:
    if not attrs:
        return ""
    rows = "".join(f'\t\t\t\t<attribute name="{n}" class="{c}">{v}</attribute>\n' for n, c, v in attrs)
    return f"\t\t\t<attributes>\n{rows}\t\t\t</attributes>\n"


def _node(node_id: str, x: float, y: float, kind: str | None = "priority", extra: str = "") -> str:
    attrs = [("type", "java.lang.String", kind)] if kind else []
    return f'\t\t<node id="{node_id}" x="{x}" y="{y}"{extra} >\n{_attributes(attrs)}\t\t</node>\n'


def _link(link_id: str, source: str, target: str, modes: str | None = "car", attrs=None, length: str = "100.0") -> str:
    mode_attr = f' modes="{modes}"' if modes is not None else ""
    head = (
        f'\t\t<link id="{link_id}" from="{source}" to="{target}" length="{length}" freespeed="13.89" '
        f'capacity="600.0" permlanes="1.0" oneway="1"{mode_attr} >\n'
    )
    attrs = attrs if attrs is not None else [("type", "java.lang.String", "highway.residential")]
    return head + _attributes(attrs) + "\t\t</link>\n"


def _network(nodes: list[str], links: list[str]) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE network SYSTEM "http://www.matsim.org/files/dtd/network_v2.dtd">\n'
        "<network>\n\n"
        "\t<attributes>\n"
        f'\t\t<attribute name="coordinateReferenceSystem" class="java.lang.String">{CRS}</attribute>\n'
        "\t</attributes>\n"
        f"{SEPARATOR}\n"
        "\t<nodes>\n" + "".join(nodes) + "\t</nodes>\n\n"
        '\t<links capperiod="01:00:00" effectivecellsize="7.5" effectivelanewidth="3.75">\n'
        + "".join(links) + "\t</links>\n\n"
        f"{SEPARATOR}\n</network>\n"
    )


# A small town: a car street with a bike branch, a pt stop self-loop, and one isolated node.
BASE_X, BASE_Y = 500000.0, 5600000.0
TOWN_NODES = [
    _node("a", BASE_X, BASE_Y),
    _node("b", BASE_X + 100, BASE_Y),
    _node("c", BASE_X + 200, BASE_Y, kind="traffic_light"),
    _node("d", BASE_X + 100, BASE_Y + 100, kind="right_before_left"),
    _node("lonely", BASE_X + 300, BASE_Y + 300),
]
TOWN_LINKS = [
    _link("ab", "a", "b", attrs=[("name", "java.lang.String", "Main &amp; Side"),
                                ("type", "java.lang.String", "highway.residential")]),
    _link("ba", "b", "a"),
    _link("bc", "b", "c", modes="car,bike"),
    _link("cb", "c", "b", modes="car,bike"),
    _link("bd", "b", "d", modes="bike"),
    _link("db", "d", "b", modes="bike"),
    _link("stop", "d", "d", modes="pt", length="0.0"),
    _link("cd", "c", "d", modes="pt"),
    _link("dc", "d", "c", modes="pt"),
]


def _write(path: Path, text: str) -> Path:
    path.write_bytes(text.encode("utf-8"))
    return path


def _expected_transitions(text: str) -> set[tuple[str, str]]:
    """Transitions with a shared mode, computed independently of the importer."""
    root = ET.fromstring(text.split("\n", 2)[2])
    links = {
        link.get("id"): (link.get("from"), link.get("to"), set(link.get("modes", "car").split(",")))
        for link in root.iter("link")
    }
    expected = set()
    for i, (_, i_to, i_modes) in links.items():
        for o, (o_from, _, o_modes) in links.items():
            if i_to == o_from and i_modes & o_modes:
                sumo_from = f"{i}__loop_return" if links[i][0] == links[i][1] else i
                expected.add((sumo_from, o))
    expected.update((i, f"{i}__loop_return") for i, (f, t, _) in links.items() if f == t)
    return expected


@needs_netconvert
def test_roundtrip_is_byte_identical_with_equal_connection_sets(tmp_path: Path) -> None:
    text = _network(TOWN_NODES, TOWN_LINKS)
    source = _write(tmp_path / "town.xml", text)
    before = source.read_bytes()

    report = import_matsim_network(network_file=source, output_dir=tmp_path / "out", name="town")

    assert report["status"] == "measured", report["reasons"]
    assert source.read_bytes() == before
    roundtrip = report["roundtrip"]
    assert roundtrip["byte_identical"] and roundtrip["value_identical"]
    assert (tmp_path / "out" / "roundtrip" / "town.rebuilt_network.xml").read_bytes() == before
    con = ET.parse(tmp_path / "out" / "sumo" / "town.con.xml").getroot()
    written = {(c.get("from"), c.get("to")) for c in con.iter("connection")}
    assert written == _expected_transitions(text)
    assert len(written) == report["convert"]["connections_written"] == roundtrip["connections_sumo"]
    assert roundtrip["connections_missing"]["count"] == roundtrip["connections_extra"]["count"] == 0
    assert report["convert"]["self_loop_links"] == 1
    assert report["convert"]["adjustments"]["length_raised_to_0.1"]["ids"] == ["stop"]
    meta = json.loads((tmp_path / "out" / "sumo" / "town.matsim-meta.json").read_text(encoding="utf-8"))
    assert list(meta["isolated_nodes"]) == ["lonely"]
    assert json.loads((tmp_path / "out" / "town.import-report.json").read_text(encoding="utf-8"))["status"] == "measured"


def test_edges_keep_values_verbatim_and_derive_native_fields(tmp_path: Path) -> None:
    source = _write(tmp_path / "town.xml", _network(TOWN_NODES, TOWN_LINKS))

    result = write_sumo_plain_xml(network_file=source, out_dir=tmp_path / "sumo", name="town",
                                  mode_map=dict(DEFAULT_MODE_MAP))

    edges = {e.get("id"): e for e in ET.parse(result["files"]["edges"]).getroot().iter("edge")}
    params = {p.get("key"): p.get("value") for p in edges["ab"].iter("param")}
    assert params["matsim:freespeed"] == "13.89" and params["matsim:capacity"] == "600.0"
    assert params["matsim:attr:name"] == "Main & Side" and edges["ab"].get("name") == "Main & Side"
    assert edges["bc"].get("allow") == "bicycle passenger"
    assert edges["stop"].get("to") == "stop__loop"
    assert edges["stop__loop_return"].get("to") == "d" and edges["stop__loop_return"].get("length") == "0.1"
    assert {p.get("key"): p.get("value") for p in edges["stop"].iter("param")}["matsim:to"] == "d"
    nodes = {n.get("id"): n for n in ET.parse(result["files"]["nodes"]).getroot().iter("node")}
    assert nodes["c"].get("type") == "traffic_light" and nodes["c"].get("x") == str(BASE_X + 200)


def test_missing_modes_use_the_dtd_default_car(tmp_path: Path) -> None:
    links = [_link("ab", "a", "b", modes=None), _link("ba", "b", "a", modes="car")]
    source = _write(tmp_path / "net.xml", _network(TOWN_NODES[:2], links))

    result = write_sumo_plain_xml(network_file=source, out_dir=tmp_path / "sumo", name="net",
                                  mode_map=dict(DEFAULT_MODE_MAP))

    edges = {e.get("id"): e for e in ET.parse(result["files"]["edges"]).getroot().iter("edge")}
    assert edges["ab"].get("allow") == "passenger"
    assert "matsim:modes" not in {p.get("key") for p in edges["ab"].iter("param")}
    assert result["adjustments"]["modes_missing_used_dtd_default_car"]["ids"] == ["ab"]
    con = ET.parse(result["files"]["connections"]).getroot()
    assert {(c.get("from"), c.get("to")) for c in con.iter("connection")} == {("ab", "ba"), ("ba", "ab")}


@pytest.mark.parametrize(
    ("nodes", "links", "code"),
    [
        (TOWN_NODES[:2], [_link("ab", "a", "b", attrs=[("note", "java.lang.String", "x\ty")])],
         "value_with_tab_or_line_break"),
        (TOWN_NODES[:2], [_link("ab", "a", "b", attrs=[("note", "java.lang.String", "line\none")])],
         "value_with_tab_or_line_break"),
        (TOWN_NODES[:2], [_link("ab", "a", "b", attrs=[("disallowedNextLinks", "java.lang.String", "car:ba")])],
         "turn_restrictions_present"),
        ([_node("a", BASE_X, BASE_Y, extra=' z="12.0"'), TOWN_NODES[1]], [_link("ab", "a", "b")], "partial_z"),
        (TOWN_NODES[:2], [_link("ab", "a", "b", modes="hovercraft")], "unmapped_modes"),
        (TOWN_NODES[:2], [_link("a b", "a", "b")], "invalid_sumo_id"),
    ],
)
def test_guards_block_before_anything_is_lost(tmp_path: Path, nodes, links, code) -> None:
    source = _write(tmp_path / "net.xml", _network(nodes, links))

    report = import_matsim_network(network_file=source, output_dir=tmp_path / "out", name="net")

    assert report["status"] == "blocked"
    assert report["reasons"] == [code]
    assert report["netconvert"] is None
    assert json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))["reasons"] == [code]


def test_full_z_is_accepted_by_the_guard(tmp_path: Path) -> None:
    nodes = [_node("a", BASE_X, BASE_Y, extra=' z="1.0"'), _node("b", BASE_X + 1, BASE_Y, extra=' z="2.0"')]
    source = _write(tmp_path / "net.xml", _network(nodes, [_link("ab", "a", "b")]))

    result = write_sumo_plain_xml(network_file=source, out_dir=tmp_path / "sumo", name="net",
                                  mode_map=dict(DEFAULT_MODE_MAP))

    assert [n.get("z") for n in ET.parse(result["files"]["nodes"]).getroot().iter("node")] == ["1.0", "2.0"]


def test_outputs_never_go_into_a_used_directory_or_over_an_input(tmp_path: Path) -> None:
    source = _write(tmp_path / "net.xml", _network(TOWN_NODES, TOWN_LINKS))
    used = tmp_path / "used"
    used.mkdir()
    (used / "keep.txt").write_text("x", encoding="utf-8")

    with pytest.raises(ValueError, match="new or empty"):
        import_matsim_network(network_file=source, output_dir=used)
    with pytest.raises(ValueError, match="new or empty"):
        import_matsim_network(network_file=source, output_dir=tmp_path)
    with pytest.raises(ValueError, match="overwrite"):
        extract_matsim_region(network_file=source, output_file=source)
    assert (used / "keep.txt").read_text(encoding="utf-8") == "x"


# Region rule: a 100 m square around (0, 0) in network coordinates.
REGION_NODES = [
    _node("in1", BASE_X + 10, BASE_Y + 10),
    _node("in2", BASE_X + 20, BASE_Y + 20),
    _node("out1", BASE_X + 500, BASE_Y + 10),
    _node("west", BASE_X - 500, BASE_Y + 50),
    _node("east", BASE_X + 500, BASE_Y + 50),
    _node("far1", BASE_X + 900, BASE_Y + 900),
    _node("far2", BASE_X + 950, BASE_Y + 900),
]
REGION_LINKS = [
    _link("inside", "in1", "in2"),
    _link("crossing", "in2", "out1"),
    _link("passing", "west", "east"),
    _link("far", "far1", "far2"),
    _link("pt_only", "in1", "out1", modes="pt"),
    _link("pt_mixed", "in2", "in1", modes="car,pt"),
    _link("pt_pass", "east", "west", modes="pt"),
]


def _square(path: Path) -> Path:
    ring = [[BASE_X - 100, BASE_Y - 100], [BASE_X + 100, BASE_Y - 100], [BASE_X + 100, BASE_Y + 100],
            [BASE_X - 100, BASE_Y + 100], [BASE_X - 100, BASE_Y - 100]]
    path.write_text(json.dumps({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]}}),
                    encoding="utf-8")
    return path


def _extract(tmp_path: Path, **kwargs) -> tuple[dict, set[str], set[str], bytes]:
    source = _write(tmp_path / "region.xml", _network(REGION_NODES, REGION_LINKS))
    out = tmp_path / f"extract-{len(list(tmp_path.iterdir()))}.xml"
    report = extract_matsim_region(network_file=source, output_file=out, boundary_file=_square(tmp_path / "sq.json"),
                                   boundary_crs=CRS, **kwargs)
    _, nodes, links = read_network(out)
    return report, set(nodes), set(links), out.read_bytes()


def test_touch_keeps_links_with_a_node_inside_or_a_crossing_segment(tmp_path: Path) -> None:
    report, nodes, links, data = _extract(tmp_path, rule="touch")

    assert links == {"inside", "crossing", "passing", "pt_only", "pt_mixed", "pt_pass"}
    assert nodes == {"in1", "in2", "out1", "west", "east"}
    assert report["boundary_crossing_links"] == {
        "other:one_node_inside": 1, "other:passing_through": 1, "pt:one_node_inside": 1, "pt:passing_through": 1,
    }
    source = (tmp_path / "region.xml").read_bytes()
    for block in data.split(b"\t\t<link ")[1:]:
        assert b"\t\t<link " + block.split(b"\t</links>")[0] in source


def test_inside_keeps_links_with_both_nodes_inside(tmp_path: Path) -> None:
    report, nodes, links, _ = _extract(tmp_path, rule="inside")

    assert links == {"inside", "pt_mixed"}
    assert nodes == {"in1", "in2"}
    assert report["extract_nodes_outside_boundary"] == 0


def test_exclude_modes_drops_only_links_whose_modes_are_all_excluded(tmp_path: Path) -> None:
    report, nodes, links, data = _extract(tmp_path, rule="touch", exclude_modes=["pt"])

    assert links == {"inside", "crossing", "passing", "pt_mixed"}
    assert nodes == {"in1", "in2", "out1", "west", "east"}
    assert b'modes="car,pt"' in data
    assert report["exclude_modes"] == ["pt"]
    assert report["source_links_dropped_by_mode"] == 2
    assert report["source_links"] == 7


def test_exclude_modes_changes_node_selection_and_pass_through(tmp_path: Path) -> None:
    source = _write(tmp_path / "net.xml", _network(REGION_NODES, [_link("pt_pass", "east", "west", modes="pt"),
                                                                   _link("inside", "in1", "in2")]))
    out = tmp_path / "x.xml"
    extract_matsim_region(network_file=source, output_file=out, boundary_file=_square(tmp_path / "sq.json"),
                          boundary_crs=CRS, exclude_modes=["pt"])

    _, nodes, links = read_network(out)
    assert set(links) == {"inside"} and set(nodes) == {"in1", "in2"}


def test_empty_extract_is_no_effect(tmp_path: Path) -> None:
    source = _write(tmp_path / "net.xml", _network(REGION_NODES[5:], [_link("far", "far1", "far2")]))

    report = import_matsim_network(network_file=source, output_dir=tmp_path / "out",
                                   boundary_file=_square(tmp_path / "sq.json"), boundary_crs=CRS)

    assert report["status"] == "no_effect"
    assert report["reasons"] == ["extract_selected_no_links"]
    assert report["convert"] is None


def test_cli_reports_a_blocked_import_with_exit_code_three(tmp_path: Path, capsys) -> None:
    links = [_link("ab", "a", "b", attrs=[("disallowedNextLinks", "java.lang.String", "car:ba")])]
    source = _write(tmp_path / "net.xml", _network(TOWN_NODES[:2], links))

    code = cli.main(["network", "import-matsim", str(source), str(tmp_path / "out"), "--json"])

    assert code == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "blocked"
    assert payload["payload"]["reasons"] == ["turn_restrictions_present"]


@needs_netconvert
def test_cli_exclude_modes_import_is_measured(tmp_path: Path, capsys) -> None:
    source = _write(tmp_path / "town.xml", _network(TOWN_NODES, TOWN_LINKS))

    code = cli.main(["network", "import-matsim", str(source), str(tmp_path / "out"), "--name", "town",
                     "--exclude-modes", "pt", "--json"])

    payload = json.loads(capsys.readouterr().out)
    assert code == 0, payload["payload"]["reasons"]
    assert payload["status"] == "measured"
    assert payload["payload"]["extract"]["source_links_dropped_by_mode"] == 3
    assert payload["payload"]["convert"]["self_loop_links"] == 0
    assert any(a["role"] == "sumo-net" and a["sha256"] for a in payload["artifacts"])
