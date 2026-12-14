"""Property tests of lane-shape restoration, custom-path reanchoring and contour comparison: one property per fixed
bug in core/junction_rebuild, core/junction/junction_boundary_rebuild.py and hamburg_junctions/movements.py."""
from __future__ import annotations

import hashlib
import math
import tempfile
import xml.etree.ElementTree as ET
from copy import deepcopy
from pathlib import Path

import pytest
from hypothesis import assume, example, given, settings, strategies as st

from astra_sumo.core.hamburg.hamburg_junctions.movements import _compare_contour_compilation, _contour_curve_difference
from astra_sumo.core.junction.junction_boundary_rebuild import _coordinate_frame, _signature
from astra_sumo.core.junction_rebuild.geometry import (
    _blend_geometry_anchor_at_endpoint,
    _polyline_length,
    _set_edge_lengths_from_shapes,
    _warp_anchor_shape_to_teacher_endpoint,
    reanchor_spatial_shape,
)
from astra_sumo.core.junction_rebuild.native_path_repair import _end_direction_change, validate_native_path_repair_chain
from astra_sumo.core.osm_access import _permission_set

_COORD = st.integers(-20000, 20000).map(lambda value: value / 100)
_SMALL = st.integers(-200, 200).map(lambda value: value / 100)


@st.composite
def _points(draw, *, min_size=2, max_size=6, dimensions=None):
    """Points on a 1 cm grid; every point is 2D or 3D on its own unless ``dimensions`` fixes it."""
    result = []
    for _ in range(draw(st.integers(min_size, max_size))):
        size = dimensions or draw(st.sampled_from((2, 3)))
        result.append(tuple(draw(_COORD) for _ in range(size)))
    return result


def _text(points) -> str:
    return " ".join(",".join(f"{value:.2f}" for value in point) for point in points)


def _pad(point, size=3):
    return tuple(point) + (0.0,) * (size - len(point))


def _length(points) -> float:
    return sum(math.dist(_pad(left), _pad(right)) for left, right in zip(points, points[1:]))


def _distance_to_polyline(point, points) -> float:
    best = math.inf
    for left, right in zip(points, points[1:]):
        delta = [b - a for a, b in zip(left, right)]
        squared = sum(value * value for value in delta)
        ratio = 0.0 if squared == 0 else max(0.0, min(1.0, sum((p - a) * d for p, a, d in zip(point, left, delta)) / squared))
        best = min(best, math.dist(point, [a + ratio * d for a, d in zip(left, delta)]))
    return best


def _edge(shapes, *, lane_length="1.00", **attributes) -> ET.Element:
    edge = ET.Element("edge", {"id": "e", **attributes})
    for index, points in enumerate(shapes):
        ET.SubElement(edge, "lane", id=f"e_{index}", index=str(index), length=lane_length, shape=_text(points))
    return edge


# --- geometry.py: lane lengths -------------------------------------------------------------------------------------

@given(_points(min_size=0))
def test_polyline_length_is_the_spatial_length_of_mixed_2d_and_3d_points(points):
    """c3f37732: the length of a lane shape counts elevation and reads a missing z as 0, so it equals the 3D sum of
    its segments, and a 2D shape and the same shape with z=0 spelled out have the same length."""
    result = _polyline_length(_text(points))
    if len(points) < 2:
        assert result is None
        return
    assert math.isclose(result, _length(points), rel_tol=1e-12, abs_tol=1e-9)
    flat = [point[:2] for point in points]
    assert _polyline_length(_text(flat)) == _polyline_length(_text([(*point, 0.0) for point in flat]))


@given(_points(), st.integers(0, 5), st.sampled_from(("nan", "inf", "1,2,3,4", "7", "a,b", "1,,2")))
def test_polyline_length_is_unknown_for_a_shape_with_an_unreadable_point(points, position, token):
    """c3f37732: a shape with a non-finite, non-numeric or wrongly sized point has no length (None), never a length
    computed from the readable rest."""
    tokens = _text(points).split()
    tokens.insert(min(position, len(tokens)), token)
    assert _polyline_length(" ".join(tokens)) is None


