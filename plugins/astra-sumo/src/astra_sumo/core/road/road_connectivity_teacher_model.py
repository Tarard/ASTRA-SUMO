from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET


# These are the operational mode groups that matter for the OSM-to-reference
# comparison.  SUMO accepts a larger and version-dependent vClass vocabulary;
# the raw allow/disallow fields remain in the report, while this stable subset
# prevents equivalent permission expressions from becoming false road gaps.
ROAD_SEMANTIC_MODE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("passenger", ("passenger", "private", "taxi", "delivery", "truck", "trailer")),
    ("bus", ("bus", "coach")),
    ("bicycle", ("bicycle",)),
    ("pedestrian", ("pedestrian", "wheelchair")),
    ("motorcycle", ("motorcycle", "moped", "scooter")),
    ("rail", ("tram", "rail_urban", "rail", "rail_electric", "rail_fast")),
)


def compare_road_template_summaries(
    teacher_templates: list[dict[str, Any]],
    candidate_templates: list[dict[str, Any]],
    *,
    key_fields: list[str],
) -> dict[str, Any]:
    teacher_by_key = {
        _template_summary_key(template, key_fields): template
        for template in teacher_templates
    }
    candidate_by_key = {
        _template_summary_key(template, key_fields): template
        for template in candidate_templates
    }
    common_keys = set(teacher_by_key) & set(candidate_by_key)
    missing_templates = _sort_templates_by_count(
        teacher_by_key[key] for key in set(teacher_by_key) - set(candidate_by_key)
    )
    extra_templates = _sort_templates_by_count(
        candidate_by_key[key] for key in set(candidate_by_key) - set(teacher_by_key)
    )
    common_count_delta_sum = sum(
        abs(
            int(teacher_by_key[key].get("count", 0))
            - int(candidate_by_key[key].get("count", 0))
        )
        for key in common_keys
    )
    status = "fail" if missing_templates or extra_templates or common_count_delta_sum else "pass"
    return {
        "status": status,
        "missing_template_count": len(missing_templates),
        "extra_template_count": len(extra_templates),
        "common_template_count": len(common_keys),
        "common_count_delta_sum": common_count_delta_sum,
        "missing_templates": missing_templates,
        "extra_templates": extra_templates,
    }


def build_road_template_repair_queue(
    parity_report: dict[str, Any],
    *,
    max_items: int = 10,
) -> list[dict[str, Any]]:
    items = []
    for layer, summary_key in (
        ("lane", "lane_template_summary"),
        ("connection", "connection_template_summary"),
    ):
        parity = parity_report.get(summary_key, {}).get("parity", {})
        for difference, template_key in (
            ("missing_teacher_template", "missing_templates"),
            ("extra_candidate_template", "extra_templates"),
        ):
            for template in parity.get(template_key, []):
                if not isinstance(template, dict):
                    continue
                items.append(
                    {
                        "layer": layer,
                        "difference": difference,
                        "priority": int(template.get("count", 0)),
                        "template": dict(template),
                    }
                )
    return sorted(
        items,
        key=lambda item: (
            -int(item["priority"]),
            str(item["layer"]),
            str(item["difference"]),
            _record_key(item["template"]),
        ),
    )[:max_items]


def build_road_connection_topology_replay_audit(
    teacher_net_file: Path,
    candidate_net_file: Path,
    *,
    max_examples: int = 20,
) -> dict[str, Any]:
    teacher_root = ET.parse(teacher_net_file).getroot()
    candidate_root = ET.parse(candidate_net_file).getroot()
    candidate_edges = {
        edge.attrib.get("id", ""): edge
        for edge in candidate_root.findall("edge")
        if edge.attrib.get("id")
    }
    candidate_lane_ids = {
        lane.attrib.get("id", "")
        for edge in candidate_edges.values()
        for lane in edge.findall("lane")
        if lane.attrib.get("id")
    }
    existing_topology_keys = {
        _connection_topology_key(_connection_replay_record(connection))
        for connection in candidate_root.findall("connection")
    }
    already_present_connections = []
    replayable_connections = []
    blocked_connections = []
    for connection in teacher_root.findall("connection"):
        record = _connection_replay_record(connection)
        if not record.get("from") or not record.get("to"):
            continue
        if _connection_topology_key(record) in existing_topology_keys:
            already_present_connections.append(record)
            continue
        blocking_reason = _connection_replay_blocking_reason(record, candidate_edges, candidate_lane_ids)
        if blocking_reason:
            blocked_record = dict(record)
            blocked_record["blocking_reason"] = blocking_reason
            blocked_connections.append(blocked_record)
        else:
            replayable_connections.append(record)
    return {
        "status": "pass",
        "claim_status": "diagnostic-demo",
        "teacher_net_file": str(teacher_net_file),
        "candidate_net_file": str(candidate_net_file),
        "teacher_connection_count": len(already_present_connections) + len(replayable_connections) + len(blocked_connections),
        "already_present_connection_count": len(already_present_connections),
        "replayable_connection_count": len(replayable_connections),
        "blocked_connection_count": len(blocked_connections),
        "already_present_connections": already_present_connections[:max_examples],
        "replayable_connections": replayable_connections[:max_examples],
        "blocked_connections": blocked_connections[:max_examples],
        "warnings": [],
    }


