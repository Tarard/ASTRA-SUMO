"""Invariants of the comparisons that hold a network edit to its declared scope
(``core/junction/junction_boundary_rebuild._outside_delta``, ``core/network/network_geometry_freeze``).

The rule: a network edit reports every change outside its declared scope. Each test names how its invariant was
settled: PROVED-EXHAUSTIVE (every single-attribute change of one small network), TESTED or REFUTED (pinned).
"""
from __future__ import annotations

import copy
import itertools
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from astra_sumo.core.junction.junction_boundary_rebuild import _outside_delta, _signature
from astra_sumo.core.network.network_geometry_freeze import compare_frozen_geometry, prepare_geometry_frozen_input

# A signalised T-junction ``j`` with approaches from ``a`` and ``c`` and an exit to ``b``, as netconvert writes it.
NETWORK = """<net version="1.20" junctionCornerDetail="5" limitTurnSpeed="5.50">
    <location netOffset="0.00,0.00" convBoundary="0.00,0.00,200.00,100.00" origBoundary="0.00,0.00,200.00,100.00" projParameter="!"/>
    <edge id=":j_0" function="internal">
        <lane id=":j_0_0" index="0" speed="6.51" length="9.03" shape="98.40,4.00 98.75,1.55 99.80,-0.20 101.55,-1.25 104.00,-1.60"/>
    </edge>
    <edge id=":j_1" function="internal">
        <lane id=":j_1_0" index="0" speed="13.89" length="11.20" shape="92.80,-1.60 104.00,-1.60"/>
    </edge>
    <edge id="aj" from="a" to="j" priority="-1">
        <lane id="aj_0" index="0" speed="13.89" length="92.80" shape="0.00,-1.60 92.80,-1.60"/>
    </edge>
    <edge id="cj" from="c" to="j" priority="-1">
        <lane id="cj_0" index="0" speed="13.89" length="96.00" shape="98.40,100.00 98.40,4.00"/>
    </edge>
    <edge id="jb" from="j" to="b" priority="-1">
        <lane id="jb_0" index="0" speed="13.89" length="96.00" shape="104.00,-1.60 200.00,-1.60"/>
    </edge>
    <tlLogic id="j" type="static" programID="0" offset="0">
        <phase duration="42" state="Gr"/>
        <phase duration="3" state="yr"/>
        <phase duration="42" state="rG"/>
        <phase duration="3" state="ry"/>
    </tlLogic>
    <junction id="a" type="dead_end" x="0.00" y="0.00" incLanes="" intLanes="" shape="0.00,0.00 0.00,-3.20"/>
    <junction id="b" type="dead_end" x="200.00" y="0.00" incLanes="jb_0" intLanes="" shape="200.00,-3.20 200.00,0.00"/>
    <junction id="c" type="dead_end" x="100.00" y="100.00" incLanes="" intLanes="" shape="100.00,100.00 96.80,100.00"/>
    <junction id="j" type="traffic_light" x="100.00" y="0.00" incLanes="cj_0 aj_0" intLanes=":j_0_0 :j_1_0" shape="96.80,4.00 100.00,4.00 104.00,0.00 104.00,-3.20 92.80,-3.20 92.80,0.00">
        <request index="0" response="10" foes="10" cont="0"/>
        <request index="1" response="00" foes="01" cont="0"/>
    </junction>
    <connection from="aj" to="jb" fromLane="0" toLane="0" via=":j_1_0" tl="j" linkIndex="1" dir="s" state="O"/>
    <connection from="cj" to="jb" fromLane="0" toLane="0" via=":j_0_0" tl="j" linkIndex="0" dir="l" state="o"/>
    <connection from=":j_0" to="jb" fromLane="0" toLane="0" dir="l" state="M"/>
    <connection from=":j_1" to="jb" fromLane="0" toLane="0" dir="s" state="M"/>
</net>"""
INVENTORIED = {"edge", "lane", "junction", "request", "connection", "tlLogic", "phase"}