@given(st.lists(_points(), min_size=1, max_size=4), st.sampled_from(("normal", "internal", "crossing")))
def test_lanes_of_a_normal_road_share_one_length_and_internal_lanes_keep_their_own(shapes, function):
    """c3f37732: after a geometry refresh every lane of a normal road has the same length, the mean of the lane
    shapes; lanes of an internal edge each keep the length of their own shape."""
    edge = _edge(shapes) if function == "normal" else _edge(shapes, function=function)
    loaded = ET.tostring(edge)
    _set_edge_lengths_from_shapes(edge)
    lengths = [float(lane.get("length")) for lane in edge.findall("lane")]
    own = [_length(points) for points in shapes]
    if function == "normal" and sum(own) == 0:
        assert ET.tostring(edge) == loaded  # A road of zero-length shapes has no length to share.
    elif function == "normal":
        assert len(set(lengths)) == 1
        assert abs(lengths[0] - max(0.1, sum(own) / len(own))) <= 0.00501
    else:
        assert all(abs(value - max(0.1, expected)) <= 0.00501 for value, expected in zip(lengths, own))
    again = deepcopy(edge)
    _set_edge_lengths_from_shapes(again)
    assert ET.tostring(again) == ET.tostring(edge)


@given(st.lists(st.tuples(_points(), _points(), st.integers(0, 300)), min_size=1, max_size=4), st.integers(10, 50000))
def test_an_explicit_edge_length_decides_the_lane_lengths_whatever_the_shapes(lanes, length):
    """40047708, 0878011b: a normal road with an explicit length keeps it through a geometry refresh: every lane gets
    that length minus the mean end offset, whichever shapes the lanes carry."""
    offsets = [offset / 100 for _, _, offset in lanes]
    results = []
    for column in (0, 1):
        edge = _edge([row[column] for row in lanes], length=f"{length / 100:.2f}")
        for lane, offset in zip(edge.findall("lane"), offsets):
            if offset:
                lane.set("endOffset", f"{offset:.2f}")
        _set_edge_lengths_from_shapes(edge)
        assert edge.get("length") == f"{length / 100:.2f}"
        results.append([float(lane.get("length")) for lane in edge.findall("lane")])
    expected = max(0.1, length / 100 - sum(offsets) / len(offsets))
    assert results[0] == results[1]
    assert all(abs(value - expected) <= 0.00501 for value in results[0])


@given(st.lists(_points(), min_size=1, max_size=3), st.integers(10, 50000),
       st.sampled_from(("bidi", "negative_offset", "zero_length", "nan_length", "inf_offset", "text_length", "no_lane_length",
                        "bad_shape")))
def test_a_geometry_refresh_changes_nothing_when_the_declared_lengths_cannot_be_trusted(shapes, length, fault):
    """0878011b, 40047708: a road coupled to a bidi partner, or one with a non-positive or non-finite length, a
    negative or non-finite end offset, a lane without a length or a lane without a readable shape, is left exactly
    as loaded."""
    edge = _edge(shapes, length=f"{length / 100:.2f}")
    lane = edge.find("lane")
    if fault == "bidi":
        edge.set("bidi", "partner")
    elif fault == "negative_offset":
        lane.set("endOffset", "-0.50")
    elif fault == "inf_offset":
        lane.set("endOffset", "inf")
    elif fault == "no_lane_length":
        del lane.attrib["length"]
    elif fault == "bad_shape":
        lane.set("shape", "1,2")
    else:
        edge.set("length", {"zero_length": "0", "nan_length": "nan", "text_length": "long"}[fault])
    before = ET.tostring(edge)
    _set_edge_lengths_from_shapes(edge)
    assert ET.tostring(edge) == before


@given(st.lists(_points(), min_size=1, max_size=3), st.integers(10, 50000), st.sampled_from(("{:.1f}", "{:.3f}", "{:.6f}")))
def test_a_lane_length_that_already_has_the_right_value_keeps_its_spelling(shapes, length, spelling):
    """3c5c32dd (explicit length precision, tests/test_normal_lane_construction.py): a lane length that already
    equals the road's explicit length is not rewritten to two decimals."""
    value = round(length / 100, 1)
    edge = _edge(shapes, lane_length=spelling.format(value), length=spelling.format(value))
    before = ET.tostring(edge)
    _set_edge_lengths_from_shapes(edge)
    assert ET.tostring(edge) == before


