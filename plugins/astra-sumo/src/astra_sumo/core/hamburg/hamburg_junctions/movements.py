"""Compile official movements and check junction contour preservation."""

from __future__ import annotations

import math
import shutil
from copy import deepcopy
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
import numpy as np
from ...candidate_contracts import file_sha256
from ...connection_mode_audit import lane_supports_motorized
from .geometry import (
    _parse_shape,
    _shape,
)


def _contour_target_ids(root, groups, *, include_context):
    declared = list(dict.fromkeys(str(row["join_id"]) for row in groups))
    if not include_context:
        return declared
    neighbors = defaultdict(set)
    for edge in root.findall("edge"):
        start, end = edge.get("from"), edge.get("to")
        if not start or not end or start == end or not any(lane_supports_motorized(lane) for lane in edge.findall("lane")):
            continue
        neighbors[start].add(end)
        neighbors[end].add(start)
    context = {node.get("id") for node in root.findall("junction")
               if len(neighbors[node.get("id")]) >= 3}
    return declared + sorted(context - set(declared))


def _compile_junction_contours(root, *, command, groups, output_file, timeout_seconds, mode="guarded", corner_radius_m=8.0, include_context=True):
    """Compile each bounded shape from the original construction inputs."""
    from ..hamburg_junction_contour import audit_junction_contour, propose_junction_contour

    proposer_options = {}
    if mode == "fused":
        from ..hamburg_junction_contour import propose_fused_junction_contour as propose_junction_contour
        proposer_options["corner_radius_m"] = corner_radius_m
        proposer_options["native_boundary_refit"] = True
    elif mode != "guarded":
        raise ValueError("contour compilation mode must be guarded or fused")

    destination = output_file.parent / f"{output_file.stem}-contours"
    destination.mkdir()
    baseline_file = destination / "baseline.net.xml"
    ET.ElementTree(root).write(baseline_file, encoding="utf-8", xml_declaration=True)
    source_files = [Path(path) for option in ("--sumo-net-file", "--connection-files", "--node-files", "--edge-files")
                    if option in command for path in command[command.index(option) + 1].split(",")]
    sources = [{"path": str(path), "sha256": file_sha256(path)} for path in source_files]
    report = {"mode": mode, "status": "review_required", "sources": sources,
              "baseline_network": {"path": str(baseline_file), "sha256": file_sha256(baseline_file)},
              "parts": [], "accepted_junction_ids": [], "rejected_junction_ids": [],
              "claim_boundary": "These local shape cuts preserve known model surfaces and compiled traffic "
                                "semantics. They do not identify or verify field curbs or traffic islands."}
    target_ids = _contour_target_ids(root, groups, include_context=mode == "fused" and include_context)
    from ...local_network_conversion import run_scoped_native_conversion
    conversion_root = ET.parse(command[command.index("--sumo-net-file") + 1]).getroot()
    conversion_nodes = set(target_ids) | {str(node) for group in groups for node in [group["join_id"], *group.get("source_node_ids", [])]}
    conversion_edges = {row.get("id") for row in conversion_root.findall("edge")
                        if not row.get("id", "").startswith(":")
                        and any(row.get(end) in conversion_nodes for end in ("from", "to"))}
    declared = {str(row["join_id"]) for row in groups}
    report["target_junction_ids"] = target_ids
    report["context_junction_ids"] = [identifier for identifier in target_ids if identifier not in declared]
    report["selection_basis"] = ("Declared groups and retained motorized road junctions with at least three distinct neighboring nodes, including priority nodes inside signalized intersections. This is a road-branch inventory, not a claim that every node is a separate physical intersection."
                                 if mode == "fused" and include_context else "Only the declared junction groups.")
    nodes = ET.Element("nodes")
    selected_file = None
    for identifier in target_ids:
        proposal = propose_junction_contour(root, identifier, **proposer_options)
        row = {"junction_id": identifier, "status": proposal["status"], "proposal": proposal}
        report["parts"].append(row)
        if not proposal["changed"]:
            continue
        node = ET.SubElement(nodes, "node", id=identifier, shape=_shape(proposal["proposed_shape"]))
        index = len(report["parts"])
        node_file = destination / f"parts-{index:03d}.nod.xml"
        trial_file = destination / f"trial-{index:03d}.net.xml"
        ET.indent(nodes, space="  ")
        ET.ElementTree(nodes).write(node_file, encoding="utf-8", xml_declaration=True)
        trial_command = list(command)
        trial_command[trial_command.index("--output-file") + 1] = str(trial_file)
        if "--node-files" in trial_command:
            trial_command[trial_command.index("--node-files") + 1] += "," + str(node_file)
        else:
            trial_command += ["--node-files", str(node_file)]
        result, local_conversion = run_scoped_native_conversion(command=trial_command,
            mutable_nodes=conversion_nodes, mutable_edges=conversion_edges,
            output_dir=destination, prefix=f"trial-{index:03d}", timeout_seconds=timeout_seconds,
            merge_source_file=baseline_file)
        row["netconvert"] = {"command": result.command, "returncode": result.returncode,
                             "stdout": result.stdout, "stderr": result.stderr}
        row["local_conversion"] = local_conversion
        row["node_file"] = {"path": str(node_file), "sha256": file_sha256(node_file)}
        accepted = False
        materialized_file = trial_file
        if result.returncode == 0 and trial_file.is_file():
            candidate = ET.parse(trial_file).getroot()
            row["network"] = {"path": str(trial_file), "sha256": file_sha256(trial_file)}
            if proposal.get("native_boundary_refit") and candidate.find(f"junction[@id='{identifier}']") is not None:
                # The requested change is the outline. Netconvert may also
                # recut roads or recalculate turn speeds. Keep those source
                # traffic attributes and test its actual outline against the
                # unchanged lane surfaces before adopting the shape alone.
                row["native_network"] = row["network"]
                native_comparison = _compare_contour_compilation(root, candidate, [identifier])
                row["native_compilation_preservation"] = {
                    "status": native_comparison["status"], "change_count": len(native_comparison["changes"]),
                    "geometry_tolerance_m": native_comparison["geometry_tolerance_m"],
                    "detail_basis": "The native network is retained for comparison. Its traffic changes are not adopted."}
                shape = candidate.find(f"junction[@id='{identifier}']").get("shape", "")
                candidate = deepcopy(root)
                junction = candidate.find(f"junction[@id='{identifier}']")
                junction.set("shape", shape)
                junction.set("customShape", "1")
                materialized_file = destination / f"outline-only-{index:03d}.net.xml"
                ET.ElementTree(candidate).write(materialized_file, encoding="utf-8", xml_declaration=True)
                row["network"] = {"path": str(materialized_file), "sha256": file_sha256(materialized_file)}
                row["traffic_restoration"] = "Only the compiled junction outline is adopted; all source lanes, connections, request tables and signal programs remain unchanged."
            comparison = _compare_contour_compilation(root, candidate, [identifier])
            row["preservation"] = comparison
            moved_lanes = [change for change in comparison["changes"] if change.get("element") == "lane"
                           and max(change.get("maximum_arclength_deviation_m", 0),
                                   change.get("polyline_length_difference_m", 0),
                                   change.get("length_difference_m", 0)) > 1e-8]
            row["lane_geometry_preservation"] = {"status": "blocked" if moved_lanes else "pass",
                "changed_lanes": moved_lanes, "roundoff_tolerance_m": 1e-8,
                "basis": "Contour-only edits may resample the same directed lane curve, but cannot move it. "
                         "This prevents compilation displacement from consuming coverage tolerance again."}
            junction = candidate.find(f"junction[@id='{identifier}']")
            if junction is not None:
                actual_shape = _parse_shape(junction.get("shape", ""))
                geometry = audit_junction_contour(root, identifier, actual_shape)
                row["compiled_geometry"] = geometry
                row["actual_lane_coverage"] = audit_junction_contour(candidate, identifier, actual_shape)
                accepted = comparison["status"] == "pass" and not moved_lanes and geometry["preservation_pass"]
        row["status"] = "pass" if accepted else "blocked"
        if accepted:
            root, selected_file = candidate, materialized_file
            report["selected_command"] = result.command
            report["accepted_junction_ids"].append(identifier)
        else:
            nodes.remove(node)
            report["rejected_junction_ids"].append(identifier)
    if any(file_sha256(Path(row["path"])) != row["sha256"] for row in sources):
        raise ValueError("a contour construction input changed")
    if selected_file is not None:
        shutil.copyfile(selected_file, output_file)
    report["inputs_unchanged"] = True
    if mode == "fused":
        report["smooth_applied_junction_ids"] = [row["junction_id"] for row in report["parts"]
            if row["status"] == "pass" and row["proposal"].get("method", "").startswith("smooth_")]
        report["smooth_unresolved_junction_ids"] = [row["junction_id"] for row in report["parts"]
            if row["junction_id"] not in report["smooth_applied_junction_ids"]]
    return root, report


