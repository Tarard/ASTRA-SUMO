"""Properties of the lossless MATSim network import (c8e7e0cf): reader, writer, guards, extract and conversion.

Each test states one general rule of the import; the docstring names the commit or the regression test.
"""

from __future__ import annotations

import gzip
import json
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from hypothesis import assume, given, settings, strategies as st

from astra_sumo.road_network import matsim_network, matsim_sumo
from astra_sumo.road_network.matsim_network import MatsimImportBlocked

CRS = "EPSG:25832"
# Characters XML carries verbatim in an attribute or a text: no control characters, no surrogates.
xml_chars = st.characters(blacklist_categories=("Cs", "Cc", "Zl", "Zp"), blacklist_characters="￾￿")
values = st.text(xml_chars, max_size=10) | st.sampled_from(["Main & Side", "<b>", 'say "hi"', "it's", "a  b ", " ", "&amp;", "ß中"])
names = st.from_regex(r"[A-Za-z_][A-Za-z0-9_.-]{0,8}", fullmatch=True).filter(lambda name: not name.lower().startswith("xml"))
id_alphabet = "abcXYZ019_-.#:+()[]{}@!$%*=~^/?ä中"
clean_ids = st.text(id_alphabet, min_size=1, max_size=6).filter(lambda value: value[0] not in ":-!")
MODES = ["car", "bike", "pt", "ride", "truck", "walk"]
mode_sets = st.lists(st.sampled_from(MODES), min_size=1, max_size=3, unique=True).map(",".join)
attribute_lists = st.lists(st.tuples(names, st.sampled_from(["java.lang.String", "java.lang.Double"]), values),
                           max_size=3, unique_by=lambda item: item[0])


def _quoted(value: str) -> str:
    """An attribute value as the MATSim writer puts it: always in double quotes (the reader's layout)."""
    return '"' + escape(value, {'"': "&quot;"}) + '"'


def _attributes(attrs) -> str:
    if not attrs:
        return ""
    rows = "".join(f"\t\t\t\t<attribute name={_quoted(name)} class={_quoted(cls)}>{escape(value)}</attribute>\n"
                   for name, cls, value in attrs)
    return f"\t\t\t<attributes>\n{rows}\t\t\t</attributes>\n"


def _block(kind: str, xml: dict[str, str], attrs) -> str:
    head = " ".join(f"{key}={_quoted(value)}" for key, value in xml.items())
    return f"\t\t<{kind} {head} >\n{_attributes(attrs)}\t\t</{kind}>\n"


def _network(node_blocks: list[str], link_blocks: list[str], crs: str | None = CRS) -> str:
    attribute = (f'\t<attributes>\n\t\t<attribute name="coordinateReferenceSystem" class="java.lang.String">{crs}'
                 "</attribute>\n\t</attributes>\n") if crs else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE network SYSTEM "http://www.matsim.org/files/dtd/network_v2.dtd">\n<network>\n\n' + attribute
            + "\t<nodes>\n" + "".join(node_blocks) + "\t</nodes>\n\n"
            '\t<links capperiod="01:00:00" effectivecellsize="7.5" effectivelanewidth="3.75">\n'
            + "".join(link_blocks) + "\t</links>\n\n</network>\n")