# --- geometry.py: reanchoring a custom path --------------------------------------------------------------------------

@given(_points(), _points(min_size=2, max_size=2), st.booleans())
def test_a_reanchored_curve_starts_and_ends_exactly_at_the_requested_points(shape, ends, preserve):
    """6756584c: a reanchored custom path of 2D, 3D or mixed points starts and ends exactly at the requested points,
    and every point has the largest dimension of the inputs."""
    result = reanchor_spatial_shape(shape, start=ends[0], end=ends[1], preserve_end_directions=preserve)
    size = max(len(point) for point in [*shape, *ends])
    assert result[0] == _pad(ends[0], size) and result[-1] == _pad(ends[1], size)
    assert all(len(point) == size for point in result)
    if not preserve:
        assert len(result) == len(shape)


@given(_points(), st.tuples(_SMALL, _SMALL, _SMALL), st.booleans())
def test_moving_both_ends_of_a_curve_by_one_vector_translates_the_curve(shape, offset, preserve):
    """6756584c, 2251796f: when both endpoints move by the same vector the reanchored curve is the translated curve:
    its length is unchanged, without end-direction retention every vertex moves by that vector, and with a zero
    vector every sample stays on the source curve."""
    padded = [_pad(point) for point in shape]
    start = tuple(a + b for a, b in zip(padded[0], offset))
    end = tuple(a + b for a, b in zip(padded[-1], offset))
    result = reanchor_spatial_shape(shape, start=start, end=end, preserve_end_directions=preserve)
    assert math.isclose(_length(result), _length(padded), rel_tol=1e-9, abs_tol=1e-6)
    if not preserve:
        for old, new in zip(padded, result):
            assert math.dist(new, tuple(a + b for a, b in zip(old, offset))) <= 1e-9
    for point in result:
        assert _distance_to_polyline(tuple(a - b for a, b in zip(point, offset)), padded) <= 1e-6


@given(_points(), st.tuples(_SMALL, _SMALL, _SMALL), st.tuples(_SMALL, _SMALL, _SMALL))
def test_retained_end_directions_keep_the_first_and_last_segment_direction(shape, first, last):
    """6791bd69: with end-direction retention the first and the last segment of the reanchored curve point where
    the first and last segment of the source curve pointed, whatever the two endpoint corrections are."""
    padded = [_pad(point) for point in shape]
    assume(_length(padded) > 0)
    start = tuple(a + b for a, b in zip(padded[0], first))
    end = tuple(a + b for a, b in zip(padded[-1], last))
    result = reanchor_spatial_shape(padded, start=start, end=end, preserve_end_directions=True)
    assert _end_direction_change(padded, result, start=True) <= 1e-3
    assert _end_direction_change(padded, result, start=False) <= 1e-3


@pytest.mark.xfail(strict=True, reason=(
    'shape (-119.83,0) (0.04,0) (0.04,0) with end correction (0,0.01): the last sample is a '
    'rounded copy of the end vertex and becomes the retained end segment'
))
@example(shape=[(-119.83, 0.0), (0.04, 0.0)], first=(0.0, 0.0), last=(0.0, 0.01), head=1, tail=2)
@given(_points(dimensions=2), st.tuples(_SMALL, _SMALL), st.tuples(_SMALL, _SMALL), st.integers(1, 2), st.integers(1, 2))
def test_a_repeated_end_vertex_does_not_change_the_curve_or_its_retained_end_directions(shape, first, last, head, tail):
    """6791bd69, 2251796f: a source curve that repeats its first or last vertex is reanchored to the same points
    as the curve without the repeats, so the retained end segments are segments of the source and never the
    rounding of a sample that should have been the vertex."""
    assume(_length(shape) > 0)
    start = tuple(a + b for a, b in zip(shape[0], first))
    end = tuple(a + b for a, b in zip(shape[-1], last))
    plain = reanchor_spatial_shape(shape, start=start, end=end, preserve_end_directions=True)
    repeated = reanchor_spatial_shape([shape[0]] * head + shape[1:-1] + [shape[-1]] * tail if len(shape) > 2
                                      else [shape[0]] * head + [shape[-1]] * tail,
                                      start=start, end=end, preserve_end_directions=True)

    def distinct(points):
        return [point for index, point in enumerate(points) if index == 0 or math.dist(point, points[index - 1]) > 1e-9]

    assert len(distinct(repeated)) == len(distinct(plain))
    assert all(math.dist(left, right) <= 1e-9 for left, right in zip(distinct(repeated), distinct(plain)))


