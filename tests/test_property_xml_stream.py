"""Properties of the streamed XML readers and of the sumolib load check, drawn from the bugs fixed in
``core/xml_stream.py`` and ``core/sumolib_load_check.py``."""
from __future__ import annotations

import copy
import io
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

from hypothesis import given, settings, strategies as st
import pytest

from astra_sumo.core.sumolib_load_check import SumolibLoadCheck
from astra_sumo.core.xml_stream import (
    DirectChildren,
    binary_blocks,
    compact_tree,
    read_blocks,
    rewrite_indented,
    text_blocks,
)

_TAGS = ("edge", "lane", "param", "junction", "connection", "tlLogic")
_VALUES = st.sampled_from(["", "a", "0.50", "x y", "<&>", 'say "hi"', "it's", "straße", "路", "a\tb"])
_TEXTS = st.sampled_from([None, None, "", "\n", "\n    ", "  ", "text", "a & b", "été "])


@st.composite
def elements(draw, depth: int = 0, *, namespaces: bool = False):
    tag = draw(st.sampled_from(_TAGS))
    if namespaces and draw(st.integers(0, 4)) == 0:
        tag = "{urn:astra:test}" + tag
    element = ET.Element(tag, draw(st.dictionaries(st.sampled_from(["id", "from", "allow", "key", "value"]), _VALUES,
                                                   max_size=3)))
    if namespaces and draw(st.integers(0, 6)) == 0:
        element.set("{urn:astra:attribute}type", "x")
    element.text = draw(_TEXTS)
    element.tail = draw(_TEXTS)
    if depth < 2:
        for _ in range(draw(st.integers(0, 3 if depth else 2))):
            element.append(draw(elements(depth + 1, namespaces=namespaces)))
    return element


@st.composite
def documents(draw, *, namespaces: bool = False, max_children: int = 5) -> bytes:
    root = ET.Element("net", draw(st.dictionaries(st.sampled_from(["version", "id"]), _VALUES, max_size=2)))
    root.text = draw(_TEXTS)
    for _ in range(draw(st.integers(0, max_children))):
        root.append(draw(elements(namespaces=namespaces)))
    return ET.tostring(root, encoding="utf-8", xml_declaration=draw(st.booleans()))


def _chunks(document, size: int) -> list:
    return [document[start:start + size] for start in range(0, len(document), size)]


def _broken(draw, document: bytes) -> bytes:
    """The document cut short, with a byte replaced or with text after its end."""
    kind = draw(st.sampled_from(["cut", "byte", "trailing"]))
    position = draw(st.integers(0, len(document) - 1))
    if kind == "cut":
        return document[:position]
    if kind == "byte":
        return document[:position] + draw(st.sampled_from([b"<", b"&", b">", b'"', b"\xff"])) + document[position + 1:]
    return document + b"<again/>"


def _whole(document: bytes):
    try:
        return ET.fromstring(document), None
    except ET.ParseError as error:
        return None, error


@given(documents(namespaces=True), st.integers(1, 40), st.booleans())
def test_streamed_children_serialize_like_the_children_of_a_whole_parse_for_any_block_size(document, size, as_text):
    """929b7dd5, 9b43adfe: read in blocks of any size, as bytes or as text, the direct children are the children of
    a whole-document parse in order, each with its tail, the root keeps its tag, attributes and text, and the
    recorded namespace declarations are the ones a whole parse reports."""
    whole = ET.fromstring(document)
    declared = document.startswith(b"<?xml")
    source = document.decode("utf-8") if as_text and not declared else document
    stream = DirectChildren(_chunks(source, size), record_namespaces=True)
    children = [ET.tostring(child) for child in stream]
    assert children == [ET.tostring(child) for child in whole]
    assert (stream.root.tag, stream.root.attrib, stream.root.text) == (whole.tag, whole.attrib, whole.text)
    assert len(stream.root) == 0
    assert stream.namespaces == [value for _, value in ET.iterparse(io.BytesIO(document), events=("start-ns",))]