def build_internal_movement_replay_audit(
    teacher_net_file: Path,
    candidate_net_file: Path,
    *,
    max_examples: int = 5,
) -> dict[str, Any]:
    audit = build_road_connection_topology_replay_audit(
        teacher_net_file,
        candidate_net_file,
        max_examples=1_000_000,
    )
    owner_records: dict[str, list[dict[str, str]]] = {}
    for connection in audit["replayable_connections"]:
        if not _is_internal_movement_connection(connection):
            continue
        owner_id = _internal_movement_owner_id(connection)
        if owner_id:
            owner_records.setdefault(owner_id, []).append(connection)

    owners = [
        _internal_movement_owner_summary(owner_id, records, max_examples=max_examples)
        for owner_id, records in owner_records.items()
    ]
    owners.sort(key=lambda item: (-int(item["missing_connection_count"]), str(item["owner_id"])))
    internal_movement_missing_count = sum(
        int(owner["missing_connection_count"]) for owner in owners
    )
    return {
        "status": "pass",
        "claim_status": "diagnostic-demo",
        "teacher_net_file": str(teacher_net_file),
        "candidate_net_file": str(candidate_net_file),
        "internal_movement_missing_count": internal_movement_missing_count,
        "tls_controlled_missing_count": sum(
            int(owner["tls_controlled_connection_count"]) for owner in owners
        ),
        "turnaround_missing_count": sum(
            int(owner["turnaround_connection_count"]) for owner in owners
        ),
        "non_turnaround_missing_count": sum(
            int(owner["non_turnaround_connection_count"]) for owner in owners
        ),
        "owner_count": len(owners),
        "owners": owners,
        "source_audit_summary": {
            "teacher_connection_count": audit["teacher_connection_count"],
            "already_present_connection_count": audit["already_present_connection_count"],
            "replayable_connection_count": audit["replayable_connection_count"],
            "blocked_connection_count": audit["blocked_connection_count"],
        },
    }