@given(_points(), st.tuples(_SMALL, _SMALL, _SMALL), st.tuples(_SMALL, _SMALL, _SMALL))
def test_a_reanchored_curve_is_sampled_densely_and_stays_within_the_corrections_of_its_source(shape, first, last):
    """2251796f: a path with sparse vertices is sampled before the corrections are blended: no segment of the result
    is longer than 0.5 m plus the difference of the two corrections, and every sample lies within the larger
    correction of the source curve."""
    padded = [_pad(point) for point in shape]
    start = tuple(a + b for a, b in zip(padded[0], first))
    end = tuple(a + b for a, b in zip(padded[-1], last))
    result = reanchor_spatial_shape(padded, start=start, end=end, preserve_end_directions=True)
    spread = math.dist(first, last)
    assert all(math.dist(left, right) <= 0.5 + spread + 1e-9 for left, right in zip(result, result[1:]))
    reach = max(math.hypot(*first), math.hypot(*last))
    assert all(_distance_to_polyline(point, padded) <= reach + 1e-9 for point in result)


@given(st.lists(st.tuples(st.sampled_from((0.0, 1.5, math.nan, math.inf)), _COORD), min_size=0, max_size=3), st.booleans())
def test_reanchoring_rejects_short_or_non_finite_curves(shape, preserve):
    """6756584c: a curve of fewer than two points or with a non-finite coordinate is refused with ValueError."""
    assume(len(shape) < 2 or any(not math.isfinite(value) for point in shape for value in point))
    with pytest.raises(ValueError):
        reanchor_spatial_shape(shape, start=(0.0, 0.0), end=(1.0, 1.0), preserve_end_directions=preserve)


# --- geometry.py: blending a source lane into a replayed endpoint --------------------------------------------------------

@given(st.data(), st.sampled_from((2, 3)), st.booleans())
def test_an_exact_cut_of_the_source_shape_is_kept_instead_of_warped(data, dimensions, at_start):
    """56a55cbf: a replayed lane shape that is the source shape cut somewhere on one of its segments is returned
    unchanged, for 2D and 3D shapes and for either end, so the retained vertices do not move."""
    anchor = data.draw(_points(dimensions=dimensions, max_size=7))
    index = data.draw(st.integers(1, len(anchor) - 1))
    left, right = anchor[index - 1], anchor[index]
    assume(left != right)
    eighths = data.draw(st.integers(0, 8))
    cut = right if eighths == 8 else tuple(a + (b - a) * eighths / 8 for a, b in zip(left, right))
    kept = " ".join(",".join(f"{value:.2f}" for value in point) for point in anchor[:index])
    teacher_points = kept.split() + [",".join(repr(value) for value in cut)]
    anchor_text = _text(anchor)
    if at_start:
        anchor_text = " ".join(reversed(anchor_text.split()))
        teacher_points.reverse()
    teacher = " ".join(teacher_points)
    result = _warp_anchor_shape_to_teacher_endpoint(anchor_text, teacher, target_at_start=at_start)
    assert result == (anchor_text if cut == anchor[-1] else teacher)


@given(_points(dimensions=2, max_size=7), _points(dimensions=2, max_size=4), st.booleans(),
       st.lists(st.sampled_from(("0.00", "3.5", "12.125")), min_size=7, max_size=7))
