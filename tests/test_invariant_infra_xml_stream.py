"""Invariants of the streamed XML reader and writer, checked against ElementTree on generated documents.

Every property here is TESTED (hypothesis), not proved: the input domain is every well-formed XML document.
"""
from __future__ import annotations

import io
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest
from hypothesis import given, strategies as st

from astra_sumo.core.xml_stream import DirectChildren, compact_tree, read_blocks, rewrite_indented

NAMESPACE = "urn:astra:test"
# Characters an XML 1.0 document may hold; ElementTree writes them and expat reads them back.
_XML_TEXT = st.text(
    st.one_of(st.sampled_from(" \t\n\r<>&\"'#-;:/\\="), st.characters(min_codepoint=0x20, max_codepoint=0x2FFF),
              st.characters(min_codepoint=0x10000, max_codepoint=0x1F6FF)), max_size=8)
_BLANK = st.sampled_from(["", " ", "\n", "\n    ", "\t\n "])
_TAGS = st.sampled_from(["edge", "lane", "param", "junction", "connection", "tlLogic", "phase", "Ünï"])
_KEYS = st.sampled_from(["id", "key", "value", "from", "to", "type", "état"])


def _elements(*, namespaces: bool) -> st.SearchStrategy[ET.Element]:
    tags = st.one_of(_TAGS, _TAGS.map(lambda tag: f"{{{NAMESPACE}}}{tag}")) if namespaces else _TAGS
    keys = st.one_of(_KEYS, _KEYS.map(lambda key: f"{{{NAMESPACE}}}{key}")) if namespaces else _KEYS

    def build(children: st.SearchStrategy[list[ET.Element]]) -> st.SearchStrategy[ET.Element]:
        def make(tag, attributes, text, tail, kids):
            element = ET.Element(tag, attributes)
            element.text, element.tail = text, tail
            element.extend(kids)
            return element
        text = st.one_of(st.none(), _BLANK, _XML_TEXT)
        return st.builds(make, tags, st.dictionaries(keys, _XML_TEXT, max_size=3), text, text, children)

    return st.recursive(build(st.just([])), lambda inner: build(st.lists(inner, max_size=3)), max_leaves=12)


def _documents(*, namespaces: bool) -> st.SearchStrategy[bytes]:
    def serialize(root: ET.Element, declaration: bool) -> bytes:
        root.tail = None
        return ET.tostring(root, encoding="utf-8", xml_declaration=declaration)
    return st.builds(serialize, _elements(namespaces=namespaces), st.booleans())


def _serialized(elements) -> list[bytes]:
    return [ET.tostring(element, encoding="utf-8") for element in elements]


@given(document=_documents(namespaces=True), size=st.integers(1, 40))
def test_direct_children_are_the_children_of_a_parsed_tree_for_any_document_and_block_size(document, size):
    tree = ET.fromstring(document)
    stream = DirectChildren(read_blocks(io.BytesIO(document), size))

    assert _serialized(stream) == _serialized(tree)
    assert (stream.root.tag, stream.root.attrib, stream.root.text) == (tree.tag, tree.attrib, tree.text)
    assert len(stream.root) == 0


@given(document=_documents(namespaces=True), size=st.integers(1, 40))
def test_direct_children_read_the_same_from_text_blocks_as_from_bytes(document, size):
    text = document.decode("utf-8")
    if text.startswith("<?xml"):
        text = text.split("?>", 1)[1]  # a str document carries no encoding declaration
    from_text = DirectChildren(read_blocks(io.StringIO(text), size))

    assert _serialized(from_text) == _serialized(ET.fromstring(document))


@given(document=_documents(namespaces=True), size=st.integers(1, 40))
def test_recorded_namespaces_are_those_a_whole_parse_reports(document, size):
    stream = DirectChildren(read_blocks(io.BytesIO(document), size), record_namespaces=True)
    list(stream)

    assert stream.namespaces == [item for _event, item in ET.iterparse(io.BytesIO(document), events=("start-ns",))]


def test_a_stream_is_read_once_and_a_second_pass_is_not_the_first():
    """REFUTED assumption: ``DirectChildren`` over re-readable blocks is not re-iterable.

    The first pass leaves ``root`` set, so a second pass takes the document root for a child. Every caller in the
    package builds a new stream per pass, which is the only supported use.
    """
    blocks = [b"<net><edge id='a'/></net>"]
    stream = DirectChildren(blocks)
    assert [child.tag for child in stream] == ["edge"]

    with pytest.raises(IndexError):
        list(stream)


@given(document=_documents(namespaces=True), size=st.integers(1, 40))
def test_compact_tree_is_the_parsed_tree(document, size):
    compact = compact_tree(read_blocks(io.BytesIO(document), size))

    assert ET.tostring(compact, encoding="utf-8") == ET.tostring(ET.fromstring(document), encoding="utf-8")


@given(document=_documents(namespaces=False), size=st.integers(1, 40),
       owners=st.sets(st.sampled_from(["edge", "lane", "param", "junction"]), max_size=3))
