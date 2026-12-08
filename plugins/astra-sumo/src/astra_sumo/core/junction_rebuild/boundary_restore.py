"""Preserve approach roads and restore external boundary connections."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from .geometry import (
    _blend_geometry_anchor_at_endpoint,
    _edge_geometry_matches_current_junctions,
    _set_edge_lengths_from_shapes,
    _primary_edge_shape,
)


def _restore_existing_edge_geometry(
    edge: ET.Element,
    geometry_source_edge: ET.Element,
    root: ET.Element,
    *,
    max_endpoint_delta: float | None = None,
) -> None:
    if max_endpoint_delta is not None and not _edge_geometry_matches_current_junctions(
        root,
        edge,
        geometry_source_edge,
        max_endpoint_delta,
    ):
        return
    source_edge_shape = geometry_source_edge.attrib.get("shape", "")
    if source_edge_shape:
        edge.set("shape", source_edge_shape)
    source_lane_shapes = {
        lane.attrib.get("index", ""): lane.attrib["shape"]
        for lane in geometry_source_edge.findall("lane")
        if lane.attrib.get("index", "") and lane.attrib.get("shape")
    }
    for lane in edge.findall("lane"):
        lane_shape = source_lane_shapes.get(lane.attrib.get("index", ""))
        if lane_shape:
            lane.set("shape", lane_shape)
        elif source_edge_shape:
            # Plain ``.edg.xml`` anchors often carry one centerline shape on
            # the edge and no explicit lane children.  It is still better
            # evidence than geometry translated from an unrelated teacher
            # endpoint, and preserves the legacy marker-file behaviour.
            lane.set("shape", source_edge_shape)
    _set_edge_lengths_from_shapes(edge)


def _preserve_mapped_boundary_geometry(
    replayed_edge: ET.Element,
    geometry_source_edge: ET.Element,
    *,
    target_junction_ids: set[str],
    source_local_junction_ids: set[str],
    preserve_operational_attributes: bool = True,
) -> dict[str, object]:
    """Preserve a mapped candidate boundary while moving its local endpoint.

    A teacher boundary is a local intersection model, not evidence for the
    complete public-road segment outside the rebuilt cell.  Replacing a mapped
    candidate edge with the complete translated teacher shape can therefore
    move its remote endpoint by tens of metres.  Require the teacher and source
    to address the same directed side, keep the source remote endpoint, and
    blend only toward the replayed local endpoint.
    """

    source_has_geometry = bool(_primary_edge_shape(geometry_source_edge))
    replay_has_geometry = bool(_primary_edge_shape(replayed_edge))
    if not source_has_geometry or not replay_has_geometry:
        return {
            "status": "skipped",
            "reason": "source_or_replay_geometry_missing",
        }

    target_at_start = replayed_edge.attrib.get("from", "") in target_junction_ids
    target_at_end = replayed_edge.attrib.get("to", "") in target_junction_ids
    source_local_at_start = geometry_source_edge.attrib.get("from", "") in source_local_junction_ids
    source_local_at_end = geometry_source_edge.attrib.get("to", "") in source_local_junction_ids
    if target_at_start == target_at_end:
        return {
            "status": "blocked",
            "reason": "replayed_boundary_does_not_have_one_local_endpoint",
        }
    if source_local_at_start == source_local_at_end:
        return {
            "status": "blocked",
            "reason": "source_boundary_does_not_have_one_local_endpoint",
        }
    if target_at_start != source_local_at_start:
        return {
            "status": "blocked",
            "reason": "source_and_replayed_boundary_orientation_mismatch",
        }

    source_remote_id = geometry_source_edge.attrib.get("to" if source_local_at_start else "from", "")
    replayed_remote_id = replayed_edge.attrib.get("to" if target_at_start else "from", "")
    if source_remote_id != replayed_remote_id:
        return {
            "status": "blocked",
            "reason": "source_and_replayed_boundary_remote_endpoint_mismatch",
            "source_remote_junction_id": source_remote_id,
            "replayed_remote_junction_id": replayed_remote_id,
        }

    operational_restore = (
        _preserve_boundary_operational_attributes(replayed_edge, geometry_source_edge)
        if preserve_operational_attributes else {}
    )
    if not _blend_geometry_anchor_at_endpoint(
        replayed_edge,
        geometry_source_edge,
        target_at_start=target_at_start,
    ):
        return {
            "status": "blocked",
            "reason": "boundary_geometry_blend_failed",
        }
    return {
        "status": "pass",
        "target_at_start": target_at_start,
        "source_remote_junction_id": source_remote_id,
        **operational_restore,
    }


BOUNDARY_EDGE_OPERATIONAL_ATTRS = (
    "type",
    "priority",
    "name",
    "spreadType",
    "allow",
    "disallow",
    "speed",
    "width",
)


BOUNDARY_LANE_OPERATIONAL_ATTRS = (
    "speed",
    "width",
    "allow",
    "disallow",
    "endOffset",
    "acceleration",
    "changeLeft",
    "changeRight",
    "stopOffset",
)


def _preserve_boundary_operational_attributes(
    replayed_edge: ET.Element,
    source_edge: ET.Element,
) -> dict[str, object]:
    """Keep OSM road semantics while MAP/teacher owns only local topology.

    Official MAP evidence can authorize a lane-count expansion and the movement
    matrix, but it does not reclassify the complete boundary segment or restrict
    its vehicle classes.  Existing lanes retain their source operational fields;
    a newly added lane clones the nearest source lane's fields.
    """

    changed_edge_attrs = 0
    for attr in BOUNDARY_EDGE_OPERATIONAL_ATTRS:
        before = replayed_edge.attrib.get(attr)
        if attr in source_edge.attrib:
            replayed_edge.set(attr, source_edge.attrib[attr])
        else:
            replayed_edge.attrib.pop(attr, None)
        if before != replayed_edge.attrib.get(attr):
            changed_edge_attrs += 1

    source_lanes = {
        int(lane.attrib.get("index", "0") or 0): lane
        for lane in source_edge.findall("lane")
    }
    changed_lane_attrs = 0
    cloned_lane_indices: list[int] = []
    for replayed_lane in replayed_edge.findall("lane"):
        replayed_index = int(replayed_lane.attrib.get("index", "0") or 0)
        source_lane = source_lanes.get(replayed_index)
        if source_lane is None and source_lanes:
            source_index = min(source_lanes, key=lambda index: (abs(index - replayed_index), index))
            source_lane = source_lanes[source_index]
            cloned_lane_indices.append(replayed_index)
        if source_lane is None:
            continue
        for attr in BOUNDARY_LANE_OPERATIONAL_ATTRS:
            before = replayed_lane.attrib.get(attr)
            if attr in source_lane.attrib:
                replayed_lane.set(attr, source_lane.attrib[attr])
            else:
                replayed_lane.attrib.pop(attr, None)
            if before != replayed_lane.attrib.get(attr):
                changed_lane_attrs += 1
    return {
        "preserved_boundary_edge_operational_attr_count": changed_edge_attrs,
        "preserved_boundary_lane_operational_attr_count": changed_lane_attrs,
        "operational_attrs_cloned_to_new_lane_indices": sorted(cloned_lane_indices),
    }