@given(documents(), st.integers(1, 40), st.sampled_from(["direct", "compact"]), st.data())
def test_a_broken_document_raises_the_error_of_a_whole_parse_and_releases_its_block_source(document, size, reader, data):
    """4b2b01b7, fc92fd97: a streamed reader raises exactly the ParseError a whole-document parse raises, after the
    same complete children, and has then closed the block generator it was given, so the file behind it is released
    while the error is still held; an open file passed as its own blocks stays open for its caller."""
    broken = _broken(data.draw, document)
    whole, expected = _whole(broken)
    handle = io.BytesIO(broken)

    def blocks():
        with handle:
            yield from read_blocks(handle, size)

    def parse(source):
        if reader == "compact":
            return [ET.tostring(compact_tree(source))], None
        seen = []
        try:
            for child in DirectChildren(source):
                seen.append(ET.tostring(child))
        except ET.ParseError as error:
            return seen, error
        return seen, None

    try:
        seen, error = parse(blocks())
    except ET.ParseError as raised:
        seen, error = [], raised
    assert handle.closed
    if expected is None:
        assert error is None
        assert seen == ([ET.tostring(whole)] if reader == "compact" else [ET.tostring(child) for child in whole])
    else:
        assert error is not None and (str(error), error.code, error.position) == (
            str(expected), expected.code, expected.position)

    owned = io.BytesIO(broken)
    try:
        parse(owned)
    except ET.ParseError:
        pass
    assert not owned.closed


@given(documents(), st.integers(1, 40), st.sets(st.sampled_from(_TAGS), max_size=3))
def test_a_compact_tree_is_the_whole_tree_without_the_parameters_of_the_named_tags(document, size, drop):
    """9b43adfe: a compact tree serializes like the whole-document tree after removing the ``param`` children of
    every element whose tag was named, and like the whole tree when no tag is named."""
    whole = ET.fromstring(document)
    for element in list(whole.iter()):
        if element.tag in drop:
            for parameter in element.findall("param"):
                element.remove(parameter)
    assert ET.tostring(compact_tree(_chunks(document, size), without_params_of=drop)) == ET.tostring(whole)


@settings(max_examples=40)
@given(st.lists(st.sampled_from(["a", "é", "路", "\U0001f6a6", "\n", "\r", "\r\n", "<", " "]), max_size=40),
       st.integers(1, 9))
def test_file_blocks_join_to_what_a_whole_read_returns(pieces, size):
    """929b7dd5, 9b43adfe: the binary blocks of a file join to its bytes and the text blocks to what
    ``read_text(encoding="utf-8")`` returns, line ends and characters across block borders included."""
    text = "".join(pieces)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "file.xml"
        path.write_bytes(text.encode("utf-8"))
        assert b"".join(binary_blocks(path, size)) == path.read_bytes()
        assert "".join(text_blocks(path, size)) == path.read_text(encoding="utf-8")


def _edit(actions):
    def edit(index: int, element: ET.Element):
        action = actions[index % len(actions)]
        if action == "drop":
            return None
        if action == "set":
            element.set("type", "traffic_light")
        if action == "replace":
            replacement = ET.Element("edge", {"id": f"new{index}"})
            replacement.extend(element)
            replacement.tail = element.tail
            return replacement
        return element
    return edit


@settings(max_examples=50)
@given(documents(namespaces=True), st.lists(st.sampled_from(["keep", "keep", "drop", "set", "replace"]), min_size=1,
                                            max_size=5), st.sampled_from(["    ", "  ", "\t"]))
def test_an_indented_rewrite_writes_the_bytes_of_indent_and_write_on_the_edited_tree(document, actions, space):
    """9b43adfe: rewriting a file one top-level element at a time gives the bytes ``ET.indent`` and
    ``ElementTree.write`` give for the whole edited tree, for kept, changed, replaced and dropped elements, with or
    without namespaces, and leaves no temporary file."""
    edit = _edit(actions)
    with tempfile.TemporaryDirectory() as folder:
        streamed = Path(folder) / "streamed.net.xml"
        streamed.write_bytes(document)
        tree = ET.ElementTree(ET.fromstring(document))
        root = tree.getroot()
        for index, element in enumerate(list(root)):
            kept = edit(index, element)
            if kept is None:
                root.remove(element)
            elif kept is not element:
                root[list(root).index(element)] = kept
        ET.indent(root, space=space)
        expected = io.BytesIO()
        tree.write(expected, encoding="utf-8", xml_declaration=True)

        rewrite_indented(streamed, edit, space=space)

        assert streamed.read_bytes() == expected.getvalue()
        assert [path.name for path in Path(folder).iterdir()] == ["streamed.net.xml"]


