"""Read an XML document one direct child of its root at a time.

A parsed tree of a city network or OSM extract needs many times the file size in memory, so the build stages
walk the direct children of the root instead. Each child is complete when it is handed out, including the
``tail`` text that follows it, so ``ET.tostring(child)`` gives the same bytes as in a fully parsed tree.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from itertools import chain
from pathlib import Path
from types import GeneratorType
from typing import IO, AnyStr
from xml.etree import ElementTree as ET

from .artifact_io import atomic_writer

BLOCK_SIZE = 64 * 1024


def read_blocks(handle: IO[AnyStr], size: int = BLOCK_SIZE) -> Iterator[AnyStr]:
    """Blocks of an open text or binary file, read in the block size ElementTree.parse uses."""
    while block := handle.read(size):
        yield block


def binary_blocks(path: Path, size: int = BLOCK_SIZE) -> Iterator[bytes]:
    """Blocks of a file read as bytes, as ElementTree.parse(path) reads it."""
    with Path(path).open("rb") as handle:
        yield from read_blocks(handle, size)


def text_blocks(path: Path, size: int = BLOCK_SIZE) -> Iterator[str]:
    """Blocks of a file decoded as ``Path.read_text(encoding="utf-8")`` decodes it."""
    with Path(path).open(encoding="utf-8") as handle:
        yield from read_blocks(handle, size)


def _close(blocks: Iterator[object]) -> None:
    """Close a block generator now, so the file it reads is released when parsing ends or fails.

    A parse error raised from the parser keeps itself, and with it the suspended generator still inside its
    ``with open(...)``, alive in a reference cycle, so the file would stay open (and locked on Windows) until the
    cyclic garbage collector runs. Other block sources, such as an open file passed as its own blocks, belong to
    the caller and stay open.
    """
    if isinstance(blocks, GeneratorType):
        blocks.close()


class _NotPlain(Exception):
    """An element the direct serializer leaves to ElementTree: a namespace, a comment, a value that is no string."""


_escape_text = getattr(ET, "_escape_cdata", None)
_escape_attribute = getattr(ET, "_escape_attrib", None)


def _append_plain(write: Callable[[str], object], element: ET.Element) -> None:
    """What ElementTree's XML serializer writes for an element without namespaces, in the same order."""
    tag = element.tag
    if type(tag) is not str or tag[:1] == "{":
        raise _NotPlain
    write("<" + tag)
    for key, value in element.items():
        if type(key) is not str or key[:1] == "{" or type(value) is not str:
            raise _NotPlain
        write(' %s="%s"' % (key, _escape_attribute(value)))
    text = element.text
    if text or len(element):
        write(">")
        if text:
            if type(text) is not str:
                raise _NotPlain
            write(_escape_text(text))
        for child in element:
            _append_plain(write, child)
        write("</" + tag + ">")
    else:
        write(" />")
    tail = element.tail
    if tail:
        if type(tail) is not str:
            raise _NotPlain
        write(_escape_text(tail))


def _plain_text(element: ET.Element) -> str:
    parts: list[str] = []
    _append_plain(parts.append, element)
    return "".join(parts)


def _direct_serializer_matches() -> bool:
    """Whether the direct serializer writes this interpreter's ``ET.tostring`` bytes for a sample of every case."""
    if _escape_text is None or _escape_attribute is None:
        return False
    sample = ET.Element("edge", {"id": "a<b>&\"c'", "shape": "0,0\t1,1\r\n", "name": "Straße \ud83d"})
    sample.text = "\n  <&> "
    lane = ET.SubElement(sample, "lane", {"index": "0"})
    lane.tail = " & €\n"
    ET.SubElement(lane, "param", {"key": "k", "value": ""}).text = ""
    ET.SubElement(sample, "empty").tail = "\n"
    sample.tail = "\n    "
    try:
        text = _plain_text(sample)
        return (text == ET.tostring(sample, encoding="unicode")
                and text.encode("utf-8", "xmlcharrefreplace") == ET.tostring(sample, encoding="utf-8"))
    except Exception:  # noqa: BLE001 - any surprise leaves serialization to ElementTree.
        return False


_DIRECT_SERIALIZER = _direct_serializer_matches()


def element_text(element: ET.Element) -> str:
    """``ET.tostring(element, encoding="unicode")``, about three times faster for an element without namespaces.

    ``ET.tostring`` builds a writer and a table of qualified names for every call, which costs more than writing a
    lane or an OSM node. Stages that serialize each top-level element of a city file call this instead. An element
    with a namespace, a comment or a value that is not a plain string goes to ``ET.tostring``, and so does every
    element when the sample check at import found a difference.
    """
    if _DIRECT_SERIALIZER:
        try:
            return _plain_text(element)
        except _NotPlain:
            pass
    return ET.tostring(element, encoding="unicode")


def element_bytes(element: ET.Element) -> bytes:
    """``ET.tostring(element, encoding="utf-8")``, as fast as ``element_text``."""
    if _DIRECT_SERIALIZER:
        try:
            return _plain_text(element).encode("utf-8", "xmlcharrefreplace")
        except _NotPlain:
            pass
    return ET.tostring(element, encoding="utf-8")


