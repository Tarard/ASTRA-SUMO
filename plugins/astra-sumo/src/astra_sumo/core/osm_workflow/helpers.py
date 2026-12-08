"""Dependency-free leaf helpers extracted from ``osm_workflow``.

These helpers have no calls into ``osm_workflow`` or ``osm_workflow_tail``.
The original module re-exports them for compatibility.
"""

from __future__ import annotations

import csv
import inspect
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from ..road.road_scope import RECOMMENDED_ROAD_LEVEL_SCOPE, ROAD_LEVEL_SCOPE_OPTIONS


def _supports_keyword(func: Callable[..., Any], name: str) -> bool:
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return False
    return any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        or (
            parameter.name == name
            and parameter.kind in {inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD}
        )
        for parameter in signature.parameters.values()
    )
def _load_review_decisions_file(path: Path | None) -> tuple[dict[str, Any] | None, str, str]:
    """Load an explicit review-decision artifact without weakening the default gate."""

    if path is None:
        return None, "not_supplied", ""
    try:
        resolved = path.resolve()
        loaded = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, "invalid", f"{type(exc).__name__}: {exc}"
    if not isinstance(loaded, Mapping):
        return None, "invalid", "review decisions must be a JSON object"
    locations = loaded.get("locations")
    if not isinstance(locations, list):
        return None, "invalid", "review decisions must contain a locations list"
    return dict(loaded), "loaded", ""
def _candidate_fields(place_report: Mapping[str, Any] | None) -> dict[str, Any]:
    if place_report is None:
        return {
            "candidate_display_name": "",
            "candidate_osm_type": "",
            "candidate_osm_id": "",
            "candidate_bbox": "",
            "candidate_lat": "",
            "candidate_lon": "",
            "candidate_osm_url": "",
        }
    return {
        "candidate_display_name": str(place_report.get("candidate_display_name", "")),
        "candidate_osm_type": str(place_report.get("candidate_osm_type", "")),
        "candidate_osm_id": str(place_report.get("candidate_osm_id", "")),
        "candidate_bbox": str(place_report.get("candidate_bbox", "")),
        "candidate_lat": str(place_report.get("candidate_lat", "")),
        "candidate_lon": str(place_report.get("candidate_lon", "")),
        "candidate_osm_url": str(place_report.get("candidate_osm_url", "")),
    }
def _road_level_scope_fields() -> dict[str, Any]:
    return {
        "road_level_options": list(ROAD_LEVEL_SCOPE_OPTIONS),
        "recommended_road_level": RECOMMENDED_ROAD_LEVEL_SCOPE,
    }
def _gate_value(report: Mapping[str, Any]) -> str:
    status = str(report.get("status", "fail"))
    if status == "pass":
        return "pass"
    if status == "blocked":
        return "blocked"
    return "fail"
def _build_gate_value(report: Mapping[str, Any]) -> str:
    # A build that needs review still produced a network, so the later gates can measure it.
    if str(report.get("status", "")) == "review_required" and str(report.get("net_file", "") or "").strip():
        return "review_required"
    return _gate_value(report)
def _connection_mode_gate_value(report: Mapping[str, Any] | None) -> str:
    if report is None:
        return "skipped"
    status = str(report.get("status", "fail"))
    return status if status in {"pass", "review_required", "fail"} else "fail"
def _boundary_completeness_gate_value(report: Mapping[str, Any] | None) -> str:
    # Without the SUMO binaries only the load is blocked, as for routeability; the static findings still need review.
    # An audit that could not read its inputs fails the gate.
    if report is None:
        return "skipped"
    status = str(report.get("status", "blocked"))
    reasons = [str(reason) for reason in report.get("reasons", []) or []]
    if status == "blocked" and "sumo_binaries_missing" in reasons:
        return "review_required" if set(reasons) - {"sumo_binaries_missing"} else "blocked"
    return status if status in {"pass", "review_required"} else "fail"