@settings(max_examples=40)
@given(documents(), st.data())
def test_an_indented_rewrite_of_a_broken_file_raises_and_leaves_the_file_as_it_was(document, data):
    """9b43adfe, 4b2b01b7, AGENTS rule 1: a file that does not parse is not rewritten: the ParseError is raised, the
    bytes stay and no temporary file is left."""
    broken = _broken(data.draw, document)
    _, expected = _whole(broken)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "broken.net.xml"
        path.write_bytes(broken)
        if expected is None:
            rewrite_indented(path, lambda index, element: element)
            assert ET.tostring(ET.parse(path).getroot()) is not None
        else:
            with pytest.raises(ET.ParseError):
                rewrite_indented(path, lambda index, element: element)
            assert path.read_bytes() == broken
        assert [item.name for item in Path(folder).iterdir()] == ["broken.net.xml"]


_NETWORK = """<net version="1.20" junctionCornerDetail="5">
    <location netOffset="0.00,0.00" convBoundary="0.00,0.00,200.00,0.00" origBoundary="0.00,0.00,200.00,0.00" projParameter="!"/>
    <edge id=":D_0" function="internal">
        <lane id=":D_0_0" index="0" speed="13.89" length="3.00" shape="98.50,-1.60 101.50,-1.60"/>
    </edge>
    <edge id=":D_c0" function="crossing" crossingEdges="AB">
        <lane id=":D_c0_0" index="0" allow="pedestrian" speed="1.00" length="3.20" width="4.00" shape="98.00,0.00 98.00,-3.20"/>
    </edge>
    <edge id="AB" from="A" to="D" priority="1" shape="0.00,0.00 100.00,0.00">
        <lane id="AB_0" index="0" speed="13.89" length="100.00" width="3.20" shape="0.00,-1.60 98.50,-1.60">
            <param key="origId" value="1"/>
        </lane>
    </edge>
    <edge id="BC" from="D" to="C" priority="1">
        <lane id="BC_0" index="0" speed="13.89" length="100.00" shape="101.50,-4.80 200.00,-4.80"/>
        <lane id="BC_1" index="1" speed="13.89" length="100.00" shape="101.50,-1.60 200.00,-1.60"/>
    </edge>
    <tlLogic id="D" type="static" programID="0" offset="0">
        <phase duration="30" state="GG" minDur="5" maxDur="40"/>
        <phase duration="5" state="rr" next="0"/>
        <param key="k" value="v"/>
    </tlLogic>
    <junction id="A" type="dead_end" x="0.00" y="0.00" incLanes="" intLanes="" shape="0.00,0.00 0.00,-3.20"/>
    <junction id="D" type="traffic_light" x="100.00" y="0.00" incLanes="AB_0" intLanes=":D_0_0" shape="101.50,0.00 98.50,0.00">
        <request index="0" response="0" foes="0" cont="0"/>
    </junction>
    <junction id="C" type="dead_end" x="200.00" y="0.00" z="1.00" incLanes="BC_0 BC_1" intLanes="" shape="200.00,-6.40 200.00,0.00"/>
    <connection from="AB" to="BC" fromLane="0" toLane="1" via=":D_0_0" tl="D" linkIndex="0" dir="s" state="O"/>
    <connection from=":D_0" to="BC" fromLane="0" toLane="1" dir="s" state="M"/>
    <connection from=":D_w0" to=":D_c0" fromLane="0" toLane="0" tl="D" linkIndex="1" dir="s" state="M"/>
    <roundabout nodes="D" edges="AB"/>
</net>
"""
_JUNK = ("", "x", "1.5", "-9", "7", "inf", "nowhere", "1,a", ":D_0", "AB", "BC")
_INSERTS = (("phase", {"state": "G", "duration": "5"}), ("param", {"key": "k"}), ("param", {"key": "k", "value": "v"}),
            ("request", {"index": "0", "foes": "0", "response": "0"}), ("roundabout", {"nodes": "D"}),
            ("edge", {"id": "AB", "from": "A", "to": "D"}), ("lane", {"id": "x_0"}),
            ("connection", {"from": "BC", "to": "AB", "fromLane": "1", "toLane": "0", "dir": "s", "state": "M"}))