@st.composite
def networks(draw, ids=clean_ids, node_attrs=attribute_lists, link_attrs=attribute_lists, extra=True):
    """Nodes on distinct grid points and links between them; values are generated strings.

    An attribute name keeps the class it was first given among the nodes, and among the links: the import blocks
    a network that gives one name two classes (``attribute_class_conflict``).
    """
    classes: dict[tuple[str, str], str] = {}

    def attributes(kind, strategy):
        return [(name, classes.setdefault((kind, name), cls), value) for name, cls, value in draw(strategy)]

    node_ids = draw(st.lists(ids, min_size=1, max_size=5, unique=True))
    points = draw(st.lists(st.tuples(st.integers(0, 6), st.integers(0, 6)), min_size=len(node_ids), max_size=len(node_ids), unique=True))
    nodes = {}
    for node_id, (x, y) in zip(node_ids, points):
        xml = {"id": node_id, "x": repr(500000.0 + 100 * x), "y": repr(5600000.0 + 100 * y)}
        nodes[node_id] = (xml, attributes("node", node_attrs))
    link_ids = draw(st.lists(ids.filter(lambda value: value not in node_ids), max_size=6, unique=True))
    links = {}
    for link_id in link_ids:
        xml = {"id": link_id, "from": draw(st.sampled_from(node_ids)), "to": draw(st.sampled_from(node_ids)),
               "length": draw(st.sampled_from(["100.0", "0.0", "12.5", "7"])), "freespeed": draw(st.sampled_from(["13.89", "8.33", "27.78"])),
               "capacity": draw(st.sampled_from(["600.0", "1800.0"])), "permlanes": draw(st.sampled_from(["1.0", "2.0", "1.5"])),
               "oneway": "1"}
        if draw(st.booleans()):
            xml["modes"] = draw(mode_sets)
        if extra and draw(st.booleans()):
            xml[draw(names.filter(lambda name: name not in xml))] = draw(values)
        links[link_id] = (xml, attributes("link", link_attrs))
    return nodes, links


def _text(nodes, links, crs: str | None = CRS) -> str:
    return _network([_block("node", xml, attrs) for xml, attrs in nodes.values()],
                    [_block("link", xml, attrs) for xml, attrs in links.values()], crs)


lines = st.sampled_from([
    "<network>", "\t<nodes>", "\t</nodes>", '\t\t<node id="a" x="1" y="2" >', "\t\t</node>", '\t\t<node id="b" x="1" y="2" />',
    '\t\t<link id="l" from="a" to="b" >', "\t\t</link>", '\t\t<link id="m" from="a" to="b"/>', "\t\t\t<attributes>",
    '\t\t\t\t<attribute name="n" class="c">v</attribute>', "", "  ", "\t\t<nodes", "\t\t</node> ", "<!-- \t\t<node -->",
]) | st.text(xml_chars, max_size=12)


@settings(max_examples=50)
@given(parts=st.lists(st.tuples(lines, st.sampled_from(["\n", "\r\n"])), max_size=12), last_end=st.booleans(), zipped=st.booleans())
def test_reading_blocks_splits_a_file_without_losing_or_changing_a_character(parts, last_end, zipped) -> None:
    """c8e7e0cf: the block reader is a partition of the file: the pieces it yields, joined in order, are the
    file's text with its own line ends, plain or gzipped; node and link pieces start with their tag; a block
    left open at the end is blocked as ``unterminated_block`` instead of being dropped."""
    text = "".join(line + end for line, end in parts)
    if parts and not last_end:
        text = text[:-len(parts[-1][1])]
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / ("network.xml.gz" if zipped else "network.xml")
        path.write_bytes(gzip.compress(text.encode("utf-8")) if zipped else text.encode("utf-8"))
        pieces: list[tuple[str, str]] = []
        try:
            for piece in matsim_network.read_blocks(path):
                pieces.append(piece)
        except MatsimImportBlocked as blocked:
            assert blocked.code == "unterminated_block"
            assert text.startswith("".join(payload for _, payload in pieces))
            return
        assert "".join(payload for _, payload in pieces) == text
        for kind, payload in pieces:
            assert kind in {"text", "node", "link"}
            if kind != "text":
                assert payload.startswith(f"\t\t<{kind} ")
                assert payload.rstrip("\r\n").endswith(("/>", f"\t\t</{kind}>"))