def compact_tree(blocks: Iterable[str | bytes], *, without_params_of: Iterable[str] = ()) -> ET.Element:
    """Parse a whole document into a tree whose equal attribute values, texts and tails are one shared string.

    Sharing equal strings changes nothing a reader can see, but a city network needs about a third of the memory
    of a plain parse. The ``param`` children of elements tagged ``without_params_of`` are left out, about half of
    the elements of an OSM-derived network; pass those tags only for readers that never look at such parameters.
    Parse errors are raised as a whole-document parse raises them.
    """
    drop = frozenset(without_params_of)
    parser = ET.XMLPullParser(("end",))
    shared: dict[str, str] = {}
    intern = shared.setdefault
    root: ET.Element | None = None
    source = iter(blocks)
    try:
        for block in chain(source, [None]):
            if block is None:
                parser.close()
            else:
                parser.feed(block)
            for _event, element in parser.read_events():
                root = element
                attributes = element.attrib
                if attributes:
                    for key, value in attributes.items():
                        if len(value) <= 128:
                            attributes[key] = intern(value, value)
                text = element.text
                if text is not None and len(text) <= 128:
                    element.text = intern(text, text)
                if len(element):
                    if drop and element.tag in drop:
                        for child in list(element):
                            if child.tag == "param":
                                element.remove(child)
                            elif child.tail is not None and len(child.tail) <= 128:
                                child.tail = intern(child.tail, child.tail)
                    else:
                        for child in element:
                            tail = child.tail
                            if tail is not None and len(tail) <= 128:
                                child.tail = intern(tail, tail)
    finally:
        _close(source)
    return root  # parser.close() raises for a document without a root element


class DirectChildren:
    """Iterate over the direct children of the document root in document order.

    A child is handed out when the next sibling starts or the root ends, then removed from the root. The root
    keeps its tag, attributes and text and is available as ``root`` once iteration has started. Namespace
    declarations are collected in ``namespaces`` when ``record_namespaces`` is set. Parse errors are raised as
    ``ET.ParseError`` exactly as a whole-document parse raises them.
    """

    def __init__(self, blocks: Iterable[str | bytes], *, record_namespaces: bool = False) -> None:
        self._blocks = blocks
        self._events = ("start", "end", "start-ns") if record_namespaces else ("start", "end")
        self.root: ET.Element | None = None
        self.namespaces: list[tuple[str, str]] = []

    def __iter__(self) -> Iterator[ET.Element]:
        parser = ET.XMLPullParser(self._events)
        previous, depth = None, 0
        source = iter(self._blocks)
        try:
            for block in chain(source, [None]):
                if block is None:
                    parser.close()
                else:
                    parser.feed(block)
                for event, element in parser.read_events():
                    if event == "start-ns":
                        self.namespaces.append(element)
                    elif event == "start":
                        if self.root is None:
                            self.root = element
                            continue
                        if depth == 0 and previous is not None:
                            # The new sibling is already attached, so the finished child is the first one.
                            yield previous
                            previous = None
                            del self.root[0]
                        depth += 1
                    elif element is not self.root:
                        depth -= 1
                        if depth == 0:
                            previous = element
        finally:
            _close(source)
        if previous is not None:
            yield previous
            del self.root[0]


class _NamespacedElement(Exception):
    """A top-level element uses a namespace, which ElementTree declares on the root of the whole tree."""


def _uses_namespace(element: ET.Element) -> bool:
    return any(name[:1] == "{" for node in element.iter() for name in (node.tag, *node.keys()))


def rewrite_indented(
    path: Path,
    edit: Callable[[int, ET.Element], ET.Element | None],
    *,
    space: str = "    ",
) -> None:
    """Rewrite ``path`` as ``ET.indent(root, space)`` and ``ElementTree.write(path, "utf-8", xml_declaration=True)``
    write the edited tree, one top-level element at a time.

    ``edit(index, element)`` receives each top-level element with its position in the file and returns the element
    to keep (changed in place or a replacement) or ``None`` to drop it. The file is written in text mode as
    ElementTree writes it, so line ends follow the platform, and replaced only once complete. A tree whose
    top-level elements use namespaces, or that keeps no element, is rewritten as one tree.
    """
    path = Path(path)
    level_indent = "\n" + space
    try:
        with (
            atomic_writer(path, mode="w", encoding="utf-8", errors="xmlcharrefreplace") as handle,
            path.open("rb") as original,
        ):
            stream = DirectChildren(read_blocks(original))
            previous: ET.Element | None = None
            end_tag = ""

            def write(child: ET.Element, *, last: bool) -> None:
                ET.indent(child, space=space, level=1)
                if not child.tail or not child.tail.strip():
                    child.tail = level_indent
                if last and not child.tail.strip():
                    child.tail = "\n"
                handle.write(element_text(child))

            for index, element in enumerate(stream):
                kept = edit(index, element)
                if kept is None:
                    continue
                if _uses_namespace(kept):
                    raise _NamespacedElement
                if previous is None:
                    root = stream.root
                    if root.tag[:1] == "{":
                        raise _NamespacedElement
                    head = ET.Element(root.tag, root.attrib)
                    head.text = root.text if root.text and root.text.strip() else level_indent
                    serialized = ET.tostring(head, encoding="unicode", short_empty_elements=False)
                    split = serialized.rindex("</")
                    end_tag = serialized[split:]
                    handle.write("<?xml version='1.0' encoding='utf-8'?>\n" + serialized[:split])
                else:
                    write(previous, last=False)
                previous = kept
            if previous is None:
                raise _NamespacedElement
            write(previous, last=True)
            handle.write(end_tag)
    except _NamespacedElement:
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