def _changed(value: str) -> str:
    """Another value of the same kind: a number moved by one, a shape with one more point, a text with a letter."""
    try:
        return f"{float(value) + 1:.2f}"
    except ValueError:
        pass
    if "," in value and " " not in value:  # one coordinate tuple: an offset or a bound
        first, rest = value.split(",", 1)
        return f"{float(first) + 1:.2f},{rest}"
    return f"{value} 9.00,9.00" if "," in value else f"{value}x"


def _mutations():
    """(index of the element in document order, its tag, its id or its parent's, the attribute) of every
    attribute of the network."""
    source = ET.fromstring(NETWORK)
    parents = {child: parent for parent in source.iter() for child in parent}
    for index, element in enumerate(source.iter()):
        owner = element.get("id") or parents.get(element, element).get("id") or ""
        for attribute in element.attrib:
            yield index, element.tag, owner, attribute


def _mutated(index: int, attribute: str) -> ET.Element:
    candidate = ET.fromstring(NETWORK)
    target = list(candidate.iter())[index]
    target.set(attribute, _changed(target.get(attribute)))
    return candidate


def _outcome(candidate: ET.Element, excluded: set[str]) -> str:
    try:
        return _outside_delta(ET.fromstring(NETWORK), candidate, excluded)["status"]
    except (ValueError, KeyError):
        return "refused"


# the outside state --------------------------------------------------------------------------------------------

def test_a_network_against_itself_has_no_outside_change_for_every_scope():
    """PROVED-EXHAUSTIVE over the 16 sets of the four junctions as scope: a network compared with itself passes
    and every list of changes is empty."""
    source = ET.fromstring(NETWORK)
    for size in range(5):
        for excluded in itertools.combinations("abcj", size):
            found = _outside_delta(source, copy.deepcopy(source), set(excluded))
            assert found["status"] == "pass" and not found["coordinate_frame_changed"]
            assert all(found[key] == [] for key in found if key.startswith("changed_"))
            assert found["location_metadata_changed"] is False


def test_every_change_of_an_edge_lane_junction_connection_or_signal_is_reported_without_a_scope():
    """PROVED-EXHAUSTIVE over every attribute of every edge, lane, junction, right-of-way request, connection,
    signal program and phase of one network (119 single-attribute changes), with an empty scope: each change
    blocks the comparison, or the changed network is refused as inconsistent (a lane index, a connection end or
    an edge id that no longer matches); none passes."""
    outcomes = {}
    for index, tag, owner, attribute in _mutations():
        if tag in INVENTORIED:
            outcomes[(index, tag, owner, attribute)] = _outcome(_mutated(index, attribute), set())
    assert len(outcomes) == 119
    assert set(outcomes.values()) == {"blocked", "refused"}
    refused = {(tag, attribute) for (_index, tag, _owner, attribute), outcome in outcomes.items()
               if outcome == "refused"}
    assert refused == {("edge", "id"), ("lane", "id"), ("connection", "from"), ("connection", "to"),
                       ("connection", "fromLane"), ("connection", "toLane"), ("connection", "via")}


def test_a_change_is_reported_exactly_when_it_lies_outside_the_scope():
    """PROVED-EXHAUSTIVE over the same changes x two scopes (the junction ``j``, the end ``a``): a change of a
    junction of the scope, of its right-of-way requests, of an edge that touches it and of the lanes and
    connections it owns is not reported; every other change of an inventoried element is, and so is every change
    of a signal program, which no scope covers."""
    for excluded, edges_inside in ((["j"], {"aj", "cj", "jb", ":j_0", ":j_1"}), (["a"], {"aj"})):
        for index, tag, owner, attribute in _mutations():
            if tag not in INVENTORIED or attribute in {"id", "from", "to", "fromLane", "toLane", "via"}:
                continue  # a change of identity moves the element itself in or out of the scope
            outcome = _outcome(_mutated(index, attribute), set(excluded))
            if tag in {"tlLogic", "phase"}:
                inside = False
            elif tag in {"junction", "request"}:
                inside = owner in excluded
            elif tag in {"edge", "lane"}:
                inside = (owner if tag == "edge" else owner.rsplit("_", 1)[0]) in edges_inside
            else:
                inside = excluded == ["j"]  # every connection of this network is owned by ``j``
            assert outcome == ("pass" if inside else "blocked"), (excluded, tag, owner, attribute)