@settings(max_examples=50)
@given(network=networks(), shuffle=st.randoms(use_true_random=False))
def test_reading_a_network_keeps_every_node_link_value_and_attribute(network, shuffle) -> None:
    """c8e7e0cf: every generated node and link is read back in file order with exactly its XML values and its
    attributes (name, class, text), including ``&``, ``<``, quotes and non-ASCII characters in ids and values;
    the fast head reader agrees with the XML parser; the comparison form does not depend on block order; the
    file is not changed."""
    nodes, links = network
    text = _text(nodes, links)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "network.xml"
        path.write_bytes(text.encode("utf-8"))
        skeleton, read_nodes, read_links = matsim_network.read_network(path)
        assert path.read_bytes() == text.encode("utf-8")
        for generated, read in ((nodes, read_nodes), (links, read_links)):
            assert list(read) == list(generated)
            for key, (xml, attrs) in generated.items():
                assert read[key]["xml"] == xml and list(read[key]["xml"]) == list(xml)
                assert read[key]["attrs"] == [tuple(item) for item in attrs]
        assert matsim_network.network_crs(skeleton) == CRS
        rebuilt = ""
        for position, segment in enumerate(skeleton):
            rebuilt += segment + "".join(_block(kind, *generated[key]) for kind, generated, read in (
                ("node", nodes, read_nodes), ("link", links, read_links)) for key in read if read[key]["seg"] == position)
        assert rebuilt == text
        for kind, payload in matsim_network.read_blocks(path):
            if kind != "text":
                assert matsim_network.head_attrs(payload) == matsim_network.parse_block(payload)[0]
        node_blocks = [_block("node", xml, attrs) for xml, attrs in nodes.values()]
        link_blocks = [_block("link", xml, attrs) for xml, attrs in links.values()]
        shuffle.shuffle(node_blocks)
        shuffle.shuffle(link_blocks)
        other = Path(directory) / "shuffled.xml"
        other.write_bytes(_network(node_blocks, link_blocks).encode("utf-8"))
        assert matsim_network.canonical_values(other) == matsim_network.canonical_values(path)


@given(kind=st.sampled_from(["node", "link"]), xml=st.dictionaries(names, values, min_size=1, max_size=5),
       attrs=attribute_lists, order=st.lists(names, max_size=4, unique=True), sort_attrs=st.booleans())
def test_a_written_block_reads_back_to_the_values_it_was_written_from(kind, xml, attrs, order, sort_attrs) -> None:
    """c8e7e0cf: for any XML values and attributes, a block written in the MATSim layout parses back to exactly
    those values, classes and texts; the listed attribute order comes first, sorting changes only the order,
    and both readers of the head agree."""
    block = matsim_network.write_block(kind, order, xml, {name: value for name, _, value in attrs},
                                       {name: cls for name, cls, _ in attrs}, sort_attrs)
    read_xml, read_attrs = matsim_network.parse_block(block)
    assert read_xml == xml
    assert list(read_xml) == [key for key in order if key in xml] + [key for key in xml if key not in order]
    assert sorted(read_attrs) == sorted(tuple(item) for item in attrs)
    assert read_attrs == (sorted(tuple(item) for item in attrs) if sort_attrs else [tuple(item) for item in attrs])
    assert matsim_network.head_attrs(block) == xml
    assert block.startswith(f"\t\t<{kind} ") and block.endswith(f"\t\t</{kind}>\n")


def _guard_codes(nodes, links) -> set[str]:
    """Slow reference: every reason this network cannot be carried exactly."""
    codes = set()
    if any(not key or key[0] == ":" or set(key) & set(" \t\n\r|\\'\";,<>&") for key in [*nodes, *links]):
        codes.add("invalid_sumo_id")
    texts = [text for xml, attrs in [*nodes.values(), *links.values()] for text in [*xml.values(), *(v for _, _, v in attrs)]]
    if any(char in text for text in texts for char in "\t\n\r"):
        codes.add("value_with_tab_or_line_break")
    if any(name == "disallowedNextLinks" for _, attrs in links.values() for name, _, _ in attrs):
        codes.add("turn_restrictions_present")
    with_z = sum("z" in xml for xml, _ in nodes.values())
    if 0 < with_z < len(nodes):
        codes.add("partial_z")
    if {end for xml, _ in links.values() for end in (xml["from"], xml["to"])} - set(nodes):
        codes.add("link_node_missing")
    return codes


odd_ids = clean_ids | st.text(id_alphabet + " |;,'\"<>&\\", min_size=1, max_size=5) | st.just(":internal")
odd_values = values | st.sampled_from(["x\ty", "line\none", "cr\rlf"])
odd_attributes = st.lists(st.tuples(names | st.just("disallowedNextLinks"), st.just("java.lang.String"), odd_values),
                          max_size=2, unique_by=lambda item: item[0])


@given(network=networks(ids=odd_ids, node_attrs=odd_attributes, link_attrs=odd_attributes), z=st.lists(st.booleans(), min_size=5, max_size=5),
       dangling=st.booleans())