def compare_net_road_template_parity(
    teacher_net_file: Path,
    candidate_net_file: Path,
    *,
    max_examples: int = 3,
    semantic_gate: bool = False,
) -> dict[str, Any]:
    teacher_lane_templates = summarize_net_road_lane_model_templates(
        teacher_net_file,
        max_examples=max_examples,
    )
    candidate_lane_templates = summarize_net_road_lane_model_templates(
        candidate_net_file,
        max_examples=max_examples,
    )
    teacher_connection_templates = summarize_net_road_connection_templates(
        teacher_net_file,
        max_examples=max_examples,
    )
    candidate_connection_templates = summarize_net_road_connection_templates(
        candidate_net_file,
        max_examples=max_examples,
    )
    teacher_semantic_lane_templates = summarize_net_road_lane_model_templates(
        teacher_net_file,
        max_examples=max_examples,
        include_semantic=True,
    )
    candidate_semantic_lane_templates = summarize_net_road_lane_model_templates(
        candidate_net_file,
        max_examples=max_examples,
        include_semantic=True,
    )
    teacher_semantic_connection_templates = summarize_net_road_connection_templates(
        teacher_net_file,
        max_examples=max_examples,
        include_semantic=True,
    )
    candidate_semantic_connection_templates = summarize_net_road_connection_templates(
        candidate_net_file,
        max_examples=max_examples,
        include_semantic=True,
    )
    lane_parity = compare_road_template_summaries(
        teacher_lane_templates,
        candidate_lane_templates,
        key_fields=["type", "lane_signature"],
    )
    connection_parity = compare_road_template_summaries(
        teacher_connection_templates,
        candidate_connection_templates,
        key_fields=[
            "dir",
            "from_type",
            "from_lane",
            "from_lane_signature",
            "to_type",
            "to_lane",
            "to_lane_signature",
        ],
    )
    connection_topology_parity = compare_road_template_summaries(
        teacher_connection_templates,
        candidate_connection_templates,
        key_fields=[
            "dir",
            "from_type",
            "from_lane",
            "to_type",
            "to_lane",
        ],
    )
    semantic_lane_parity = compare_road_template_summaries(
        teacher_semantic_lane_templates,
        candidate_semantic_lane_templates,
        key_fields=["type", "lane_semantic_signature"],
    )
    semantic_connection_parity = compare_road_template_summaries(
        teacher_semantic_connection_templates,
        candidate_semantic_connection_templates,
        key_fields=[
            "dir",
            "from_type",
            "from_lane",
            "from_lane_semantic_signature",
            "to_type",
            "to_lane",
            "to_lane_semantic_signature",
        ],
    )
    active_lane_parity = semantic_lane_parity if semantic_gate else lane_parity
    active_connection_parity = semantic_connection_parity if semantic_gate else connection_parity
    status = (
        "pass"
        if active_lane_parity["status"] == active_connection_parity["status"] == "pass"
        else "fail"
    )
    gate = _road_template_gate_summary(active_lane_parity, active_connection_parity)
    if semantic_gate:
        gate["comparison_basis"] = "semantic"
        gate["raw_road_layer_status"] = (
            "pass" if lane_parity["status"] == connection_parity["status"] == "pass" else "fail"
        )
    report = {
        "status": status,
        "gate": gate,
        "comparison_basis": "semantic" if semantic_gate else "raw_xml",
        "teacher_net_file": str(teacher_net_file),
        "candidate_net_file": str(candidate_net_file),
        "lane_template_summary": {
            "teacher_edge_count": _template_count_total(teacher_lane_templates),
            "candidate_edge_count": _template_count_total(candidate_lane_templates),
            "teacher_template_count": len(teacher_lane_templates),
            "candidate_template_count": len(candidate_lane_templates),
            "parity": lane_parity,
        },
        "connection_template_summary": {
            "teacher_connection_count": _template_count_total(teacher_connection_templates),
            "candidate_connection_count": _template_count_total(candidate_connection_templates),
            "teacher_template_count": len(teacher_connection_templates),
            "candidate_template_count": len(candidate_connection_templates),
            "parity": connection_parity,
        },
        "semantic_lane_template_summary": {
            "teacher_edge_count": _template_count_total(teacher_semantic_lane_templates),
            "candidate_edge_count": _template_count_total(candidate_semantic_lane_templates),
            "teacher_template_count": len(teacher_semantic_lane_templates),
            "candidate_template_count": len(candidate_semantic_lane_templates),
            "parity": semantic_lane_parity,
        },
        "semantic_connection_template_summary": {
            "teacher_connection_count": _template_count_total(teacher_semantic_connection_templates),
            "candidate_connection_count": _template_count_total(candidate_semantic_connection_templates),
            "teacher_template_count": len(teacher_semantic_connection_templates),
            "candidate_template_count": len(candidate_semantic_connection_templates),
            "parity": semantic_connection_parity,
        },
        "connection_topology_summary": {
            "teacher_connection_count": _template_count_total(teacher_connection_templates),
            "candidate_connection_count": _template_count_total(candidate_connection_templates),
            "teacher_template_count": len(teacher_connection_templates),
            "candidate_template_count": len(candidate_connection_templates),
            "parity": connection_topology_parity,
        },
    }
    report["repair_queue"] = build_road_template_repair_queue(report)
    return report


