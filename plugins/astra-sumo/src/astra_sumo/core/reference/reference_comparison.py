"""Compare a built network with a reference network of the same area, after the build.

The comparison reads both networks and writes reports to a new directory. It never changes either network and never
feeds back into a build: a difference is a finding to review, not a failure of the build.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Mapping

from ..artifact_io import write_json_atomic
from ..road.road_connectivity_teacher_model import audit_road_connectivity_parity
from ..topology_audit import audit_topology_fragmentation
from .reference_hierarchy import audit_reference_hierarchy
from .reference_join_audit import audit_reference_join_patterns
from .reference_scope import audit_reference_scope, build_reference_bbox_variant

SCHEMA = "astra.reference-comparison/v1"
_COULD_NOT_RUN = (OSError, ET.ParseError, ValueError, KeyError)
_TOPOLOGY_METRICS = ("suspicious_cluster_count", "physical_intersection_candidate_count")


def _finding_status(report: Mapping[str, Any], finding_key: str | None) -> str:
    """``pass``, ``review_required``, ``blocked`` or ``not_applicable`` for one audit report.

    The audits say what they found in their own key (``finding_key``); several of them set ``status: blocked``
    when they found differences, which here is a finding to review, not an audit that could not run.
    """
    status = str(report.get("status", "fail"))
    if finding_key is None:
        return {"pass": "pass", "blocked": "blocked"}.get(status, "review_required")
    value = str(report.get(finding_key, ""))
    if not value:
        return "blocked"
    if value == "skipped":
        return "not_applicable"
    return "pass" if value == "pass" else "review_required"


def _check(run: Callable[[], Mapping[str, Any]], finding_key: str | None) -> dict[str, Any]:
    try:
        report = dict(run())
    except _COULD_NOT_RUN as error:
        return {"status": "blocked", "reason": f"{type(error).__name__}: {error}", "report": {}}
    return {"status": _finding_status(report, finding_key), "reason": str(report.get("error") or ""), "report": report}


def _topology_check(net_file: Path, reference_net_file: Path, output_dir: Path) -> dict[str, Any]:
    try:
        candidate = audit_topology_fragmentation(net_file=net_file, output_dir=output_dir / "candidate",
                                                 prefix="candidate_topology")
        reference = audit_topology_fragmentation(net_file=reference_net_file, output_dir=output_dir / "reference",
                                                 prefix="reference_topology")
    except _COULD_NOT_RUN as error:
        return {"status": "blocked", "reason": f"{type(error).__name__}: {error}", "report": {}}
    metrics = {key: {"candidate": int(candidate.get(key) or 0), "reference": int(reference.get(key) or 0)}
               for key in _TOPOLOGY_METRICS}
    exceeded = sorted(key for key, value in metrics.items() if value["candidate"] > value["reference"])
    return {
        "status": "review_required" if exceeded else "pass",
        "reason": "candidate_topology_exceeds_reference" if exceeded else "",
        "report": {"metrics": metrics, "exceeded_metrics": exceeded, "candidate": candidate, "reference": reference},
    }


def compare_with_reference(
    *,
    net_file: Path,
    reference_net_file: Path,
    output_dir: Path,
    bbox: str | None = None,
    netconvert_binary: str = "netconvert",
    timeout_seconds: float = 240.0,
) -> dict[str, Any]:
    """Run the five reference comparisons and write ``reference-comparison.json`` in ``output_dir``.

    With ``bbox`` the reference is first clipped to that area (a copy; the reference file is not changed), so a
    reference larger than the build does not count as missing roads.
    """
    net_file, reference_net_file, output_dir = Path(net_file), Path(reference_net_file), Path(output_dir)
    for label, path in (("net_file", net_file), ("reference_net_file", reference_net_file)):
        if not path.is_file():
            return {"schema": SCHEMA, "status": "blocked", "reason": f"{label} does not exist: {path}", "checks": {}}
    output_dir.mkdir(parents=True, exist_ok=True)
    reference = reference_net_file
    scope: dict[str, Any] = {"status": "not_applicable", "reason": "no bbox given", "report": {}}
    if bbox:
        scope = _check(lambda: build_reference_bbox_variant(
            reference_net_file=reference_net_file, bbox=bbox, output_dir=output_dir / "reference_bbox_scope",
            netconvert_binary=netconvert_binary, timeout_seconds=timeout_seconds), None)
        clipped = Path(str(scope["report"].get("variant_file") or ""))
        if scope["status"] == "pass" and clipped.is_file():
            reference = clipped
    checks = {
        "reference_bbox_scope": scope,
        "road_hierarchy": _check(lambda: audit_reference_hierarchy(
            reference_net_file=reference, candidate_net_file=net_file,
            output_dir=output_dir / "road_hierarchy"), "reference_hierarchy_status"),
        "road_scope": _check(lambda: audit_reference_scope(
            reference_net_file=reference, candidate_net_file=net_file,
            output_dir=output_dir / "road_scope"), "reference_scope_status"),
        "junction_joins": _check(lambda: audit_reference_join_patterns(
            reference_net_file=reference, candidate_net_file=net_file,
            output_dir=output_dir / "junction_joins"), "junction_pattern_comparison_status"),
        "topology": _topology_check(net_file, reference, output_dir / "topology"),
        "road_connectivity": _check(lambda: audit_road_connectivity_parity(
            reference, net_file, output_dir=output_dir / "road_connectivity"), None),
    }
    statuses = {name: check["status"] for name, check in checks.items()}
    compared = {name: status for name, status in statuses.items() if name != "reference_bbox_scope"}
    if "blocked" in compared.values() or statuses["reference_bbox_scope"] == "blocked":
        status = "blocked"
    elif "review_required" in compared.values():
        status = "review_required"
    else:
        status = "pass"
    report = {
        "schema": SCHEMA,
        "status": status,
        "net_file": str(net_file),
        "reference_net_file": str(reference_net_file),
        "compared_reference_net_file": str(reference),
        "bbox": bbox or "",
        "check_status": statuses,
        "review_required_checks": sorted(name for name, value in statuses.items() if value == "review_required"),
        "blocked_checks": sorted(name for name, value in statuses.items() if value == "blocked"),
        "checks": checks,
        "report_file": str(output_dir / "reference-comparison.json"),
    }
    write_json_atomic(output_dir / "reference-comparison.json", report)
    return report