def test_the_guards_block_exactly_the_networks_sumo_cannot_carry_exactly(network, z, dangling) -> None:
    """c8e7e0cf (tests/test_matsim_import.py::test_guards_block_before_anything_is_lost): a network passes the
    guards exactly when no id is invalid for SUMO, no value holds a tab or line break, no link carries turn
    restrictions, z is given for all nodes or none and every link end exists; otherwise it is blocked with one
    of the reasons that apply, and the guard changes nothing."""
    nodes, links = network
    for (xml, _), has_z in zip(nodes.values(), z):
        if has_z:
            xml["z"] = "1.5"
    if dangling and links:
        next(iter(links.values()))[0]["to"] = "missing node"
    parsed_nodes = {key: {"xml": dict(xml), "attrs": [tuple(item) for item in attrs]} for key, (xml, attrs) in nodes.items()}
    parsed_links = {key: {"xml": dict(xml), "attrs": [tuple(item) for item in attrs]} for key, (xml, attrs) in links.items()}
    before = json.dumps([parsed_nodes, parsed_links], sort_keys=True)
    codes = _guard_codes(nodes, links)
    if codes:
        with pytest.raises(MatsimImportBlocked) as blocked:
            matsim_sumo.check_lossless_guards(parsed_nodes, parsed_links)
        assert blocked.value.code in codes
    else:
        matsim_sumo.check_lossless_guards(parsed_nodes, parsed_links)
    assert json.dumps([parsed_nodes, parsed_links], sort_keys=True) == before


def _reference_connections(links) -> set[tuple[str, str]]:
    """Transitions with a shared mode, computed without the importer (as tests/test_matsim_import.py does)."""
    ends = {key: (xml["from"], xml["to"], set(filter(None, xml.get("modes", "car").split(",")))) for key, (xml, _) in links.items()}
    expected = set()
    for i, (i_from, i_to, i_modes) in ends.items():
        for o, (o_from, _, o_modes) in ends.items():
            if i_to == o_from and i_modes & o_modes:
                expected.add((f"{i}__loop_return" if i_from == i_to else i, o))
    expected.update((i, f"{i}__loop_return") for i, (i_from, i_to, _) in ends.items() if i_from == i_to)
    return expected