def test_a_warped_source_shape_meets_the_teacher_end_and_keeps_its_remote_part(anchor, teacher, at_start, heights):
    """56a55cbf, c3f37732: blending a source lane into a replayed endpoint keeps the vertex count and every z token,
    puts the blended end on the teacher's end, and leaves every vertex farther from that end than the blend length
    (the remote end included) where it was."""
    assume(_length(anchor) > 0)
    assume(teacher[-1 if at_start else 0] != anchor[-1 if at_start else 0])  # Otherwise it can be an exact cut.
    anchor_text = " ".join(f"{x:.2f},{y:.2f},{z}" for (x, y), z in zip(anchor, heights))
    result = _warp_anchor_shape_to_teacher_endpoint(anchor_text, _text(teacher), target_at_start=at_start)
    target, own = (teacher[0], anchor[0]) if at_start else (teacher[-1], anchor[-1])
    if target == own:
        assert result == anchor_text
        return
    tokens = [token.split(",") for token in result.split()]
    assert [token[2] for token in tokens] == heights[:len(anchor)]
    moved = [(float(token[0]), float(token[1])) for token in tokens]
    assert len(moved) == len(anchor)
    assert moved[0 if at_start else -1] == target
    ordered = anchor if at_start else anchor[::-1]
    stations = [0.0]
    for left, right in zip(ordered, ordered[1:]):
        stations.append(stations[-1] + math.dist(left, right))
    extent = min(stations[-1], max(15.0, 4.0 * math.dist(target, own)))
    for station, old, new in zip(stations, ordered, moved if at_start else moved[::-1]):
        if station >= extent:
            assert new == old
        assert math.dist(new, old) <= math.dist(target, own) + 0.0071


@given(st.lists(st.tuples(_points(dimensions=2), _points(dimensions=2)), min_size=1, max_size=3), st.booleans())
def test_endpoint_blending_leaves_one_length_on_the_road_and_never_changes_the_source_edge(lanes, at_start):
    """c3f37732: after a replayed road end is blended into its source road, the lanes of the road share one length
    that is the mean of the blended shapes, and the source road is not changed."""
    edge, source = _edge([row[0] for row in lanes]), _edge([row[1] for row in lanes])
    before = ET.tostring(source)
    assert _blend_geometry_anchor_at_endpoint(edge, source, target_at_start=at_start)
    assert ET.tostring(source) == before
    lengths = {float(lane.get("length")) for lane in edge.findall("lane")}
    own = [_polyline_length(lane.get("shape")) for lane in edge.findall("lane")]
    assume(sum(own) > 0)
    assert len(lengths) == 1
    assert abs(lengths.pop() - max(0.1, sum(own) / len(own))) <= 0.00501


# --- native_path_repair.py: the saved repair chain ------------------------------------------------------------------------

def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@settings(max_examples=40)
@given(st.lists(st.binary(min_size=1, max_size=8), min_size=2, max_size=4, unique=True), st.booleans(),
       st.sampled_from((None, "status", "returncode", "before_bytes", "before_hash", "patch_bytes", "final_bytes",
                        "final_hash", "output_hash", "extra_option", "other_patch", "no_patch")), st.data())