def test_an_added_or_removed_element_outside_the_scope_is_reported():
    """PROVED-EXHAUSTIVE over the five kinds of inventoried element: removing one, and adding a copy under a new
    id, blocks the comparison when the scope is empty; a signal program that is named as allowed to change does
    not."""
    source = ET.fromstring(NETWORK)
    for path in ("edge[@id='aj']/lane", "junction[@id='a']", "junction[@id='j']/request", "tlLogic", "tlLogic/phase"):
        candidate = ET.fromstring(NETWORK)
        parent = candidate.find(path.rsplit("/", 1)[0]) if "/" in path else candidate
        parent.remove(candidate.find(path))
        assert _outcome(candidate, set()) in {"blocked", "refused"}, path
    for tag, identity in (("junction", "extra"), ("tlLogic", "extra")):
        candidate = ET.fromstring(NETWORK)
        extra = copy.deepcopy(candidate.find(tag))
        extra.set("id", identity)
        candidate.append(extra)
        assert _outside_delta(source, candidate, set())["status"] == "blocked"
    retimed = ET.fromstring(NETWORK)
    retimed.find("tlLogic/phase").set("duration", "40")
    assert _outside_delta(source, retimed, set())["status"] == "blocked"
    assert _outside_delta(source, retimed, set(), ignored_tls_ids={"j"})["status"] == "pass"


def test_a_number_written_another_way_is_no_change():
    """PROVED-EXHAUSTIVE over the numeric and coordinate attributes of the network: the same number with more
    decimals, a plus sign or an exponent is the same state; so a rewrite at another precision is not reported
    while a change in the last written digit is."""
    source = ET.fromstring(NETWORK)
    rewritten = ET.fromstring(NETWORK)
    for element in rewritten.iter():
        for key in ("x", "y", "speed", "length", "duration", "offset"):
            if key in element.attrib:
                element.set(key, f"+{float(element.get(key)):.5f}")
        if "shape" in element.attrib:
            element.set("shape", " ".join(",".join(f"{float(value):.4f}" for value in point.split(","))
                                          for point in element.get("shape").split()))
    assert _outside_delta(source, rewritten, set())["status"] == "pass"
    lane = ET.Element("lane", {"length": "92.80", "shape": "0.00,-1.60 92.80,-1.60"})
    assert _signature(lane) == _signature(ET.Element("lane", {"length": "9.28e1", "shape": "0,-1.6 92.8,-1.6000"}))
    assert _signature(lane) != _signature(ET.Element("lane", {"length": "92.81", "shape": "0.00,-1.60 92.80,-1.60"}))


def test_what_the_outside_state_does_not_hold_is_not_reported():
    """REFUTED: "the comparison reports every change outside the scope" holds for edges, lanes, junctions,
    connections and signal programs only. With an empty scope these changes pass: the attributes of the ``net``
    element (``version``, ``junctionCornerDetail``, ``limitTurnSpeed``, ``lefthand``), the bounds of the location
    (shown as ``location_metadata_changed``, by design), and whole elements of other kinds (``roundabout``,
    ``type``, ``param``). The edit verification runs further checks beside this one; whether one of them covers
    a removed roundabout declaration was not settled here. Left as it is."""
    source = ET.fromstring(NETWORK)
    for attribute, value in (("version", "1.9"), ("junctionCornerDetail", "0"), ("limitTurnSpeed", "-1"),
                             ("lefthand", "true")):
        candidate = ET.fromstring(NETWORK)
        candidate.set(attribute, value)
        assert _outside_delta(source, candidate, set())["status"] == "pass", attribute
    bounds = ET.fromstring(NETWORK)
    bounds.find("location").set("convBoundary", "0.00,0.00,1.00,1.00")
    found = _outside_delta(source, bounds, set())
    assert found["status"] == "pass" and found["location_metadata_changed"] is True
    for tag, attributes in (("roundabout", {"nodes": "j", "edges": "aj jb"}), ("type", {"id": "highway.x"}),
                            ("param", {"key": "k", "value": "v"})):
        candidate = ET.fromstring(NETWORK)
        ET.SubElement(candidate, tag, attributes)
        assert _outside_delta(source, candidate, set())["status"] == "pass", tag
        assert _outside_delta(candidate, source, set())["status"] == "pass", tag