def audit_road_connectivity_parity(
    teacher_net_file: Path,
    candidate_net_file: Path,
    *,
    source_osm_file: Path | None = None,
    output_dir: Path | None = None,
    prefix: str = "road_connectivity_parity",
    max_examples: int = 20,
) -> dict[str, Any]:
    """Audit the complete road layer before any junction replay is promoted.

    The owner replay helpers are intentionally local probes: they can pass for
    one junction even while the selected network still differs materially from
    the teacher.  This audit is the workflow-level baseline.  It combines the
    lane/road template comparison with the complete teacher connection replay
    inventory and the internal-movement inventory, and it never mutates either
    input network.
    """

    report: dict[str, Any]
    try:
        from ..reference.reference_road_alignment import audit_reference_road_alignment

        road_template_report = compare_net_road_template_parity(
            teacher_net_file,
            candidate_net_file,
            max_examples=max_examples,
            semantic_gate=True,
        )
        connection_topology_report = build_road_connection_topology_replay_audit(
            teacher_net_file,
            candidate_net_file,
            max_examples=max_examples,
        )
        internal_movement_report = build_internal_movement_replay_audit(
            teacher_net_file,
            candidate_net_file,
            max_examples=max_examples,
        )
        reference_road_alignment_report = audit_reference_road_alignment(
            teacher_net_file,
            candidate_net_file,
            source_osm_file=source_osm_file,
            output_dir=None,
            prefix=f"{prefix}_reference_road_alignment",
            max_examples=max_examples,
        )
        topology_gate = {
            "status": (
                "pass"
                if int(connection_topology_report.get("replayable_connection_count", 0)) == 0
                and int(connection_topology_report.get("blocked_connection_count", 0)) == 0
                else "fail"
            ),
            "replayable_connection_count": int(
                connection_topology_report.get("replayable_connection_count", 0)
            ),
            "blocked_connection_count": int(
                connection_topology_report.get("blocked_connection_count", 0)
            ),
            "already_present_connection_count": int(
                connection_topology_report.get("already_present_connection_count", 0)
            ),
        }
        movement_gate = {
            "status": (
                "pass"
                if int(internal_movement_report.get("internal_movement_missing_count", 0)) == 0
                else "fail"
            ),
            "internal_movement_missing_count": int(
                internal_movement_report.get("internal_movement_missing_count", 0)
            ),
            "tls_controlled_missing_count": int(
                internal_movement_report.get("tls_controlled_missing_count", 0)
            ),
            "turnaround_missing_count": int(
                internal_movement_report.get("turnaround_missing_count", 0)
            ),
            "non_turnaround_missing_count": int(
                internal_movement_report.get("non_turnaround_missing_count", 0)
            ),
        }
        template_gate = dict(road_template_report.get("gate", {}))
        overall_status = (
            "pass"
            if str(road_template_report.get("status", "fail")) == "pass"
            and topology_gate["status"] == "pass"
            and movement_gate["status"] == "pass"
            else "fail"
        )
        report = {
            "status": overall_status,
            "claim_status": "reference-audit",
            "audit_scope": "complete_road_and_connection_layer",
            "teacher_net_file": str(teacher_net_file),
            "candidate_net_file": str(candidate_net_file),
            "road_template_status": str(road_template_report.get("status", "fail")),
            "road_template_gate": template_gate,
            "connection_topology_gate": topology_gate,
            "internal_movement_gate": movement_gate,
            "road_template_report": road_template_report,
            "connection_topology_report": connection_topology_report,
            "internal_movement_report": internal_movement_report,
            "reference_road_alignment": reference_road_alignment_report,
            "repair_queue": road_template_report.get("repair_queue", {}),
            "warnings": [],
        }
    except (ET.ParseError, OSError, ValueError, TypeError, KeyError) as exc:
        report = {
            "status": "blocked",
            "claim_status": "reference-audit",
            "audit_scope": "complete_road_and_connection_layer",
            "teacher_net_file": str(teacher_net_file),
            "candidate_net_file": str(candidate_net_file),
            "blocking_reason": f"road_connectivity_parity_audit_failed:{type(exc).__name__}",
            "error": str(exc),
            "road_template_status": "blocked",
            "road_template_gate": {"road_layer_status": "blocked"},
            "connection_topology_gate": {"status": "blocked"},
            "internal_movement_gate": {"status": "blocked"},
            "road_template_report": {},
            "connection_topology_report": {},
            "internal_movement_report": {},
            "reference_road_alignment": {},
            "repair_queue": {},
            "warnings": [],
        }

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        component_files = {
            "road_template_report_file": output_dir / f"{prefix}_road_template.json",
            "connection_topology_report_file": output_dir / f"{prefix}_connection_topology.json",
            "internal_movement_report_file": output_dir / f"{prefix}_internal_movement.json",
            "reference_road_alignment_report_file": output_dir / f"{prefix}_reference_road_alignment.json",
        }
        for key, path in component_files.items():
            payload_key = {
                "road_template_report_file": "road_template_report",
                "connection_topology_report_file": "connection_topology_report",
                "internal_movement_report_file": "internal_movement_report",
                "reference_road_alignment_report_file": "reference_road_alignment",
            }[key]
            if key.endswith("_report_file"):
                path.write_text(
                    json.dumps(report.get(payload_key, {}), indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            report[key] = str(path)
        alignment = report.get("reference_road_alignment", {})
        if isinstance(alignment, dict):
            from ..reference.reference_road_alignment import _write_additional_overlay

            additional_path = output_dir / f"{prefix}_reference_road_alignment.add.xml"
            _write_additional_overlay(
                additional_path,
                alignment.get("review_locations", []),
            )
            report["reference_road_alignment_additional_file"] = str(additional_path)
        report_file = output_dir / f"{prefix}.json"
        report["report_file"] = str(report_file)
        report_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def summarize_road_lane_model_templates(
    bundle: dict[str, Any],
    *,
    max_examples: int = 3,
    include_semantic: bool = False,
) -> list[dict[str, Any]]:
    groups: dict[tuple[str, tuple[str, ...]], list[str]] = {}
    for edge in bundle.get("edges", []):
        if not isinstance(edge, dict):
            continue
        lane_signature = (
            _lane_semantic_signature(edge)
            if include_semantic
            else _lane_signature(edge)
        )
        key = (str(edge.get("type", "")), tuple(lane_signature))
        edge_id = str(edge.get("id", ""))
        if edge_id:
            groups.setdefault(key, []).append(edge_id)

    templates = []
    for (edge_type, lane_signature), edge_ids in groups.items():
        template = {
                "type": edge_type,
                "count": len(edge_ids),
                "example_edge_ids": sorted(edge_ids)[:max_examples],
            }
        if include_semantic:
            template["lane_semantic_signature"] = list(lane_signature)
        else:
            template["lane_signature"] = list(lane_signature)
        templates.append(template)
    return sorted(
        templates,
        key=lambda item: (
            -int(item["count"]),
            str(item["type"]),
            str(item.get("lane_signature", item.get("lane_semantic_signature", []))),
        ),
    )


def summarize_net_road_lane_model_templates(
    net_file: Path,
    *,
    max_examples: int = 3,
    include_semantic: bool = False,
) -> list[dict[str, Any]]:
    root = ET.parse(net_file).getroot()
    edges = [
        _canonical_edge_record(edge)
        for edge in root.findall("edge")
        if edge.attrib.get("id")
        and not edge.attrib["id"].startswith(":")
        and edge.attrib.get("function") != "internal"
    ]
    return summarize_road_lane_model_templates(
        {"edges": edges},
        max_examples=max_examples,
        include_semantic=include_semantic,
    )


def summarize_net_road_connection_templates(
    net_file: Path,
    *,
    max_examples: int = 3,
    include_semantic: bool = False,
) -> list[dict[str, Any]]:
    root = ET.parse(net_file).getroot()
    edges = {
        edge.attrib["id"]: _canonical_edge_record(edge)
        for edge in root.findall("edge")
        if edge.attrib.get("id")
        and not edge.attrib["id"].startswith(":")
        and edge.attrib.get("function") != "internal"
    }
    groups: dict[tuple[str, str, str, tuple[str, ...], str, str, tuple[str, ...]], list[str]] = {}
    for connection in root.findall("connection"):
        from_edge = edges.get(connection.attrib.get("from", ""))
        to_edge = edges.get(connection.attrib.get("to", ""))
        if from_edge is None or to_edge is None:
            continue
        from_lane = connection.attrib.get("fromLane", "")
        to_lane = connection.attrib.get("toLane", "")
        from_signature = (
            _lane_semantic_signature(from_edge)
            if include_semantic
            else _lane_signature(from_edge)
        )
        to_signature = (
            _lane_semantic_signature(to_edge)
            if include_semantic
            else _lane_signature(to_edge)
        )
        key = (
            connection.attrib.get("dir", ""),
            str(from_edge.get("type", "")),
            from_lane,
            tuple(from_signature),
            str(to_edge.get("type", "")),
            to_lane,
            tuple(to_signature),
        )
        example = f"{connection.attrib.get('from', '')}[{from_lane}]->{connection.attrib.get('to', '')}[{to_lane}]"
        groups.setdefault(key, []).append(example)

    templates = []
    for (
        direction,
        from_type,
        from_lane,
        from_lane_signature,
        to_type,
        to_lane,
        to_lane_signature,
    ), examples in groups.items():
        template = {
                "dir": direction,
                "from_type": from_type,
                "from_lane": from_lane,
                "to_type": to_type,
                "to_lane": to_lane,
                "count": len(examples),
                "example_connections": sorted(examples)[:max_examples],
            }
        if include_semantic:
            template["from_lane_semantic_signature"] = list(from_lane_signature)
            template["to_lane_semantic_signature"] = list(to_lane_signature)
        else:
            template["from_lane_signature"] = list(from_lane_signature)
            template["to_lane_signature"] = list(to_lane_signature)
        templates.append(template)
    return sorted(
        templates,
        key=lambda item: (
            -int(item["count"]),
            str(item["dir"]),
            str(item["from_type"]),
            str(item["from_lane"]),
            str(item["to_type"]),
            str(item["to_lane"]),
        ),
    )


def _canonical_edge_record(edge: ET.Element) -> dict[str, Any]:
    return {
        **_sorted_attrs(edge),
        "lanes": [_sorted_attrs(lane) for lane in sorted(edge.findall("lane"), key=_lane_sort_key)],
    }


def _connection_replay_record(connection: ET.Element) -> dict[str, str]:
    return {
        key: connection.attrib[key]
        for key in (
            "dir",
            "from",
            "fromLane",
            "linkIndex",
            "linkIndex2",
            "state",
            "tl",
            "to",
            "toLane",
            "via",
        )
        if key in connection.attrib
    }


def _record_key(record: dict[str, Any]) -> str:
    return "|".join(f"{key}={record[key]}" for key in sorted(record))


def _template_summary_key(template: dict[str, Any], key_fields: list[str]) -> str:
    return json.dumps(
        {field: template.get(field) for field in key_fields},
        sort_keys=True,
    )


def _sort_templates_by_count(templates: Any) -> list[dict[str, Any]]:
    return sorted(
        (dict(template) for template in templates if isinstance(template, dict)),
        key=lambda template: (-int(template.get("count", 0)), _record_key(template)),
    )


def _template_count_total(templates: list[dict[str, Any]]) -> int:
    return sum(int(template.get("count", 0)) for template in templates)


def _road_template_gate_summary(
    lane_parity: dict[str, Any],
    connection_parity: dict[str, Any],
) -> dict[str, Any]:
    parity_passed = lane_parity["status"] == connection_parity["status"] == "pass"
    road_layer_status = "pass" if parity_passed else "fail"
    return {
        "road_layer_status": road_layer_status,
        "can_enter_junction_replay": road_layer_status == "pass",
        "blocking_reason": "" if road_layer_status == "pass" else "road_template_parity_failed",
        "lane_missing_template_count": int(lane_parity.get("missing_template_count", 0)),
        "connection_missing_template_count": int(connection_parity.get("missing_template_count", 0)),
        "lane_extra_template_count": int(lane_parity.get("extra_template_count", 0)),
        "connection_extra_template_count": int(connection_parity.get("extra_template_count", 0)),
        "lane_common_count_delta_sum": int(lane_parity.get("common_count_delta_sum", 0)),
        "connection_common_count_delta_sum": int(connection_parity.get("common_count_delta_sum", 0)),
    }


def _connection_replay_blocking_reason(
    connection: dict[str, str],
    candidate_edges: dict[str, ET.Element],
    candidate_lane_ids: set[str],
) -> str:
    from_edge = candidate_edges.get(connection.get("from", ""))
    if from_edge is None:
        return "missing_from_edge"
    to_edge = candidate_edges.get(connection.get("to", ""))
    if to_edge is None:
        return "missing_to_edge"
    from_lane = from_edge.find(f"./lane[@index='{connection.get('fromLane', '')}']")
    if from_lane is None:
        return "missing_from_lane"
    to_lane = to_edge.find(f"./lane[@index='{connection.get('toLane', '')}']")
    if to_lane is None:
        return "missing_to_lane"
    via_lane = connection.get("via", "")
    if via_lane and via_lane not in candidate_lane_ids:
        return "missing_via_lane"
    return ""


def _connection_topology_key(connection: dict[str, str]) -> tuple[str, str, str, str, str, str]:
    return (
        connection.get("from", ""),
        connection.get("to", ""),
        connection.get("fromLane", ""),
        connection.get("toLane", ""),
        connection.get("dir", ""),
        connection.get("via", ""),
    )


def _is_internal_movement_connection(connection: dict[str, str]) -> bool:
    return bool(
        connection.get("via", "")
        or _looks_internal_edge_id(connection.get("from", ""))
        or _looks_internal_edge_id(connection.get("to", ""))
    )


def _internal_movement_owner_id(connection: dict[str, str]) -> str:
    for value in (connection.get("via", ""), connection.get("from", ""), connection.get("to", "")):
        owner_id = _internal_owner_id(value)
        if owner_id:
            return owner_id
    return ""


def _internal_owner_id(edge_or_lane_id: str) -> str:
    if not edge_or_lane_id.startswith(":"):
        return ""
    return edge_or_lane_id[1:].split("_", 1)[0]


def _looks_internal_edge_id(edge_id: str) -> bool:
    return edge_id.startswith(":")


def _internal_movement_owner_summary(
    owner_id: str,
    records: list[dict[str, str]],
    *,
    max_examples: int,
) -> dict[str, Any]:
    dir_counts = Counter(record.get("dir", "") or "blank" for record in records)
    return {
        "owner_id": owner_id,
        "missing_connection_count": len(records),
        "internal_via_connection_count": sum(1 for record in records if record.get("via", "")),
        "internal_edge_connection_count": sum(
            1
            for record in records
            if _looks_internal_edge_id(record.get("from", ""))
            or _looks_internal_edge_id(record.get("to", ""))
        ),
        "tls_controlled_connection_count": sum(
            1 for record in records if record.get("tl", "") and record.get("linkIndex", "")
        ),
        "turnaround_connection_count": sum(1 for record in records if record.get("dir", "") == "t"),
        "non_turnaround_connection_count": sum(1 for record in records if record.get("dir", "") != "t"),
        "dir_counts": dict(sorted(dir_counts.items())),
        "example_connections": records[:max_examples],
    }


def _lane_signature(edge: dict[str, Any]) -> list[str]:
    return [
        f"index={lane.get('index', '')}|allow={lane.get('allow', '')}|disallow={lane.get('disallow', '')}"
        for lane in edge.get("lanes", [])
        if isinstance(lane, dict)
    ]


def _lane_semantic_signature(edge: dict[str, Any]) -> list[str]:
    """Return stable effective mode roles for a lane model.

    SUMO accepts both explicit ``allow`` lists and complement-style
    ``disallow`` lists.  Comparing those XML strings directly reports false
    differences (especially after netconvert adds version-specific classes).
    The semantic signature keeps lane order and the effective operational
    roles, while the raw signature remains available for diagnostics and
    repair proposals.
    """

    edge_type = str(edge.get("type", "")).lower()
    signatures = []
    for lane in edge.get("lanes", []):
        if not isinstance(lane, dict):
            continue
        allow = set(str(lane.get("allow", "")).split())
        disallow = set(str(lane.get("disallow", "")).split())
        if allow:
            effective = allow
        elif disallow:
            # Only the stable role aliases are needed here.  Unknown SUMO
            # classes are intentionally retained in raw XML diagnostics.
            effective = {
                token
                for _, aliases in ROAD_SEMANTIC_MODE_GROUPS
                for token in aliases
                if token not in disallow
            }
        else:
            base_type = edge_type.split(".")[-1].split("|")[-1]
            if base_type in {"footway", "pedestrian", "steps"}:
                effective = {"pedestrian"}
            elif base_type == "cycleway":
                effective = {"bicycle"}
            elif base_type == "path":
                effective = {"bicycle", "pedestrian"}
            elif edge_type.startswith("railway."):
                effective = {"rail"}
            else:
                effective = {"passenger", "bus", "bicycle", "motorcycle"}

        roles = []
        for role, aliases in ROAD_SEMANTIC_MODE_GROUPS:
            if effective.intersection(aliases):
                roles.append(role)
        signatures.append(
            f"index={lane.get('index', '')}|roles={','.join(roles)}"
        )
    return signatures


def _sorted_attrs(element: ET.Element | None) -> dict[str, str]:
    return {} if element is None else dict(sorted(element.attrib.items()))


def _lane_sort_key(lane: ET.Element) -> tuple[int, str]:
    try:
        index = int(lane.attrib.get("index", "0"))
    except ValueError:
        index = 0
    return (index, lane.attrib.get("id", ""))