def test_a_native_repair_chain_passes_only_when_every_hash_and_command_is_the_recorded_one(states, with_patch, fault, data):
    """6791bd69: a saved path-repair chain is accepted when each attempt starts from the previous output, used the
    planned command plus its own connection patch and succeeded; changing any one file, hash, status or command
    token makes the check raise ValueError."""
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        base = ["netconvert", "--sumo-net-file", "in.net.xml", "--output-file", "out.net.xml"]
        command = base + (["--connection-files", "planned.con.xml"] if with_patch else [])
        attempts = []
        for index, content in enumerate(states[:-1]):
            before, patch = folder / f"before-{index}.net.xml", folder / f"patch-{index}.con.xml"
            before.write_bytes(content)
            patch.write_bytes(b"<connections/>" + bytes([index]))
            attempts.append({"status": "pass", "result": {"status": "pass", "returncode": 0},
                             "before": {"path": str(before), "sha256": _sha(content)},
                             "patch": {"path": str(patch), "sha256": _sha(patch.read_bytes())},
                             "command": base + ["--connection-files", str(patch)], "output_sha256": _sha(states[index + 1])})
        final = folder / "final.net.xml"
        final.write_bytes(states[-1])
        record = {"attempts": attempts, "initial_output_sha256": _sha(states[0])}
        final_output = {"path": str(final), "sha256": _sha(states[-1])}
        attempt = attempts[data.draw(st.integers(0, len(attempts) - 1))]
        if fault == "status":
            attempt["status"] = "fail"
        elif fault == "returncode":
            attempt["result"]["returncode"] = 1
        elif fault == "before_bytes":
            Path(attempt["before"]["path"]).write_bytes(b"changed input")
        elif fault == "before_hash":
            attempt["before"]["sha256"] = _sha(b"another input")
        elif fault == "patch_bytes":
            Path(attempt["patch"]["path"]).write_bytes(b"changed patch")
        elif fault == "final_bytes":
            final.write_bytes(b"changed output")
        elif fault == "final_hash":
            final_output["sha256"] = _sha(b"another output")
        elif fault == "output_hash":
            attempt["output_sha256"] = _sha(b"another output")
        elif fault == "extra_option":
            attempt["command"] = attempt["command"] + ["--no-turnarounds", "true"]
        elif fault == "other_patch":
            other = folder / "other.con.xml"
            other.write_bytes(Path(attempt["patch"]["path"]).read_bytes())
            attempt["command"] = base + ["--connection-files", str(other)]
        elif fault == "no_patch":
            attempt["command"] = list(base)
        if fault is None:
            assert validate_native_path_repair_chain(command, record, final_output) is None
            assert validate_native_path_repair_chain(command, {"attempts": []}, {"path": "missing", "sha256": ""}) is None
        else:
            with pytest.raises(ValueError):
                validate_native_path_repair_chain(command, record, final_output)


# --- junction_boundary_rebuild.py: comparing numeric state ----------------------------------------------------------------

_NUMBER_FIELDS = ("x", "y", "z", "speed", "width", "length", "endOffset", "radius", "contPos", "visibility")
_SPELLINGS = ("{:.2f}", "{:.6f}", "{:.3f}", "{!r}", "{:g}")


def _spell(value: float, spelling: str) -> str:
    text = spelling.format(value)
    return "-" + text if value == 0 and spelling == "{:.2f}" else text


@st.composite
def _numeric_elements(draw):
    """One element as (fields, shape, identity) with every number on a 1 cm grid."""
    fields = {name: draw(_COORD) for name in draw(st.lists(st.sampled_from(_NUMBER_FIELDS), unique=True, max_size=5))}
    shape = draw(_points(max_size=4))
    return fields, shape, draw(st.sampled_from(("1", "001", "a_0", "1.0")))


def _numeric_element(fields, shape, identity, spellings) -> ET.Element:
    element = ET.Element("lane", id=identity)
    for name, value in fields.items():
        element.set(name, _spell(value, next(spellings)))
    element.set("shape", " ".join(",".join(_spell(value, next(spellings)) for value in point) for point in shape))
    child = ET.SubElement(element, "param", key="k", value="1.0")
    child.set("width", _spell(3.2, next(spellings)))
    return element


@given(_numeric_elements(), st.lists(st.sampled_from(_SPELLINGS), min_size=40, max_size=40),
       st.lists(st.sampled_from(_SPELLINGS), min_size=40, max_size=40))
def test_the_network_signature_ignores_how_a_number_is_spelled(element, first, second):
    """f384a107: two elements whose numeric attributes and shape coordinates are the same numbers in different
    spellings (trailing zeros, exponent-free short form, negative zero) have the same signature."""
    fields, shape, identity = element
    left = _numeric_element(fields, shape, identity, iter(first))
    right = _numeric_element(fields, shape, identity, iter(second))
    assert _signature(left) == _signature(right)


@given(_numeric_elements(), st.lists(st.sampled_from(_SPELLINGS), min_size=40, max_size=40),
       st.sampled_from(("field", "shape", "identity", "text_attribute", "child")), st.data())