# frozen geometry ----------------------------------------------------------------------------------------------

def _files(tmp_path: Path, candidate: ET.Element, name: str) -> tuple[Path, Path]:
    source_file, candidate_file = tmp_path / "source.net.xml", tmp_path / f"{name}.net.xml"
    source_file.write_text(NETWORK, encoding="utf-8")
    candidate_file.write_bytes(ET.tostring(candidate))
    return source_file, candidate_file


def test_every_geometric_change_outside_the_scope_is_rejected_and_nothing_else(tmp_path):
    """PROVED-EXHAUSTIVE over every attribute of every element of the network (126 single-attribute changes):
    the frozen-geometry comparison is ``blocked`` exactly for a change of the shape or length of an ordinary
    lane, of the shape or position of a junction, of the ends of an ordinary edge, of an id of one of them, and
    of the offset or projection of the frame; a change of an internal edge, of a speed, a signal, a connection
    or a bound passes this comparison (other checks hold those). The lane width and the shape and spread type
    of an edge are compared too, but this network writes none of them."""
    geometric = {("lane", "shape"), ("lane", "length"), ("lane", "id"), ("junction", "shape"), ("junction", "x"),
                 ("junction", "y"), ("junction", "id"), ("edge", "from"), ("edge", "to"), ("edge", "id"),
                 ("location", "netOffset"), ("location", "projParameter")}
    source_file = tmp_path / "source.net.xml"
    source_file.write_text(NETWORK, encoding="utf-8")
    before = source_file.read_bytes()
    count = 0
    for index, tag, owner, attribute in _mutations():
        count += 1
        candidate_file = tmp_path / "candidate.net.xml"
        candidate_file.write_bytes(ET.tostring(_mutated(index, attribute)))
        found = compare_frozen_geometry(source_file=source_file, candidate_file=candidate_file)
        internal = owner.startswith(":")
        expected = "blocked" if (tag, attribute) in geometric and not internal else "pass"
        assert found["status"] == expected, (tag, owner, attribute)
    assert count == 126 and source_file.read_bytes() == before


def test_a_geometric_change_inside_the_scope_passes_unless_it_moves_a_fixed_end(tmp_path):
    """PROVED-EXHAUSTIVE over the three ordinary edges x the two ends of their lane shape: with the edge in the
    scope and its junctions outside, moving the lane end at a fixed junction is rejected as
    ``fixed_boundary_endpoint_changed``; with that junction in the scope too it passes; an inner point may move
    in both cases."""
    for edge_id, end in itertools.product(("aj", "cj", "jb"), (0, -1)):
        candidate = ET.fromstring(NETWORK)
        edge = candidate.find(f"edge[@id='{edge_id}']")
        lane = edge.find("lane")
        points = lane.get("shape").split()
        points[end] = "55.00,55.00"
        lane.set("shape", " ".join(points))
        source_file, candidate_file = _files(tmp_path, candidate, f"{edge_id}{end}")
        fixed = compare_frozen_geometry(source_file=source_file, candidate_file=candidate_file,
                                        mutable_edge_ids=frozenset({edge_id}))
        assert fixed["status"] == "blocked"
        assert {row["reason"] for row in fixed["fixed_boundary_failures"]} == {"fixed_boundary_endpoint_changed"}
        free = compare_frozen_geometry(source_file=source_file, candidate_file=candidate_file,
                                       mutable_edge_ids=frozenset({edge_id}),
                                       mutable_junction_ids=frozenset({edge.get("from"), edge.get("to")}))
        assert free["status"] == "pass"
        inner = ET.fromstring(NETWORK)
        inner_lane = inner.find(f"edge[@id='{edge_id}']/lane")
        first, last = inner_lane.get("shape").split()
        inner_lane.set("shape", f"{first} 50.00,50.00 {last}")
        source_file, inner_file = _files(tmp_path, inner, f"{edge_id}{end}inner")
        assert compare_frozen_geometry(source_file=source_file, candidate_file=inner_file,
                                       mutable_edge_ids=frozenset({edge_id}))["status"] == "pass"


