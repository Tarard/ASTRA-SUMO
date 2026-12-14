"""Property tests for fixed bugs in the geometry freeze and its comparison behind `astra network verify-edit`.

Each test names the commit that fixed the bug and states the general rule the bug broke. Every example writes
its own small network files; none starts netconvert or SUMO.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

from hypothesis import given, settings, strategies as st

from astra_sumo.core.network.network_geometry_freeze import (
    _freeze_geometry_hints, _lane_count_automatic_pedestrian_nodes, _lane_count_mutable_geometry_edges,
    _overlap_connector_scope, compare_frozen_geometry, prepare_geometry_frozen_input)
from astra_sumo.core.osm_access import _permission_set

coordinate = st.integers(-200000, 200000).map(lambda value: value / 100)


def _text(points, pattern="{:.2f}"):
    return " ".join(",".join(pattern.format(number) for number in point) for point in points)


@st.composite
def networks(draw, spatial=None):
    """A chain of roads n0 -> n1 -> ... with lane shapes, junction contours and a coordinate frame."""
    count = draw(st.integers(1, 3))
    spatial = draw(st.booleans()) if spatial is None else spatial
    root = ET.Element("net", {"version": "1.20"})
    ET.SubElement(root, "location", {"netOffset": "100.00,-50.00", "projParameter": "!"})
    ET.SubElement(root, "type", {"id": "t", "sidewalkWidth": "2.00"})
    for index in range(count):
        edge = ET.SubElement(root, "edge", {"id": f"e{index}", "from": f"n{index}", "to": f"n{index + 1}"})
        for lane in range(draw(st.integers(1, 2))):
            points = draw(st.lists(st.tuples(coordinate, coordinate, coordinate) if spatial else
                                   st.tuples(coordinate, coordinate), min_size=2, max_size=4, unique_by=lambda p: p[:2]))
            ET.SubElement(edge, "lane", {"id": f"e{index}_{lane}", "index": str(lane), "shape": _text(points),
                                         "length": f"{draw(st.integers(100, 90000)) / 100:.2f}", "width": "3.20",
                                         "allow": draw(st.sampled_from(["passenger", "pedestrian", "bicycle bus"]))})
    internal = ET.SubElement(root, "edge", {"id": ":n1_0", "function": "internal"})
    ET.SubElement(internal, "lane", {"id": ":n1_0_0", "index": "0", "shape": "0.00,0.00 1.00,1.00", "length": "1.41"})
    for index in range(count + 1):
        x, y = draw(coordinate), draw(coordinate)
        ET.SubElement(root, "junction", {"id": f"n{index}", "type": "priority", "x": f"{x:.2f}", "y": f"{y:.2f}",
                                         "shape": _text([(x, y), (x + 5, y), (x, y + 5)])})
    ET.SubElement(root, "junction", {"id": ":n1_0_0", "type": "internal", "x": "0.00", "y": "0.00"})
    return root


def _respelled(root, pattern):
    """The same network with every coordinate and length written in another number format."""
    copy = deepcopy(root)
    for element in copy.iter():
        if element.get("shape"):
            points = [[float(number) for number in token.split(",")] for token in element.get("shape").split()]
            element.set("shape", _text(points, pattern))
        for key in ("length", "width"):
            if element.get(key):
                element.set(key, pattern.format(float(element.get(key))))
    copy.find("location").set("netOffset", "100,-50")
    return copy


def _compare(source_root, candidate_root, **scope):
    with tempfile.TemporaryDirectory() as folder:
        source, candidate = Path(folder) / "source.net.xml", Path(folder) / "candidate.net.xml"
        source.write_bytes(ET.tostring(source_root))
        candidate.write_bytes(ET.tostring(candidate_root))
        saved = source.read_bytes(), candidate.read_bytes()
        report = compare_frozen_geometry(source_file=source, candidate_file=candidate, **scope)
        assert (source.read_bytes(), candidate.read_bytes()) == saved
    return report


def _external_lanes(root):
    return [(edge, lane) for edge in root.findall("edge") if not edge.get("function") for lane in edge.findall("lane")]


@settings(max_examples=50)
@given(root=networks(), pattern=st.sampled_from(["{:.3f}", "{:.6f}", "{!r}", "{:.2e}".replace("2e", "12e")]), data=st.data(),
       shift=st.integers(2, 5000).map(lambda value: value / 100))
def test_geometry_comparison_ignores_number_format_and_reports_every_outside_change(root, pattern, data, shift):
    """fa1f556d, 61e27237, f2e88f93, 1afcd37c: geometry is compared as numbers, and scope is exact.

    A candidate that only writes its numbers differently passes with every measure at zero. A lane vertex
    moved outside the declared scope blocks and names that lane; the same move on a mutable road between
    mutable junctions passes; on a mutable road with a fixed end it is a boundary failure. No file changes.
    """
    same = _compare(root, _respelled(root, pattern))
    assert same["status"] == "pass" and same["coordinate_frame_preserved"]
    assert same["ordinary_lane_attribute_changes"] == {"shape": 0, "length": 0, "width": 0}
    assert {same[key] for key in same if key.startswith("max_")} == {0.0}
    assert same["outside_lane_count_moved_over_0_01_m"] == 0
    candidate = _respelled(root, pattern)
    edge, lane = data.draw(st.sampled_from(_external_lanes(candidate)))
    end = data.draw(st.sampled_from([0, -1]))
    tokens = lane.get("shape").split()
    numbers = [float(number) for number in tokens[end].split(",")]
    numbers[0] += shift
    tokens[end] = ",".join(repr(number) for number in numbers)
    lane.set("shape", " ".join(tokens))
    moved = _compare(root, candidate)
    assert moved["status"] == "blocked"
    assert moved["outside_scope_geometry"]["lanes"] == {"missing": [], "added": [], "changed": [lane.get("id")]}
    assert moved["outside_lane_count_with_shape_changes"] == 1
    assert abs(moved["max_lane_endpoint_offset_xy_m"] - shift) < 1e-6
    assert abs(moved["max_lane_endpoint_offset_xyz_m"] - shift) < 1e-6
    ends = frozenset({edge.get("from"), edge.get("to")})
    inside = _compare(root, candidate, mutable_edge_ids=frozenset({edge.get("id")}), mutable_junction_ids=ends)
    assert inside["status"] == "pass" and inside["max_lane_endpoint_offset_xy_m"] in (0.0, None)
    fixed = _compare(root, candidate, mutable_edge_ids=frozenset({edge.get("id")}))
    assert fixed["status"] == "blocked"
    assert {"edge_id": edge.get("id"), "lane_id": lane.get("id"), "end": "from" if end == 0 else "to",
            "reason": "fixed_boundary_endpoint_changed"} in fixed["fixed_boundary_failures"]
    frame = _respelled(root, pattern)
    frame.find("location").set("netOffset", "100.00,-50.01")
    shifted = _compare(root, frame)
    assert shifted["status"] == "blocked" and not shifted["coordinate_frame_preserved"]
    assert shifted["outside_lane_count_moved_over_0_01_m"] is None


@settings(max_examples=50)
@given(root=networks(spatial=True), lift=st.integers(2, 5000).map(lambda value: value / 100), data=st.data())
def test_a_vertical_move_is_measured_in_space_and_not_hidden_by_plan_measures(root, lift, data):
    """28cff34d, fa1f556d: a lane moved only in height has zero planar measures and its lift as spatial measure.

    The comparison blocks, counts the shape change, and reports the lift as the spatial endpoint offset while
    the planar offset, the planar displacement and both length changes stay zero.
    """
    candidate = deepcopy(root)
    edge, lane = data.draw(st.sampled_from(_external_lanes(candidate)))
    points = [[float(number) for number in token.split(",")] for token in lane.get("shape").split()]
    lane.set("shape", _text([(x, y, z + lift) for x, y, z in points], "{!r}"))
    report = _compare(root, candidate)
    assert report["status"] == "blocked"
    assert report["outside_scope_geometry"]["lanes"]["changed"] == [lane.get("id")]
    assert report["max_lane_endpoint_offset_xy_m"] == 0.0
    assert report["max_outside_lane_shape_displacement_xy_m"] == 0.0
    assert report["outside_lane_count_moved_over_0_01_m"] == 0
    assert abs(report["max_lane_endpoint_offset_xyz_m"] - lift) < 1e-6
    assert report["max_geometric_lane_length_change_xy_m"] == 0.0
    assert report["max_geometric_lane_length_change_xyz_m"] < 1e-6


@settings(max_examples=50)
@given(root=networks(), data=st.data())
def test_mixed_zero_height_vertices_are_measured_without_error(root, data):
    """fa1f556d: a 3D shape whose zero heights are omitted on single vertices is measured like its full spelling.

    Planar and spatial measures between a shape and the same shape with explicit zero heights on some vertices
    are zero, and no measure raises.
    """
    candidate = deepcopy(root)
    edge, lane = data.draw(st.sampled_from(_external_lanes(candidate)))
    tokens = lane.get("shape").split()
    if len(tokens[0].split(",")) == 3:
        return
    explicit = data.draw(st.lists(st.booleans(), min_size=len(tokens), max_size=len(tokens)).filter(any))
    lane.set("shape", " ".join(token + ",0.00" if flag else token for token, flag in zip(tokens, explicit)))
    for first, second in ((root, candidate), (candidate, root), (candidate, candidate)):
        report = _compare(first, second)
        assert {report[key] for key in report if key.startswith("max_")} == {0.0}
        assert report["outside_lane_count_moved_over_0_01_m"] == 0


@settings(max_examples=40)
@given(root=networks(), data=st.data())
def test_geometry_freeze_writes_a_new_input_and_pins_exactly_the_outside(root, data):
    """61e27237, 1afcd37c: the geometry freeze marks what must not move and never touches its source.

    The source keeps its bytes and an existing output is never overwritten. Every lane outside the mutable
    roads and every contour outside the mutable junctions is pinned; lanes of mutable roads are not. No shape,
    length or width value changes, so the frozen input compares equal to its source. Applying the hints to
    the frozen input again changes nothing. An unknown scope id is rejected before anything is written.
    """
    edges = [edge.get("id") for edge in root.findall("edge") if not edge.get("function")]
    nodes = [node.get("id") for node in root.findall("junction") if node.get("type") != "internal"]
    mutable_edges = frozenset(data.draw(st.sets(st.sampled_from(edges))))
    mutable_nodes = frozenset(data.draw(st.sets(st.sampled_from(nodes))))
    with tempfile.TemporaryDirectory() as folder:
        source, output = Path(folder) / "source.net.xml", Path(folder) / "frozen" / "input.net.xml"
        source.write_bytes(ET.tostring(root))
        saved = source.read_bytes()
        for unknown in ({"mutable_edge_ids": frozenset({"missing"})}, {"mutable_junction_ids": frozenset({":n1_0_0"})}):
            try:
                prepare_geometry_frozen_input(source_file=source, output_file=output, **unknown)
            except ValueError:
                assert not output.exists()
            else:
                raise AssertionError("accepted an unknown scope id")
        report = prepare_geometry_frozen_input(source_file=source, output_file=output, mutable_edge_ids=mutable_edges,
                                               mutable_junction_ids=mutable_nodes)
        assert source.read_bytes() == saved and report["status"] == "pass"
        written = output.read_bytes()
        for target in (output, source):
            try:
                prepare_geometry_frozen_input(source_file=source, output_file=target)
            except ValueError:
                assert source.read_bytes() == saved and output.read_bytes() == written
            else:
                raise AssertionError("overwrote an existing file")
        frozen = ET.fromstring(written)
        unchanged = compare_frozen_geometry(source_file=source, candidate_file=output)
    assert unchanged["status"] == "pass"
    outside = sorted(lane.get("id") for edge, lane in _external_lanes(frozen) if edge.get("id") not in mutable_edges)
    assert report["frozen_lane_ids"] == outside
    assert report["frozen_junction_ids"] == sorted(set(nodes) - mutable_nodes)
    for (edge, lane), (_, original) in zip(_external_lanes(frozen), _external_lanes(root)):
        assert (lane.get("customShape") == "true") == (edge.get("id") not in mutable_edges)
        assert {key: value for key, value in lane.attrib.items() if key != "customShape"} == original.attrib
    assert frozen.find("edge[@function='internal']/lane").get("customShape") is None
    assert all(node.get("customShape") == ("true" if node.get("id") in set(nodes) - mutable_nodes else None)
               for node in frozen.findall("junction"))
    assert not any(key in row.attrib for row in frozen.findall("type") for key in ("sidewalkWidth", "bikeLaneWidth"))
    again = deepcopy(frozen)
    second = _freeze_geometry_hints(again, mutable_edges, mutable_nodes)
    assert ET.tostring(again) == ET.tostring(frozen)
    assert second["frozen_lane_ids"] == report["frozen_lane_ids"] and not second["pinned_operational_length_edge_ids"]


@given(root=networks(), data=st.data())
def test_lane_count_geometry_scope_opens_only_automatic_pedestrian_junctions(root, data):
    """0e9f307c, a040db98: a lane-count edit may reshape only automatic contours that carry pedestrians.

    The automatic pedestrian junctions are the non-custom junctions at a road with a pedestrian lane, however
    that lane spells its permissions. A custom contour is never one. The mutable roads are the edited road plus
    context roads at such a junction inside the edit scope, and grow only when the scope grows.
    """
    custom = data.draw(st.sets(st.sampled_from([node.get("id") for node in root.findall("junction")])))
    for node in root.findall("junction"):
        if node.get("id") in custom:
            node.set("customShape", "true")
    automatic = _lane_count_automatic_pedestrian_nodes(root)
    expected = set()
    for edge, lane in _external_lanes(root):
        if "pedestrian" in lane.get("allow").split():
            expected |= {edge.get("from"), edge.get("to")}
    assert automatic == expected - custom
    respelled = deepcopy(root)
    for lane in respelled.iter("lane"):
        if lane.get("allow"):
            denied = sorted(_permission_set({}) - _permission_set({"allow": lane.attrib.pop("allow")}))
            lane.set("disallow", " ".join(denied))
    assert _lane_count_automatic_pedestrian_nodes(respelled) == automatic
    edges = [edge.get("id") for edge in root.findall("edge") if not edge.get("function")]
    nodes = [node.get("id") for node in root.findall("junction")]
    target = data.draw(st.sampled_from(edges))
    context = data.draw(st.sets(st.sampled_from(edges)))
    small = data.draw(st.sets(st.sampled_from(nodes)))
    large = small | data.draw(st.sets(st.sampled_from(nodes)))
    narrow = _lane_count_mutable_geometry_edges(root, target, small, context)
    wide = _lane_count_mutable_geometry_edges(root, target, large, context)
    assert {target} <= narrow <= wide <= {target} | context
    ends = {edge.get("id"): {edge.get("from"), edge.get("to")} for edge in root.findall("edge")}
    assert all(ends[edge] & automatic & large for edge in wide - {target})
    assert all(edge in wide for edge in context if ends[edge] & automatic & large)


@st.composite
def junction_rows(draw):
    """Junction squares in a row, 10 m apart; a big square covers the whole road to each neighbor."""
    count = draw(st.integers(2, 5))
    root = ET.Element("net")
    big = draw(st.lists(st.booleans(), min_size=count, max_size=count))
    height = draw(st.lists(st.sampled_from(["0", "0", "4.5"]), min_size=count, max_size=count))
    for index in range(count):
        half, x = (12 if big[index] else 3), 10 * index
        ET.SubElement(root, "junction", {"id": f"j{index}", "type": "priority", "z": height[index], "shape": _text(
            [(x - half, -half), (x + half, -half), (x + half, half), (x - half, half)])})
    linked = set()
    for index in range(count - 1):
        kind = draw(st.sampled_from(["flat", "flat", "ramp", "detour", "none"]))
        if kind == "none":
            continue
        edge = ET.SubElement(root, "edge", {"id": f"c{index}", "from": f"j{index}", "to": f"j{index + 1}"})
        z = float(height[index])
        points = {"flat": [(10 * index, 0, z), (10 * index + 10, 0, z)],
                  "ramp": [(10 * index, 0, z), (10 * index + 10, 0, z + 1)],
                  "detour": [(10 * index, 0, z), (10 * index + 5, 40, z), (10 * index + 10, 0, z)]}[kind]
        ET.SubElement(edge, "lane", {"id": f"c{index}_0", "index": "0", "shape": _text(points)})
        if kind == "flat" and big[index] and big[index + 1] and height[index] == height[index + 1]:
            linked.add(index)
    return root, count, linked


@given(case=junction_rows(), data=st.data())
def test_overlap_connector_scope_is_the_closure_over_contained_flat_roads(case, data):
    """3f828cf5: a lane-count scope grows across exactly the flat roads that lie inside both end junctions.

    The scope is the closure of its start nodes over such roads: it contains its start, it is stable when
    applied again, and it grows with its start. A sloped road, a road that leaves a junction surface, and a
    road between junctions at different heights never extend it.
    """
    root, count, linked = case
    start = data.draw(st.sets(st.sampled_from([f"j{index}" for index in range(count)])))
    nodes, connectors = _overlap_connector_scope(root, start)
    expected = {int(name[1:]) for name in start}
    while True:
        grown = expected | {index + step for index in linked for step in (0, 1) if {index, index + 1} & expected}
        if grown == expected:
            break
        expected = grown
    assert nodes == {f"j{index}" for index in expected}
    assert connectors == {f"c{index}" for index in linked if {index, index + 1} <= expected}
    assert _overlap_connector_scope(root, nodes) == (nodes, connectors)
    more = start | data.draw(st.sets(st.sampled_from([f"j{index}" for index in range(count)])))
    wider_nodes, wider_connectors = _overlap_connector_scope(root, more)
    assert nodes <= wider_nodes and connectors <= wider_connectors