def test_the_network_signature_keeps_every_real_change(element, spellings, change, data):
    """f384a107: numeric comparison does not hide a change: another number in a field or in the shape, another
    spelling of an identity or of a non-numeric attribute, or a changed child gives another signature."""
    fields, shape, identity = element
    left = _numeric_element(fields, shape, identity, iter(spellings))
    right = deepcopy(left)
    if change == "field":
        assume(fields)
        name = data.draw(st.sampled_from(sorted(fields)))
        right.set(name, f"{fields[name] + data.draw(st.sampled_from((0.000001, -0.01, 1.0))):.6f}")
    elif change == "shape":
        tokens = [point.split(",") for point in right.get("shape").split()]
        tokens[data.draw(st.integers(0, len(tokens) - 1))][0] += "1"
        candidate = " ".join(",".join(point) for point in tokens)
        assume([[float(value) for value in point.split(",")] for point in candidate.split()]
               != [[float(value) for value in point.split(",")] for point in left.get("shape").split()])
        right.set("shape", candidate)
    elif change == "identity":
        right.set("id", {"1": "001", "001": "1", "a_0": "a_00", "1.0": "1"}[identity])
    elif change == "text_attribute":
        left.set("type", "1.0")
        right.set("type", "1.00")
    else:
        right.find("param").set("value", "1.00")
    assert _signature(left) != _signature(right)


@given(_COORD, _COORD, st.sampled_from(_SPELLINGS), st.sampled_from(_SPELLINGS), st.sampled_from(_SPELLINGS),
       st.sampled_from(_SPELLINGS), st.sampled_from((0.0, 0.01, -5.0)))
def test_the_coordinate_frame_compares_the_network_offset_as_numbers(x, y, a, b, c, d, shift):
    """a8f6c010: two networks have the same coordinate frame when their netOffset is numerically equal, however it
    is spelled, and another frame when an offset or the projection differs."""
    def net(offset, projection="+proj=utm +zone=32"):
        root = ET.Element("net")
        ET.SubElement(root, "location", netOffset=offset, projParameter=projection)
        return root
    left = _coordinate_frame(net(f"{_spell(x, a)},{_spell(y, b)}"))
    right = _coordinate_frame(net(f"{_spell(x + shift, c)},{_spell(y, d)}"))
    assert (left == right) is (x + shift == x)
    assert left != _coordinate_frame(net(f"{_spell(x, a)},{_spell(y, b)}", "!"))


@given(st.sampled_from(("", "1", "1,2,3", "nan,0", "0,inf", "a,b")))
def test_the_coordinate_frame_rejects_an_offset_that_is_not_two_finite_numbers(offset):
    """a8f6c010: a netOffset that is not exactly two finite numbers is refused with ValueError, as is a network
    without a location."""
    root = ET.Element("net")
    with pytest.raises(ValueError):
        _coordinate_frame(root)
    ET.SubElement(root, "location", netOffset=offset, projParameter="!")
    with pytest.raises(ValueError):
        _coordinate_frame(root)


# --- movements.py: contour compilation comparison -------------------------------------------------------------------------

_CLASSES = sorted(_permission_set({}))


def _declaration(allowed: set, style: str) -> dict:
    """One of the spellings SUMO reads as ``allowed``."""
    if style == "allow" and allowed:
        return {"allow": " ".join(sorted(allowed))}
    if style == "allow_reversed" and allowed:
        return {"allow": " ".join(sorted(allowed, reverse=True))}
    if not allowed:
        return {"disallow": "all"}
    denied = sorted(set(_CLASSES) - allowed)
    return {"disallow": " ".join(denied)} if denied else ({"allow": "all"} if style == "all" else {})


