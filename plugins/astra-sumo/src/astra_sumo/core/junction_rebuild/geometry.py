"""Transform junction and approach geometry without selecting repair policy."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from .network import _split


def reanchor_spatial_shape(shape, *, start, end, preserve_end_directions=False):
    """Blend endpoint corrections through a spatial curve, including elevation."""
    values = [tuple(map(float, point)) for point in shape]
    start, end = tuple(map(float, start)), tuple(map(float, end))
    if len(values) < 2 or any(len(point) not in (2, 3) or not all(map(math.isfinite, point))
                              for point in [*values, start, end]):
        raise ValueError("A curve requires two finite spatial points and finite endpoints.")
    dimensions = max(map(len, [*values, start, end]))
    values = [point + (0.0,) * (dimensions - len(point)) for point in values]
    start, end = start + (0.0,) * (dimensions - len(start)), end + (0.0,) * (dimensions - len(end))
    if preserve_end_directions:
        sampled = [values[0]]
        for left, right in zip(values, values[1:]):
            parts = max(1, math.ceil(math.dist(left, right) / 0.5))
            sampled.extend(tuple(a + (b - a) * step / parts for a, b in zip(left, right))
                           for step in range(1, parts))
            # The vertex itself: a rounded copy before a repeated end vertex would become the retained end segment.
            sampled.append(right)
        values = sampled
        # Extra samples retain sparse source vertices while leaving an end segment on each side.
        for _ in range(2):
            stations = [0.0]
            for left, right in zip(values, values[1:]):
                stations.append(stations[-1] + math.dist(left, right))
            total = stations[-1]
            if total == 0 or next(value for value in stations if value > 0) < next(value for value in reversed(stations) if value < total):
                break
            sampled = [values[0]]
            for left, right in zip(values, values[1:]):
                sampled.extend((tuple((a + b) / 2 for a, b in zip(left, right)), right))
            values = sampled
    cumulative = [0.0]
    for left, right in zip(values, values[1:]):
        cumulative.append(cumulative[-1] + math.dist(left, right))
    corrections = [tuple(target[i] - old[i] for i in range(dimensions))
                   for target, old in ((start, values[0]), (end, values[-1]))]
    result = []
    lower, upper = 0.0, cumulative[-1]
    if preserve_end_directions and upper > 0:
        lower = next(value for value in cumulative if value > 0)
        upper = next(value for value in reversed(cumulative) if value < cumulative[-1])
    for point, station in zip(values, cumulative):
        ratio = (max(0.0, min(1.0, (station - lower) / (upper - lower))) if upper > lower else 0.0)
        if preserve_end_directions:
            ratio = ratio * ratio * (3 - 2 * ratio)
        result.append(tuple(point[i] + corrections[0][i] * (1 - ratio) + corrections[1][i] * ratio
                            for i in range(dimensions)))
    result[0], result[-1] = start, end
    return result


def _format_xy(value: float) -> str:
    return f"{value:.2f}"


def _shape_endpoints(shape: str) -> tuple[tuple[float, float], tuple[float, float]] | None:
    points = _split(shape)
    if not points:
        return None
    try:
        first_x, first_y = points[0].split(",")[:2]
        last_x, last_y = points[-1].split(",")[:2]
        return (float(first_x), float(first_y)), (float(last_x), float(last_y))
    except ValueError:
        return None


def _shape_points(shape: str) -> list[tuple[float, float]]:
    points = []
    for point in _split(shape):
        try:
            x, y = point.split(",")[:2]
            points.append((float(x), float(y)))
        except ValueError:
            continue
    return points


def _edge_geometry_matches_current_junctions(
    root: ET.Element,
    edge: ET.Element,
    existing_edge: ET.Element,
    max_endpoint_delta: float,
) -> bool:
    edge_endpoints = _shape_endpoints(_primary_edge_shape(edge))
    existing_endpoints = _shape_endpoints(_primary_edge_shape(existing_edge))
    from_xy = _junction_xy(root, edge.attrib.get("from", ""))
    to_xy = _junction_xy(root, edge.attrib.get("to", ""))
    if edge_endpoints is None or existing_endpoints is None or from_xy is None or to_xy is None:
        return False
    matches_replay = all(
        ((actual[0] - expected[0]) ** 2 + (actual[1] - expected[1]) ** 2) ** 0.5 <= max_endpoint_delta
        for actual, expected in zip(existing_endpoints, edge_endpoints)
    )
    matches_current_endpoints = all(
        ((actual[0] - expected[0]) ** 2 + (actual[1] - expected[1]) ** 2) ** 0.5 <= max_endpoint_delta
        for actual, expected in zip(existing_endpoints, (from_xy, to_xy))
    )
    return matches_replay and matches_current_endpoints


def _warp_anchor_shape_to_teacher_endpoint(
    anchor_shape: str,
    teacher_shape: str,
    *,
    target_at_start: bool,
) -> str:
    anchor_tokens = _split(anchor_shape)
    teacher_points = _shape_points(teacher_shape)
    parsed: list[tuple[float, float, list[str]]] = []
    for token in anchor_tokens:
        coords = token.split(",")
        if len(coords) < 2:
            return ""
        try:
            parsed.append((float(coords[0]), float(coords[1]), coords[2:]))
        except ValueError:
            return ""
    if not parsed or not teacher_points:
        return ""

    # A split can already be an exact source cut. Warping it would move retained vertices.
    try:
        source = [(x, y, *map(float, extra)) for x, y, extra in parsed]
        cut = [tuple(map(float, token.split(","))) for token in _split(teacher_shape)]
    except ValueError:
        return ""
    if all(len(point) in (2, 3) for point in [*source, *cut]):
        source = [point + (0.0,) * (3 - len(point)) for point in source]
        cut = [point + (0.0,) * (3 - len(point)) for point in cut]
        if target_at_start:
            source.reverse()
            cut.reverse()
        if source[-1] == cut[-1]:
            return anchor_shape
        if 2 <= len(cut) <= len(source) and cut[:-1] == source[:len(cut) - 1]:
            a, b = source[len(cut) - 2:len(cut)]
            delta = tuple(y - x for x, y in zip(a, b))
            squared_length = sum(value * value for value in delta)
            if squared_length > 0:
                ratio = sum((value - start) * direction for value, start, direction in zip(cut[-1], a, delta)) / squared_length
                closest = tuple(start + ratio * direction for start, direction in zip(a, delta))
                if 0 <= ratio <= 1 and math.dist(cut[-1], closest) <= 1e-6:
                    return teacher_shape

    desired_x, desired_y = teacher_points[0 if target_at_start else -1]
    anchor_x, anchor_y, _ = parsed[0 if target_at_start else -1]
    delta_x = desired_x - anchor_x
    delta_y = desired_y - anchor_y
    displacement = math.hypot(delta_x, delta_y)
    cumulative = [0.0]
    for (left_x, left_y, _), (right_x, right_y, _) in zip(
        parsed,
        parsed[1:],
    ):
        cumulative.append(
            cumulative[-1] + math.hypot(right_x - left_x, right_y - left_y)
        )
    total = cumulative[-1]
    if total <= 1e-9:
        weights = [1.0 for _ in parsed]
    else:
        # The teacher owns the local conflict core, not the complete OSM
        # approach.  A full-edge linear warp can drag a lane across a nearby
        # junction.  Taper the correction inside a bounded local splice and
        # preserve the remote public-road geometry exactly.
        blend_extent = min(total, max(15.0, displacement * 4.0))
        distances_from_target = (
            cumulative
            if target_at_start
            else [total - distance for distance in cumulative]
        )
        weights = []
        for distance in distances_from_target:
            linear_weight = max(0.0, 1.0 - distance / blend_extent)
            weights.append(linear_weight * linear_weight * (3.0 - 2.0 * linear_weight))

    output = []
    for (x, y, extra), weight in zip(parsed, weights):
        coords = [
            _format_xy(x + delta_x * weight),
            _format_xy(y + delta_y * weight),
            *extra,
        ]
        output.append(",".join(coords))
    return " ".join(output)


def _polyline_length(shape: str) -> float | None:
    try:
        points = [tuple(map(float, token.split(","))) for token in _split(shape)]
    except ValueError:
        return None
    if len(points) < 2 or any(len(point) not in (2, 3) or not all(map(math.isfinite, point)) for point in points):
        return None
    points = [(*point, 0.0) if len(point) == 2 else point for point in points]
    return sum(math.dist(left, right) for left, right in zip(points, points[1:]))


def _set_edge_lengths_from_shapes(edge: ET.Element) -> None:
    """Refresh geometry lengths while keeping one common length on normal roads."""
    if edge.get("bidi"):
        return  # Coupled lengths require both edges. Retain native values here.
    lanes = edge.findall("lane")
    if not lanes or any("length" not in lane.attrib for lane in lanes):
        return
    lengths = [_polyline_length(lane.get("shape", "")) for lane in lanes]
    if any(length is None for length in lengths):
        return
    if edge.get("function", "normal") == "normal":
        try:
            if edge.get("length") is not None:
                loaded = float(edge.get("length"))
                if not math.isfinite(loaded) or loaded <= 0:
                    return
                offsets = [float(lane.get("endOffset", "0")) for lane in lanes]
                if any(not math.isfinite(offset) or offset < 0 for offset in offsets):
                    return
                common = max(0.1, loaded - sum(offsets) / len(offsets))
            else:
                common = sum(lengths) / len(lengths)
        except ValueError:
            return
        if not math.isfinite(common) or common <= 0:
            return
        lengths = [common] * len(lanes)
    for lane, length in zip(lanes, lengths):
        try:
            if float(lane.get("length")) == max(0.1, length):
                continue
        except ValueError:
            pass
        lane.set("length", f"{max(0.1, length):.2f}")


def _blend_geometry_anchor_at_endpoint(
    edge: ET.Element,
    geometry_source_edge: ET.Element,
    *,
    target_at_start: bool,
) -> bool:
    """Blend a replayed local endpoint into an existing boundary edge.

    The source boundary may end at an OSM split member while the replayed
    boundary ends at the newly collapsed owner.  The endpoint ids therefore
    need not match even though their directed side does.  This lower-level
    primitive keeps the source's remote endpoint exactly and warps only toward
    the replayed teacher endpoint.
    """

    blended = False
    # SUMO nets commonly keep geometry only on lane children.  Falling back
    # to the first lane is essential here: leaving a translated teacher
    # centerline on the edge while blending only lane shapes makes netconvert
    # recreate the same remote-endpoint gap from the stale edge-level shape.
    teacher_edge_shape = _primary_edge_shape(edge)
    anchor_edge_shape = _primary_edge_shape(geometry_source_edge)
    if teacher_edge_shape and anchor_edge_shape:
        shape = _warp_anchor_shape_to_teacher_endpoint(
            anchor_edge_shape,
            teacher_edge_shape,
            target_at_start=target_at_start,
        )
        if shape:
            edge.set("shape", shape)
            blended = True

    anchor_lanes = {
        lane.attrib.get("index", ""): lane
        for lane in geometry_source_edge.findall("lane")
        if lane.attrib.get("index", "")
    }
    for lane in edge.findall("lane"):
        teacher_lane_shape = lane.attrib.get("shape", "")
        anchor_lane = anchor_lanes.get(lane.attrib.get("index", ""))
        anchor_lane_shape = (
            anchor_lane.attrib.get("shape", "")
            if anchor_lane is not None
            else anchor_edge_shape
        )
        if not teacher_lane_shape or not anchor_lane_shape:
            continue
        shape = _warp_anchor_shape_to_teacher_endpoint(
            anchor_lane_shape,
            teacher_lane_shape,
            target_at_start=target_at_start,
        )
        if shape:
            lane.set("shape", shape)
            blended = True
    if blended:
        _set_edge_lengths_from_shapes(edge)
    return blended


def _primary_edge_shape(edge: ET.Element) -> str:
    if edge.attrib.get("shape"):
        return edge.attrib["shape"]
    lane = edge.find("lane")
    return lane.attrib.get("shape", "") if lane is not None else ""


def _junction_xy(root: ET.Element, junction_id: str) -> tuple[float, float] | None:
    junction = next((item for item in root.findall("junction") if item.attrib.get("id") == junction_id), None)
    if junction is None:
        return None
    try:
        return float(junction.attrib["x"]), float(junction.attrib["y"])
    except (KeyError, ValueError):
        return None