def _contour_curve_difference(before_shape, after_shape):
    """Compare directed curves by arclength, independent of vertex sampling."""
    tolerance = 0.1
    try:
        if before_shape is None or after_shape is None:
            raise ValueError("an explicit shape was added or removed")
        curves = [np.asarray([tuple(map(float, point.split(","))) for point in value.split()], dtype=float)
                  for value in (before_shape, after_shape)]
        if (any(curve.ndim != 2 or not len(curve) or curve.shape[1] not in (2, 3)
                or not np.isfinite(curve).all() for curve in curves) or curves[0].shape[1] != curves[1].shape[1]):
            raise ValueError("shapes require finite coordinates in the same dimension")
        stations = [np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(curve, axis=0), axis=1))] for curve in curves]
        lengths = [float(values[-1]) for values in stations]
        fractions = [values / length if length > 0 else np.zeros(len(values)) for values, length in zip(stations, lengths)]
        knots = np.unique(np.concatenate(fractions))
        sampled = [np.column_stack([np.interp(knots, positions, curve[:, axis]) for axis in range(curve.shape[1])])
                   for curve, positions in zip(curves, fractions)]
        deviation = round(float(np.linalg.norm(sampled[0] - sampled[1], axis=1).max()), 9)
        length_delta = round(abs(lengths[1] - lengths[0]), 9)
        return {"status": "pass" if max(deviation, length_delta) <= tolerance else "blocked",
                "before_vertex_count": len(curves[0]), "after_vertex_count": len(curves[1]),
                "start_shift_m": float(np.linalg.norm(curves[0][0] - curves[1][0])),
                "end_shift_m": float(np.linalg.norm(curves[0][-1] - curves[1][-1])),
                "maximum_arclength_deviation_m": deviation, "polyline_length_difference_m": length_delta,
                "tolerance_m": tolerance}
    except (TypeError, ValueError) as error:
        return {"status": "blocked", "reason": str(error), "tolerance_m": tolerance}