def test_a_network_with_a_lane_without_length_differs_from_itself(tmp_path):
    """REFUTED assumption: a network compared with itself passes. A lane without a ``length`` is read as NaN,
    which is unequal to itself, so the comparison of a file with its own copy is ``blocked``. netconvert writes a
    length on every lane."""
    bare = ET.fromstring(NETWORK)
    del bare.find("edge[@id='aj']/lane").attrib["length"]
    path, copy_path = tmp_path / "bare.net.xml", tmp_path / "copy.net.xml"
    path.write_bytes(ET.tostring(bare))
    copy_path.write_bytes(path.read_bytes())
    found = compare_frozen_geometry(source_file=path, candidate_file=copy_path)
    assert found["status"] == "blocked" and found["outside_scope_geometry"]["lanes"]["changed"] == ["aj_0"]
    whole, same = _files(tmp_path, ET.fromstring(NETWORK), "same")
    assert compare_frozen_geometry(source_file=whole, candidate_file=same)["status"] == "pass"


def test_freezing_geometry_writes_a_new_file_and_leaves_the_source(tmp_path):
    """PROVED-EXHAUSTIVE over every pair of scope sets drawn from the three edges and four junctions that are
    empty or one element (20 pairs): the frozen input is a new file, the source keeps its bytes, exactly the
    lanes of the edges outside the scope and the junctions outside it carry ``customShape``, an existing target
    or the source itself is refused, and an unknown id in the scope is refused."""
    source_file = tmp_path / "source.net.xml"
    source_file.write_text(NETWORK, encoding="utf-8")
    before = source_file.read_bytes()
    edges, junctions = ("aj", "cj", "jb"), ("a", "b", "c", "j")
    for number, (edge, junction) in enumerate(itertools.product((None, *edges), (None, *junctions))):
        target = tmp_path / f"frozen{number}.net.xml"
        mutable_edges = frozenset(filter(None, [edge]))
        mutable_junctions = frozenset(filter(None, [junction]))
        report = prepare_geometry_frozen_input(source_file=source_file, output_file=target,
                                               mutable_edge_ids=mutable_edges, mutable_junction_ids=mutable_junctions)
        assert report["status"] == "pass" and source_file.read_bytes() == before
        frozen = ET.parse(target).getroot()
        marked = {lane.get("id") for lane in frozen.iter("lane") if lane.get("customShape") == "true"}
        assert marked == {f"{name}_0" for name in edges if name not in mutable_edges}
        assert {row.get("id") for row in frozen.findall("junction") if row.get("customShape") == "true"} \
            == set(junctions) - mutable_junctions
        with pytest.raises(ValueError):
            prepare_geometry_frozen_input(source_file=source_file, output_file=target)
    for target in (source_file, tmp_path / "x" / ".." / "source.net.xml"):
        with pytest.raises(ValueError):
            prepare_geometry_frozen_input(source_file=source_file, output_file=target)
    with pytest.raises(ValueError):
        prepare_geometry_frozen_input(source_file=source_file, output_file=tmp_path / "new.net.xml",
                                      mutable_edge_ids=frozenset({"gone"}))
    assert source_file.read_bytes() == before and not (tmp_path / "new.net.xml").exists()