def test_compact_tree_leaves_out_exactly_the_parameters_of_the_named_owners(document, size, owners):
    expected = ET.fromstring(document)
    for owner in [element for element in expected.iter() if element.tag in owners]:
        for parameter in owner.findall("param"):
            owner.remove(parameter)

    compact = compact_tree(read_blocks(io.BytesIO(document), size), without_params_of=owners)

    assert ET.tostring(compact, encoding="utf-8") == ET.tostring(expected, encoding="utf-8")


_ACTIONS = st.lists(st.sampled_from(["keep", "drop", "change", "replace", "namespaced"]), min_size=1, max_size=6)


def _edit(actions: list[str]):
    """An edit that depends only on the position of the element, as both callers of ``rewrite_indented`` use."""
    def edit(index: int, element: ET.Element) -> ET.Element | None:
        action = actions[index % len(actions)]
        if action == "drop":
            return None
        if action == "change":
            element.set("type", "pri<or>ity & \"more\"")
        if action == "replace":
            replacement = ET.Element("tlLogic", {"id": f"r{index}"})
            ET.SubElement(replacement, "phase", {"state": "Gr"})
            replacement.tail = element.tail
            return replacement
        if action == "namespaced":
            element.set(f"{{{NAMESPACE}}}mark", "1")
        return element
    return edit


def _tree_rewrite(path: Path, edit, space: str) -> None:
    tree = ET.parse(path)
    root = tree.getroot()
    for index, element in enumerate(list(root)):
        kept = edit(index, element)
        if kept is None:
            root.remove(element)
        elif kept is not element:
            root[list(root).index(element)] = kept
    ET.indent(root, space=space)
    tree.write(path, encoding="utf-8", xml_declaration=True)


@given(document=_documents(namespaces=True), actions=_ACTIONS, space=st.sampled_from(["    ", "  ", "\t", ""]))
def test_an_indented_rewrite_writes_the_bytes_of_the_edited_tree(tmp_path, document, actions, space):
    streamed, whole = tmp_path / "streamed.xml", tmp_path / "whole.xml"
    streamed.write_bytes(document)
    whole.write_bytes(document)

    rewrite_indented(streamed, _edit(actions), space=space)
    _tree_rewrite(whole, _edit(actions), space)

    assert streamed.read_bytes() == whole.read_bytes()
    assert list(tmp_path.glob(".torii-*.tmp")) == []


@given(document=_documents(namespaces=True), actions=_ACTIONS)
def test_an_indented_rewrite_changes_nothing_but_blank_text(tmp_path, document, actions):
    """What the edit keeps is kept: tags, attributes and every text that is not only whitespace."""
    def content(element: ET.Element):
        def text(value):
            return value if value and value.strip() else None
        return (element.tag, sorted(element.attrib.items()), text(element.text), text(element.tail),
                [content(child) for child in element])

    path, whole = tmp_path / "rewritten.xml", tmp_path / "whole.xml"
    path.write_bytes(document)
    whole.write_bytes(document)
    rewrite_indented(path, _edit(actions))
    _tree_rewrite(whole, _edit(actions), "    ")
    first = path.read_bytes()

    assert content(ET.parse(path).getroot()) == content(ET.parse(whole).getroot())
    rewrite_indented(path, lambda index, element: element)
    assert path.read_bytes() == first, "a second rewrite without an edit is not the identity"


@given(document=_documents(namespaces=True), failing=st.integers(0, 4))
def test_an_edit_that_raises_leaves_the_file_as_it_was(tmp_path, document, failing):
    path = tmp_path / "kept.xml"
    path.write_bytes(document)

    def edit(index: int, element: ET.Element) -> ET.Element:
        if index == failing:
            raise RuntimeError("stop")
        return element

    if len(ET.fromstring(document)) > failing:
        with pytest.raises(RuntimeError):
            rewrite_indented(path, edit)
        assert path.read_bytes() == document
    assert list(tmp_path.glob(".torii-*.tmp")) == []


def test_the_fallback_rewrite_calls_the_edit_again_for_elements_it_already_saw(tmp_path):
    """REFUTED assumption: ``edit`` runs once per element.

    When a later top-level element uses a namespace (or nothing is kept) the streamed pass is abandoned and the
    file is rewritten as one tree, so ``edit`` sees the first elements twice. Both callers pass an edit that
    depends only on the index, which is what makes this safe; an edit that counts its calls would be wrong.
    """
    path = tmp_path / "n.xml"
    path.write_bytes(f'<net xmlns:x="{NAMESPACE}"><edge id="a"/><edge id="b"/><edge x:k="1" id="c"/></net>'.encode())
    seen: list[int] = []

    def edit(index: int, element: ET.Element) -> ET.Element:
        seen.append(index)
        return element

    rewrite_indented(path, edit)

    assert seen == [0, 1, 2, 0, 1, 2]
    assert [edge.get("id") for edge in ET.parse(path).getroot()] == ["a", "b", "c"]