def _compare_contour_compilation(before_root, after_root, target_junction_ids):
    """Allow reviewed target outlines, preserving all other construction data."""
    from ...junction.junction_boundary_rebuild import _signature
    from ...osm_access import _permission_set, _permission_attributes

    targets = set(target_junction_ids)
    changes, target_shapes = [], []
    if before_root.attrib != after_root.attrib:
        changes.append({"status": "blocked", "kind": "network_attributes",
                        "before": dict(before_root.attrib), "after": dict(after_root.attrib)})
    node_ids = [{row.get("id") for row in root.findall("junction")} for root in (before_root, after_root)]
    if not targets or targets - (node_ids[0] & node_ids[1]):
        changes.append({"status": "blocked", "kind": "missing_target_junction",
                        "junction_ids": sorted(targets - (node_ids[0] & node_ids[1]))})

    def indexed(root):
        records = defaultdict(list)
        for row in root:
            fields = ("from", "fromLane", "to", "toLane") if row.tag == "connection" else (
                ("id", "programID") if row.tag == "tlLogic" else ("id",))
            records[(row.tag, *(row.get(field, "") for field in fields))].append(row)
        return records

    before, after = indexed(before_root), indexed(after_root)
    for key in sorted(before.keys() | after.keys()):
        if len(before[key]) != len(after[key]):
            changes.append({"status": "blocked", "kind": "element_count_or_identity", "key": list(key),
                            "before_count": len(before[key]), "after_count": len(after[key])})
            continue
        for original, current in zip(before[key], after[key]):
            left, right = deepcopy(original), deepcopy(current)
            permission_rows = [[row for row in element.iter() if row.tag in {"lane", "connection"}]
                               for element in (left, right)]
            original_declarations = [[_permission_attributes(row) for row in rows] for rows in permission_rows]
            effective = [[_permission_set(row.attrib, network_version=network.get("version", "0.0")) for row in rows]
                         for rows, network in zip(permission_rows, (before_root, after_root))]
            for index, (a, b) in enumerate(zip(*original_declarations)):
                if a != b and effective[0][index] == effective[1][index]:
                    changes.append({"status": "pass", "kind": "equivalent_permission_declarations", "key": list(key),
                                    "id": permission_rows[0][index].get("id"), "before": a, "after": b,
                                    "effective_vehicle_classes": sorted(effective[0][index])})
            for rows, classes in zip(permission_rows, effective):
                for row, allowed in zip(rows, classes):
                    row.attrib.pop("allow", None)
                    row.attrib.pop("disallow", None)
                    row.set("allow", " ".join(sorted(allowed)))
            if original.tag == "junction" and original.get("id") in targets:
                fields = ("shape", "customShape")
                if any(left.get(field) != right.get(field) for field in fields):
                    target_shapes.append({"junction_id": original.get("id"),
                        "before": {field: left.get(field) for field in fields},
                        "after": {field: right.get(field) for field in fields}})
                for field in fields:
                    left.attrib.pop(field, None)
                    right.attrib.pop(field, None)
            elif original.tag in {"edge", "connection", "junction"}:
                pairs = [(left, right)]
                if original.tag == "edge":
                    pairs.extend(zip(left.findall("lane"), right.findall("lane")))
                for first, second in pairs:
                    fields = ("shape", "length") if first.tag in {"edge", "lane"} else ("shape",)
                    for field in fields:
                        a, b = first.attrib.pop(field, None), second.attrib.pop(field, None)
                        if a == b:
                            continue
                        if field == "shape":
                            difference = _contour_curve_difference(a, b)
                        else:
                            try:
                                values = [float(value) for value in (a, b)]
                                if any(not math.isfinite(value) or value <= 0 for value in values):
                                    raise ValueError("length must stay finite and positive")
                                delta = round(abs(values[1] - values[0]), 9)
                                difference = {"status": "pass" if delta <= 0.1 else "blocked",
                                              "length_difference_m": delta, "tolerance_m": 0.1}
                            except (TypeError, ValueError) as error:
                                difference = {"status": "blocked", "reason": str(error)}
                        changes.append({"kind": "geometry", "key": list(key), "element": first.tag,
                                        "id": first.get("id"), "field": field, "before": a, "after": b, **difference})
            if _signature(left) != _signature(right):
                changes.append({"status": "blocked", "kind": "attributes_or_children", "key": list(key),
                                "before": _signature(left), "after": _signature(right)})
    return {"status": "blocked" if any(row["status"] == "blocked" for row in changes) else "pass",
            "geometry_tolerance_m": 0.1, "changes": changes, "target_shape_changes": target_shapes,
            "claim_boundary": "Only selected junction shape/customShape may change freely. Directed curves may be "
                              "resampled within existing 0.1 m geometry precision. All other attributes and child "
                              "records, including effective permissions, speeds, connection indices, conflicts and signal "
                              "programs, must match. Outline validity and coverage require their separate check."}