@settings(max_examples=40)
@given(network=networks(), with_crs=st.booleans(), name=st.from_regex(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,6}", fullmatch=True))
def test_the_plain_xml_carries_every_matsim_value_and_exactly_the_shared_mode_transitions(network, with_crs, name) -> None:
    """c8e7e0cf (tests/test_matsim_import.py::test_edges_keep_values_verbatim_and_derive_native_fields,
    ::test_missing_modes_use_the_dtd_default_car): every node and link becomes a SUMO node and edge whose
    params hold each MATSim XML value and attribute verbatim; a link without modes is a car link; the
    connections are exactly the transitions between links that share a mode (self-loops through their return
    edge); isolated nodes are kept in the sidecar; the source file is unchanged."""
    nodes, links = network
    assume(links)  # a network without a link is blocked (reported as "interleaved_blocks")
    text = _text(nodes, links, CRS if with_crs else None)
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "network.xml"
        source.write_bytes(text.encode("utf-8"))
        result = matsim_sumo.write_sumo_plain_xml(network_file=source, out_dir=Path(directory) / "sumo", name=name,
                                                  mode_map=dict(matsim_sumo.DEFAULT_MODE_MAP))
        assert source.read_bytes() == text.encode("utf-8")
        assert result["source_sha256"] == matsim_network.sha256_file(source)
        assert (result["nodes"], result["links"]) == (len(nodes), len(links))
        written_nodes = {node.get("id"): node for node in ET.parse(result["files"]["nodes"]).getroot().iter("node")}
        written_edges = {edge.get("id"): edge for edge in ET.parse(result["files"]["edges"]).getroot().iter("edge")}
        loops = {key for key, (xml, _) in links.items() if xml["from"] == xml["to"]}
        assert set(written_nodes) == set(nodes) | {f"{key}__loop" for key in loops}
        assert set(written_edges) == set(links) | {f"{key}__loop_return" for key in loops}
        for key, (xml, attrs) in nodes.items():
            params = {param.get("key"): param.get("value") for param in written_nodes[key].iter("param")}
            assert params == {**{f"matsim:{k}": v for k, v in xml.items() if k != "id"},
                              **{f"matsim:attr:{k}": v for k, _, v in attrs}}
        for key, (xml, attrs) in links.items():
            params = {param.get("key"): param.get("value") for param in written_edges[key].iter("param")}
            kept = {f"matsim:{k}": v for k, v in xml.items() if k not in {"id", "from", "to"}}
            if key in loops:
                kept["matsim:to"] = xml["to"]
            assert params == {**kept, **{f"matsim:attr:{k}": v for k, _, v in attrs}}
            assert written_edges[key].get("from") == xml["from"]
            modes = set(xml.get("modes", "car").split(","))
            assert written_edges[key].get("allow").split() == sorted({c for mode in modes for c in matsim_sumo.DEFAULT_MODE_MAP[mode]})
            assert float(written_edges[key].get("length")) == max(float(xml["length"]), 0.1)
        connections = [(item.get("from"), item.get("to")) for item in ET.parse(result["files"]["connections"]).getroot().iter("connection")]
        assert len(connections) == len(set(connections)) == result["connections_written"]
        assert set(connections) == _reference_connections(links)
        sidecar = json.loads(Path(result["files"]["sidecar"]).read_text(encoding="utf-8"))
        used = {end for xml, _ in links.values() for end in (xml["from"], xml["to"])}
        assert list(sidecar["isolated_nodes"]) == [key for key in nodes if key not in used]
        assert (sidecar["node_ids"], sidecar["link_ids"]) == (list(nodes), list(links))
        assert sidecar["source_sha256"] == result["source_sha256"]


@settings(max_examples=40)
@given(network=networks(extra=False), kind=st.sampled_from(["node", "link"]), name=names, value=values, data=st.data())
def test_an_attribute_name_with_two_classes_blocks_the_import_and_leaves_the_source(network, kind, name, value, data) -> None:
    """c8e7e0cf: one attribute name has one class among the nodes and one among the links. A network that gives
    a name a second class is blocked as ``attribute_class_conflict`` instead of being written with one of the
    two; the source file is unchanged. The same name on a node and on a link may differ in class."""
    nodes, links = network
    elements = nodes if kind == "node" else links
    assume(len(elements) >= 2)
    first, second = data.draw(st.lists(st.sampled_from(sorted(elements)), min_size=2, max_size=2, unique=True))
    for key, cls in ((first, "java.lang.String"), (second, "java.lang.Double")):
        xml, attrs = elements[key]
        elements[key] = (xml, [item for item in attrs if item[0] != name] + [(name, cls, value)])
    for key, (xml, attrs) in elements.items():
        if key not in (first, second):
            elements[key] = (xml, [item for item in attrs if item[0] != name])
    assume(links)
    text = _text(nodes, links)
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "network.xml"
        source.write_bytes(text.encode("utf-8"))
        with pytest.raises(MatsimImportBlocked) as blocked:
            matsim_sumo.write_sumo_plain_xml(network_file=source, out_dir=Path(directory) / "sumo", name="n",
                                             mode_map=dict(matsim_sumo.DEFAULT_MODE_MAP))
        assert blocked.value.code == "attribute_class_conflict"
        assert source.read_bytes() == text.encode("utf-8")


@given(items=st.lists(st.sampled_from(MODES + ["", " ", " car ", "bike ", "x,y"]), max_size=6), shuffle=st.randoms(use_true_random=False))
def test_a_mode_list_reads_the_same_as_a_comma_string_or_a_list_in_any_order(items, shuffle) -> None:
    """c8e7e0cf (``--exclude-modes``): a mode list is the set of its non-empty trimmed entries, whether it is
    given as one comma string or as a list, in any order and with repeats; ``None`` is the empty set; a link
    without a modes attribute has the DTD default ``car``."""
    plain = [item for item in items if "," not in item]
    expected = {item.strip() for item in plain if item.strip()}
    shuffled = plain + plain[:1]
    shuffle.shuffle(shuffled)
    assert matsim_network.parse_mode_list(plain) == matsim_network.parse_mode_list(",".join(shuffled)) == expected
    assert matsim_network.parse_mode_list(tuple(shuffled)) == expected and matsim_network.parse_mode_list(None) == set()
    assert matsim_network.link_modes({}) == {"car"}
    assert matsim_network.link_modes({"modes": ",".join(shuffled)}) == {item for item in shuffled if item}


@settings(max_examples=40)
@given(network=networks(), excluded=st.lists(st.sampled_from(MODES), max_size=4, unique=True))
def test_an_extract_drops_only_links_whose_modes_are_all_excluded_and_copies_the_rest_verbatim(network, excluded) -> None:
    """c8e7e0cf (tests/test_matsim_import.py::test_exclude_modes_drops_only_links_whose_modes_are_all_excluded,
    ::test_exclude_modes_changes_node_selection_and_pass_through): without a boundary the extract keeps exactly
    the links with a mode that is not excluded and exactly their end nodes, each block byte for byte and in
    order, every other line unchanged; the counts in the report add up; the source is unchanged and is never
    the output."""
    nodes, links = network
    text = _text(nodes, links)
    kept_links = [key for key, (xml, _) in links.items() if not set(xml.get("modes", "car").split(",")) <= set(excluded)]
    kept_nodes = [key for key in nodes if any(key in (links[link][0]["from"], links[link][0]["to"]) for link in kept_links)]
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "network.xml"
        source.write_bytes(text.encode("utf-8"))
        with pytest.raises(ValueError, match="overwrite"):
            matsim_network.extract_matsim_region(network_file=source, output_file=source, exclude_modes=excluded)
        output = Path(directory) / "out" / "extract.xml"
        report = matsim_network.extract_matsim_region(network_file=source, output_file=output, exclude_modes=excluded)
        assert source.read_bytes() == text.encode("utf-8")
        expected = _network([_block("node", *nodes[key]) for key in kept_nodes], [_block("link", *links[key]) for key in kept_links])
        assert output.read_bytes() == expected.encode("utf-8")
        assert (report["source_nodes"], report["source_links"]) == (len(nodes), len(links))
        assert (report["extract_nodes"], report["extract_links"]) == (len(kept_nodes), len(kept_links))
        assert report["source_links_dropped_by_mode"] == len(links) - len(kept_links)
        assert report["exclude_modes"] == sorted(excluded) and report["extract_sha256"] == matsim_network.sha256_file(output)
        if not excluded:
            assert output.read_bytes() == text.encode("utf-8") or len(kept_nodes) < len(nodes)


@settings(max_examples=25)
@given(files=st.lists(st.sampled_from(["keep.txt", ".hidden", "sub"]), max_size=2, unique=True), exists=st.booleans(),
       is_file=st.booleans(), input_inside=st.booleans())
def test_an_import_writes_only_into_a_new_or_empty_directory_that_holds_no_input(files, exists, is_file, input_inside) -> None:
    """c8e7e0cf (tests/test_matsim_import.py::test_outputs_never_go_into_a_used_directory_or_over_an_input,
    AGENTS.md rule 1): the output directory is accepted exactly when it does not exist or is an empty
    directory and no input lies inside it; a refusal changes nothing on disk."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        output = root / "out"
        if exists and is_file:
            output.write_bytes(b"x")
        elif exists:
            output.mkdir()
            for name in files:
                (output / name).mkdir() if name == "sub" else (output / name).write_bytes(b"keep")
        source = (output / "net.xml") if input_inside else (root / "net.xml")
        if not input_inside:
            source.write_bytes(b"<network/>")
        before = sorted(str(path.relative_to(root)) for path in root.rglob("*"))
        allowed = (not exists or (not is_file and not files)) and not input_inside
        if allowed:
            matsim_sumo._check_new_output_dir(output, [source])
        else:
            with pytest.raises(ValueError, match="output_dir must"):
                matsim_sumo._check_new_output_dir(output, [source])
        assert sorted(str(path.relative_to(root)) for path in root.rglob("*")) == before


@given(value_identical=st.booleans(), counts=st.dictionaries(
           st.sampled_from(["node_missing_in_sumo", "link_missing_in_sumo", *matsim_sumo.BLOCKING_NATIVE_PROBLEMS, "harmless_note"]),
           st.integers(0, 3), max_size=5),
       missing=st.integers(0, 2), extra=st.integers(0, 2), edges=st.lists(st.text(max_size=3), max_size=2),
       junctions=st.lists(st.text(max_size=3), max_size=2))
def test_a_roundtrip_counts_as_lossless_only_when_nothing_differs(value_identical, counts, missing, extra, edges, junctions) -> None:
    """c8e7e0cf: a roundtrip has no blocking reason exactly when the rebuilt values are identical, no node,
    link or native field is missing or changed, the connections equal the MATSim transitions and SUMO holds no
    unexpected element; every defect adds its own reason, and a note that is not blocking adds none."""
    roundtrip = {"value_identical": value_identical, "problems": {code: {"count": count} for code, count in counts.items()},
                 "connections_missing": {"count": missing}, "connections_extra": {"count": extra},
                 "unexpected_sumo_edges": edges, "unexpected_sumo_junctions": junctions}
    reasons = matsim_sumo.roundtrip_reasons(roundtrip)
    blocking = {code for code, count in counts.items() if count and code != "harmless_note"}
    clean = value_identical and not blocking and not missing and not extra and not edges and not junctions
    assert (reasons == []) == clean and len(reasons) == len(set(reasons))
    assert blocking <= set(reasons) and "harmless_note" not in reasons
    assert ("rebuilt_values_differ" in reasons) == (not value_identical)
    assert ("connections_differ_from_matsim_transitions" in reasons) == bool(missing or extra)
    assert ("unexpected_sumo_elements" in reasons) == bool(edges or junctions)


@settings(max_examples=6)
@given(network=networks(extra=False), data=st.data())
def test_an_import_reported_as_measured_rebuilds_the_source_byte_for_byte(network, data) -> None:
    """c8e7e0cf (tests/test_matsim_import.py::test_roundtrip_is_byte_identical_with_equal_connection_sets): a
    generated network in the MATSim writer layout imports as ``measured`` and the network rebuilt from the SUMO
    net and the sidecar is the source byte for byte, with every transition as one connection; the source is
    only read; a blocked import always names a reason."""
    if matsim_sumo.find_netconvert() is None:
        pytest.skip("netconvert required")
    nodes, links = network
    assume(links)
    # netconvert 1.27/1.28 does not find a node whose id has a character outside Latin-1 ("to-node is not known");
    # such an import ends blocked with netconvert_failed.
    assume(all(key.encode("latin-1", "ignore").decode("latin-1") == key for key in [*nodes, *links]))
    order = ["id", "from", "to", "length", "freespeed", "capacity", "permlanes", "oneway", "modes"]
    node_blocks = [matsim_network.write_block("node", ["id", "x", "y"], xml, {n: v for n, _, v in attrs}, {n: "java.lang.String" for n, _, _ in attrs}, True)
                   for xml, attrs in nodes.values()]
    link_blocks = [matsim_network.write_block("link", order, xml, {n: v for n, _, v in attrs}, {n: "java.lang.String" for n, _, _ in attrs}, True)
                   for xml, attrs in links.values()]
    text = _network(node_blocks, link_blocks)
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "network.xml"
        source.write_bytes(text.encode("utf-8"))
        report = matsim_sumo.import_matsim_network(network_file=source, output_dir=Path(directory) / "out", name="net")
        assert source.read_bytes() == text.encode("utf-8")
        assert report["status"] in {"measured", "blocked"}
        if report["status"] == "blocked":
            assert report["reasons"]
        if any(xml["from"] == xml["to"] for xml, _ in links.values()):
            return  # a link from a node to itself: SUMO cannot state its transition onto itself; blocked with a reason
        assert report["status"] == "measured", (report["reasons"], text)
        assert report["roundtrip"]["byte_identical"] and report["roundtrip"]["value_identical"]
        assert (Path(directory) / "out" / "roundtrip" / "net.rebuilt_network.xml").read_bytes() == text.encode("utf-8")
        assert report["convert"]["connections_written"] == len(_reference_connections(links)) == report["roundtrip"]["connections_sumo"]