def _outcome(call) -> str:
    try:
        call()
    except Exception as error:  # noqa: BLE001 - the error raised is the result
        return f"{type(error).__name__}: {error}"
    return "loaded"


def _check(path: Path, *, with_programs: bool) -> SumolibLoadCheck:
    check = SumolibLoadCheck(with_programs=with_programs)
    stream = DirectChildren(binary_blocks(path))
    for element in stream:
        check.add(element, stream.root)
    check.finish(stream.root)
    return check


@st.composite
def changed_networks(draw) -> ET.Element:
    """The small network with up to two attributes removed or set to another value, or an element inserted."""
    root = ET.fromstring(_NETWORK)
    for _ in range(draw(st.integers(0, 2))):
        if draw(st.integers(0, 3)) == 0:
            tag, attributes = draw(st.sampled_from(_INSERTS))
            parent = draw(st.sampled_from([root, *root.findall("edge"), *root.findall("junction")]))
            parent.insert(draw(st.integers(0, len(parent))), ET.Element(tag, dict(attributes)))
            continue
        element = draw(st.sampled_from([node for node in root.iter() if node.attrib]))
        key = draw(st.sampled_from(sorted(element.attrib)))
        if draw(st.booleans()):
            del element.attrib[key]
        else:
            element.set(key, draw(st.sampled_from(_JUNK)))
    return root


@given(changed_networks(), st.booleans())
def test_the_load_check_raises_what_sumolib_raises_and_counts_the_lanes_it_loads(root, with_programs):
    """4b2b01b7: on a network with any attribute missing or changed, or an element out of place, the streamed load
    check raises the error ``sumolib.net.readNet`` raises or loads as it does, and then holds the lane count of
    every edge sumolib loaded."""
    sumolib_net = pytest.importorskip("sumolib.net")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "net.xml"
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
        loaded = []
        expected = _outcome(lambda: loaded.append(sumolib_net.readNet(str(path), withPrograms=with_programs)))
        checks = []
        assert _outcome(lambda: checks.append(_check(path, with_programs=with_programs))) == expected
        if loaded:
            assert checks[0].lane_counts == {edge.getID(): len(edge.getLanes()) for edge in loaded[0].getEdges()}


@settings(max_examples=60)
@given(changed_networks(), st.booleans(), st.data())
def test_a_network_element_in_an_xml_namespace_fails_the_load_check(root, with_programs, data):
    """fc92fd97: a network whose elements are in an XML namespace never passes the load check with nothing read:
    when the first element sumolib would read by its local name is namespaced, the check raises ValueError."""
    pytest.importorskip("sumolib.net")
    namespaced = copy.deepcopy(root)
    known = {"net", "location", "type", "edge", "lane", "neigh", "junction", "connection", "request", "roundabout",
             "param"} | ({"tlLogic", "phase"} if with_programs else set())
    whole = data.draw(st.booleans())
    target = None if whole else data.draw(st.sampled_from([node for node in namespaced if node.tag in known]))
    for node in (namespaced.iter() if whole else target.iter()):
        node.tag = "{urn:astra:other}" + node.tag
    with tempfile.TemporaryDirectory() as folder:
        path, plain = Path(folder) / "namespaced.net.xml", Path(folder) / "plain.net.xml"
        ET.ElementTree(namespaced).write(path, encoding="utf-8", xml_declaration=True)
        ET.ElementTree(root).write(plain, encoding="utf-8", xml_declaration=True)
        outcome = _outcome(lambda: _check(path, with_programs=with_programs))
        if whole:
            assert outcome.startswith("ValueError: the network element {urn:astra:other}net is in an XML namespace")
        else:
            # Elements before the namespaced one are checked as in the plain network.
            before = _outcome(lambda: _check(plain, with_programs=with_programs))
            assert outcome != "loaded"
            assert outcome.startswith("ValueError: the network element {urn:astra:other}") or outcome == before