def _contour_net(lane_permissions, connection_permissions, *, shape="0.00,0.00 10.00,0.00", outline="0,0 1,0 1,1") -> ET.Element:
    root = ET.Element("net", version="1.20")
    edge = ET.SubElement(root, "edge", id="in", attrib={"from": "A", "to": "B"})
    ET.SubElement(edge, "lane", id="in_0", index="0", speed="13.89", length="10.00", shape=shape, **lane_permissions)
    ET.SubElement(root, "junction", id="B", type="priority", x="10.00", y="0.00", shape=outline)
    ET.SubElement(root, "junction", id="A", type="dead_end", x="0.00", y="0.00", shape="0,0")
    ET.SubElement(root, "connection", attrib={"from": "in", "to": "in", "fromLane": "0", "toLane": "0"}, **connection_permissions)
    return root


_STYLES = st.sampled_from(("allow", "allow_reversed", "disallow", "all"))


@given(st.sets(st.sampled_from(_CLASSES)), st.sets(st.sampled_from(_CLASSES)), _STYLES, _STYLES, _STYLES, _STYLES)
def test_contour_comparison_accepts_any_spelling_of_the_same_permissions(lane, connection, a, b, c, d):
    """0f159772: a contour compilation that only respells lane and connection permissions (allow list, its
    complement as a disallow list, another order) passes; every reported respelling carries the classes it means."""
    before = _contour_net(_declaration(lane, a), _declaration(connection, b))
    after = _contour_net(_declaration(lane, c), _declaration(connection, d), outline="0,0 2,0 2,2")
    report = _compare_contour_compilation(before, after, ["B"])
    assert report["status"] == "pass"
    assert all(row["status"] == "pass" for row in report["changes"])
    assert {row["kind"] for row in report["changes"]} <= {"equivalent_permission_declarations"}
    assert report["target_shape_changes"][0]["junction_id"] == "B"
    for row in report["changes"]:
        assert row["effective_vehicle_classes"] == sorted(lane if row["id"] == "in_0" else connection)


@given(st.sets(st.sampled_from(_CLASSES)), st.sampled_from(_CLASSES), _STYLES, _STYLES, st.booleans())
def test_contour_comparison_blocks_any_change_of_the_effective_permissions(allowed, toggled, a, b, on_connection):
    """0f159772: a contour compilation that adds or removes one vehicle class on a lane or a connection is blocked,
    however the two declarations are spelled."""
    changed = allowed ^ {toggled}
    fixed = _declaration({"passenger"}, "allow")
    if on_connection:
        before, after = _contour_net(fixed, _declaration(allowed, a)), _contour_net(fixed, _declaration(changed, b))
    else:
        before, after = _contour_net(_declaration(allowed, a), fixed), _contour_net(_declaration(changed, b), fixed)
    report = _compare_contour_compilation(before, after, ["B"])
    assert report["status"] == "blocked"
    assert any(row["kind"] == "attributes_or_children" for row in report["changes"])
    assert report["status"] in {"pass", "blocked"}


@given(_points(dimensions=2, max_size=5), st.lists(st.integers(1, 7), min_size=0, max_size=6), st.integers(0, 40))
def test_contour_curve_comparison_ignores_resampling_and_measures_a_real_shift(points, cuts, shift):
    """0f159772 (same comparison): a directed curve with extra vertices on its own segments is the same curve
    (deviation 0, pass); the same curve moved sideways by more than 0.1 m is blocked and by at most 0.1 m passes."""
    assume(all(left != right for left, right in zip(points, points[1:])))
    dense = [points[0]]
    for index, (left, right) in enumerate(zip(points, points[1:])):
        for eighths in sorted({cut for cut in cuts[index:index + 2]}):
            dense.append(tuple(a + (b - a) * eighths / 8 for a, b in zip(left, right)))
        dense.append(right)
    spell = lambda rows: " ".join(",".join(repr(value) for value in point) for point in rows)  # noqa: E731
    same = _contour_curve_difference(spell(points), spell(dense))
    assert same["status"] == "pass" and same["maximum_arclength_deviation_m"] <= 1e-6
    moved = _contour_curve_difference(spell(points), spell([(x + shift / 100, y) for x, y in dense]))
    assert moved["status"] == ("pass" if shift <= 10 else "blocked")
    assert _contour_curve_difference(spell(points), None)["status"] == "blocked"
    assert _contour_curve_difference(spell(points), spell([(*point, 0.0) for point in points]))["status"] == "blocked"
