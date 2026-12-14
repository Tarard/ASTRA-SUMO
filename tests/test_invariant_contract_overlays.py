"""Invariants of the review overlays and of the atomic artifact writers.

Review overlays are SUMO additional files a person loads beside a network; the rule is that they hold display
elements only (``additional``, ``poi``, ``poly``, ``param``). Each test names how its invariant was settled:
PROVED-EXHAUSTIVE, TESTED (hypothesis, evidence only) or REFUTED (pinned).
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from astra_sumo.core import artifact_io
from astra_sumo.core.boundary_completeness import _write_overlay as write_boundary_overlay
from astra_sumo.core.connection_mode_audit import _write_network_connection_review_overlay
from astra_sumo.core.standard_nema_binding import _write_review_overlay as write_nema_overlay

DISPLAY_TAGS = {"additional", "poi", "poly", "param"}
# Text a network id, a reason or a finding could carry: XML syntax, element look-alikes, quotes, line breaks.
_HOSTILE = st.one_of(
    st.sampled_from(['"/><tlLogic id="x" type="static"/><poi id="', "</poi></additional><net>", "]]>", "<!--", "&amp;",
                     "&#0;", "a\nb", "a\tb", "'", '"', "<edge id='e'/>", "-12#3", "é ü", "\U0001F6A6", "", " "]),
    st.text(st.characters(min_codepoint=0x20, max_codepoint=0x2FF), max_size=10))
_COORDINATE = st.floats(-1e6, 1e6)


def _checked(path: Path) -> list[ET.Element]:
    root = ET.parse(path).getroot()
    assert root.tag == "additional" and {element.tag for element in root.iter()} <= DISPLAY_TAGS
    pois = list(root)
    for poi in pois:
        assert poi.tag == "poi" and {child.tag for child in poi} <= {"param"}
        params = {param.get("key"): param.get("value") for param in poi}
        assert params["display_only"] == "true" and "operational_change" in params
        assert len(params) == len(list(poi)), "a parameter key twice"
        float(poi.get("x")), float(poi.get("y"))
    assert len({poi.get("id") for poi in pois}) == len(pois)
    return pois


@given(findings=st.lists(st.fixed_dictionaries({
    "reason": _HOSTILE, "role": _HOSTILE, "edge": _HOSTILE, "class": _HOSTILE, "detail": _HOSTILE,
    "x": _COORDINATE, "y": _COORDINATE}), max_size=4), digest=_HOSTILE)
def test_the_boundary_overlay_holds_display_elements_only_whatever_the_findings_say(tmp_path, findings, digest):
    """TESTED: with XML syntax, element look-alikes, quotes and line breaks in every text field the overlay is
    well-formed, holds only ``additional``, ``poi`` and ``param``, marks every marker ``display_only``, has one
    marker per finding with its own id, and gives each text back as it was."""
    path = tmp_path / "boundary.review.add.xml"
    write_boundary_overlay(path, findings, source_sha256=digest)
    pois = _checked(path)
    assert len(pois) == len(findings)
    for poi, finding in zip(pois, findings):
        params = {param.get("key"): param.get("value") for param in poi}
        assert (params["edge"], params["role"], params["reason"], params["detail"], params["source_sha256"]) == (
            finding["edge"], finding["role"], finding["reason"], finding["detail"], digest)
        assert params["operational_change"] == "none"
    assert [item.name for item in tmp_path.iterdir()] == [path.name]


@given(records=st.lists(st.fixed_dictionaries({
    "junction_id": _HOSTILE, "eligibility_status": _HOSTILE, "controller_id": _HOSTILE, "layout_type": _HOSTILE,
    "blockers": st.lists(_HOSTILE, max_size=2), "junction_position": st.fixed_dictionaries({"x": _COORDINATE, "y": _COORDINATE}),
}), max_size=4, unique_by=lambda record: record["junction_id"]), digest=_HOSTILE)
def test_the_signal_review_overlay_holds_display_elements_only(tmp_path, records, digest):
    """TESTED: the same for the NEMA review overlay, one marker per junction."""
    path = tmp_path / "nema.review.add.xml"
    write_nema_overlay(path, records, source_sha256=digest)
    pois = _checked(path)
    assert len(pois) == len(records)
    for poi, record in zip(pois, records):
        params = {param.get("key"): param.get("value") for param in poi}
        assert params["junction_id"] == record["junction_id"] and params["source_sha256"] == digest
        assert params["blockers"] == "; ".join(record["blockers"])


@given(records=st.lists(st.fixed_dictionaries({
    "junction_id": _HOSTILE, "status": st.sampled_from(["pass", "fail", "review_required", "blocked"]),
    "position": st.fixed_dictionaries({"x": _COORDINATE, "y": _COORDINATE}),
    "connection_mode_audit": st.fixed_dictionaries({"structural_failures": st.lists(_HOSTILE, max_size=2),
                                                    "review_findings": st.lists(_HOSTILE, max_size=2)}),
}), max_size=4, unique_by=lambda record: record["junction_id"]), digest=_HOSTILE)
def test_the_connection_review_overlay_marks_exactly_the_junctions_that_did_not_pass(tmp_path, records, digest):
    """TESTED: the same for the connection review overlay; a junction that passed has no marker, every other one
    has exactly one."""
    path = tmp_path / "connection.review.add.xml"
    _write_network_connection_review_overlay(path, records, source_sha256=digest)
    pois = _checked(path)
    marked = [record for record in records if record["status"] != "pass"]
    assert len(pois) == len(marked)
    for poi, record in zip(pois, marked):
        params = {param.get("key"): param.get("value") for param in poi}
        assert params["junction_id"] == record["junction_id"] and params["status"] == record["status"]
        assert params["structural_failures"] == "; ".join(record["connection_mode_audit"]["structural_failures"])


def test_a_control_character_makes_an_overlay_that_cannot_be_read():
    """REFUTED assumption: an overlay is well-formed XML whatever text it is given. A control character that XML
    1.0 forbids (U+0001) is written as it is and the file no longer parses. Every text of an overlay comes from
    a parsed network or from the package, and a parsed network cannot hold such a character."""
    root = ET.Element("additional")
    ET.SubElement(root, "poi", {"id": "a\x01b"})
    with pytest.raises(ET.ParseError):
        ET.fromstring(ET.tostring(root, encoding="unicode"))


# atomic writers -----------------------------------------------------------------------------------------------

_JSON = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False, allow_infinity=False),
              st.text(st.characters(exclude_categories=("Cs",)), max_size=6)),
    lambda inner: st.one_of(st.lists(inner, max_size=3), st.dictionaries(st.text(st.characters(
        exclude_categories=("Cs",)), max_size=4), inner, max_size=3)), max_leaves=10)


@given(payload=_JSON, indent=st.sampled_from([None, 0, 2, 4]), ascii_only=st.booleans(), sort=st.booleans())
def test_json_written_atomically_is_the_bytes_of_json_dumps(tmp_path, payload, indent, ascii_only, sort):
    """TESTED: for every indent, with and without ASCII escaping and sorted keys, the file holds exactly the
    UTF-8 bytes of ``json.dumps`` with the same options, reads back as the payload, and no temporary file is
    left beside it."""
    path = tmp_path / "deep" / "report.json"
    artifact_io.write_json_atomic(path, payload, indent=indent, ensure_ascii=ascii_only, sort_keys=sort)
    expected = json.dumps(payload, indent=indent, ensure_ascii=ascii_only, sort_keys=sort)
    assert path.read_bytes() == expected.encode("utf-8")
    assert json.loads(path.read_text(encoding="utf-8")) == payload
    assert [item.name for item in path.parent.iterdir()] == ["report.json"]


@given(text=st.text(st.characters(exclude_categories=("Cs",)), max_size=40))
def test_text_written_atomically_is_the_text_without_newline_translation(tmp_path, text):
    """TESTED: the file holds exactly the UTF-8 bytes of the text, line ends as given, on every platform."""
    path = tmp_path / "note.txt"
    artifact_io.write_text_atomic(path, text)
    assert path.read_bytes() == text.encode("utf-8")
    assert [item.name for item in tmp_path.iterdir()] == ["note.txt"]


def test_a_write_that_fails_keeps_the_old_file_and_leaves_no_temporary_file(tmp_path):
    """PROVED-EXHAUSTIVE over the four writers x the failure each can have before its file is complete (a value
    JSON cannot hold, a character the encoding cannot hold, an error raised while streaming, a missing source):
    the destination keeps its old bytes and the directory holds nothing else."""
    path = tmp_path / "artifact.bin"
    path.write_bytes(b"old")

    def streaming():
        with artifact_io.atomic_writer(path) as handle:
            handle.write(b"half")
            raise RuntimeError("stop")

    failures = (
        (lambda: artifact_io.write_json_atomic(path, {"a": 1, "b": {1, 2}}), TypeError),
        (lambda: artifact_io.write_json_atomic(path, {"a": object()}, indent=None), TypeError),
        (lambda: artifact_io.write_text_atomic(path, "\ud800"), UnicodeEncodeError),
        (lambda: artifact_io.write_text_atomic(path, "é", encoding="ascii"), UnicodeEncodeError),
        (streaming, RuntimeError),
        (lambda: artifact_io.copy_file_atomic(tmp_path / "missing.bin", path), FileNotFoundError),
    )
    for action, error in failures:
        with pytest.raises(error):
            action()
        assert path.read_bytes() == b"old"
        assert [item.name for item in tmp_path.iterdir()] == ["artifact.bin"]


@given(data=st.binary(max_size=200))
def test_a_copy_has_the_bytes_of_its_source_and_leaves_the_source_alone(tmp_path, data):
    """TESTED: the copy equals the source, the source keeps its bytes, an existing destination is replaced."""
    source, destination = tmp_path / "source.bin", tmp_path / "copy" / "destination.bin"
    source.write_bytes(data)
    artifact_io.copy_file_atomic(source, destination)
    artifact_io.copy_file_atomic(source, destination)
    assert destination.read_bytes() == data == source.read_bytes()
    assert [item.name for item in destination.parent.iterdir()] == ["destination.bin"]


def test_copying_a_file_onto_itself_keeps_it(tmp_path):
    """PROVED-EXHAUSTIVE over the one case: a copy whose destination is its source (the same path, or a
    relative spelling of it) leaves the file with its bytes; the input is not emptied."""
    path = tmp_path / "same.bin"
    path.write_bytes(b"content")
    artifact_io.copy_file_atomic(path, path)
    artifact_io.copy_file_atomic(path, tmp_path / "sub" / ".." / "same.bin")
    assert path.read_bytes() == b"content"