def _int_field(report: Mapping[str, Any], key: str) -> int:
    try:
        return int(report.get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0
def _tls_review_summary(
    tls_report: Mapping[str, Any],
    *,
    review_decisions: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    cluster_count = int(tls_report.get("tls_cluster_count", 0) or 0)
    candidate_count = int(tls_report.get("tls_candidate_count", 0) or 0)
    review_required = cluster_count > 0 or candidate_count > 0
    expected_location_ids: set[str] = set()
    clusters_file = Path(str(tls_report.get("clusters_file", "")))
    if clusters_file.exists():
        try:
            with clusters_file.open("r", encoding="utf-8", newline="") as handle:
                expected_location_ids = {
                    f"tls_reality_{str(row.get('cluster_id', '')).strip()}"
                    for row in csv.DictReader(handle)
                    if str(row.get("cluster_id", "")).strip()
                }
        except (OSError, csv.Error):
            expected_location_ids = set()
    supplied_by_id = {
        str(item.get("location_id", "")): item
        for item in (review_decisions or {}).get("locations", []) or []
        if isinstance(item, Mapping) and str(item.get("location_id", "")).strip()
    }
    missing_location_ids = sorted(expected_location_ids - set(supplied_by_id))
    pending_location_ids = sorted(
        location_id
        for location_id in expected_location_ids & set(supplied_by_id)
        if str(supplied_by_id[location_id].get("decision", "pending"))
        not in {"approved", "rejected_with_evidence"}
    )
    missing_evidence_location_ids = sorted(
        location_id
        for location_id in expected_location_ids & set(supplied_by_id)
        if str(supplied_by_id[location_id].get("decision", ""))
        in {"approved", "rejected_with_evidence"}
        and not str(supplied_by_id[location_id].get("evidence", "")).strip()
    )
    tls_reality_status = (
        "pass"
        if not review_required
        or (expected_location_ids and not missing_location_ids and not pending_location_ids and not missing_evidence_location_ids)
        else "blocked"
    )
    unresolved_count = len(missing_location_ids) + len(pending_location_ids)
    if review_required and not expected_location_ids:
        # If the cluster manifest is unavailable, retain the conservative
        # audit signal from the TLS detector instead of reporting zero open
        # reviews merely because IDs could not be read.
        unresolved_count = max(unresolved_count, cluster_count or candidate_count)
    return {
        "tls_candidate_count": candidate_count,
        "tls_cluster_count": cluster_count,
        "tls_review_file": str(tls_report.get("clusters_file", "")),
        "tls_review_complete": "yes" if tls_reality_status == "pass" else "no",
        "tls_reality_review_status": tls_reality_status,
        "tls_reality_review_location_count": len(expected_location_ids),
        "tls_reality_review_decision_count": len(expected_location_ids & set(supplied_by_id)),
        "tls_reality_review_missing_location_ids": missing_location_ids,
        "tls_reality_review_pending_location_ids": pending_location_ids,
        "tls_reality_review_missing_evidence_location_ids": missing_evidence_location_ids,
        "tls_google_maps_review_required": "yes" if tls_reality_status != "pass" and review_required else "no",
        "tls_google_maps_review_status": "needs_google_review" if tls_reality_status != "pass" and review_required else "not_required",
        "tls_keep_count": 0,
        "tls_remove_count": 0,
        "tls_downgrade_count": sum(
            1
            for location_id in expected_location_ids & set(supplied_by_id)
            if str(supplied_by_id[location_id].get("decision", "")) == "rejected_with_evidence"
        ),
        "tls_needs_review_count": unresolved_count,
    }
def _tls_aggregation_preserves_controlled_connections(report: Mapping[str, Any]) -> bool:
    return str(report.get("tls_controlled_connection_preservation_status", "pass")) != "fail"
def _junction_aggregation_summary(topology_audit_report: Mapping[str, Any] | None) -> dict[str, Any]:
    if topology_audit_report is None:
        return {
            "junction_aggregation_candidate_count": 0,
            "junction_aggregation_join_candidate_count": 0,
            "junction_aggregation_needs_map_review_count": 0,
            "junction_aggregation_do_not_join_count": 0,
            "junction_aggregation_blocked_by_corridor_count": 0,
            "junction_aggregation_candidates_file": "",
            "junction_aggregation_decision_counts": {},
        }
    clusters = list(topology_audit_report.get("suspicious_clusters", []))
    decision_counts = {
        "join": 0,
        "needs_map_review": 0,
        "do_not_join": 0,
    }
    for cluster in clusters:
        decision = str(cluster.get("aggregation_decision", "needs_map_review"))
        if decision not in decision_counts:
            decision = "needs_map_review"
        if cluster.get("corridor_decision") == "reject" and decision in {"join", "needs_map_review"}:
            decision_counts["blocked_by_corridor"] = decision_counts.get("blocked_by_corridor", 0) + 1
            continue
        decision_counts[decision] += 1
    return {
        "junction_aggregation_candidate_count": decision_counts["join"] + decision_counts["needs_map_review"],
        "junction_aggregation_join_candidate_count": decision_counts["join"],
        "junction_aggregation_needs_map_review_count": decision_counts["needs_map_review"],
        "junction_aggregation_do_not_join_count": decision_counts["do_not_join"],
        "junction_aggregation_blocked_by_corridor_count": decision_counts.get("blocked_by_corridor", 0),
        "junction_aggregation_candidates_file": str(topology_audit_report.get("clusters_file", "")),
        "junction_aggregation_decision_counts": decision_counts,
    }
