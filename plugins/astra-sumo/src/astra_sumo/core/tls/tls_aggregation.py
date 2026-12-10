from __future__ import annotations

import copy
import csv
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping
import xml.etree.ElementTree as ET

from ..command_runner import run_command
from ..local_network_conversion import with_geometry_precision
from ..osm_network import SumolibTlsView, _retrying_crashed_commands
from ..xml_stream import DirectChildren, binary_blocks, rewrite_indented
from astra_sumo.core.command_results import command_result_dict


def build_tls_aggregation_variant(
    *,
    net_file: Path,
    tls_audit_report: Mapping[str, Any],
    output_dir: Path,
    prefix: str = "tls_aggregation",
    timeout_seconds: float = 240.0,
    command_runner: Callable[..., Any] = run_command,
    controlled_nodes_by_tls_func: Callable[[Path], dict[str, list[str]]] | None = None,
    tls_guess_signals_dist_m: float | None = None,
) -> dict[str, Any]:
    if not net_file.exists():
        return _failure(f"net file does not exist: {net_file}")
    net_file = net_file.resolve()
    output_dir = output_dir.resolve()

    cluster_count = _int_field(tls_audit_report, "tls_cluster_count")
    output_dir.mkdir(parents=True, exist_ok=True)
    plan_file = _short_output_path(output_dir, prefix, "_plan.json")
    candidates_file = _short_output_path(output_dir, prefix, "_representatives.csv")
    variant_file = output_dir / "tls_aggregated.net.xml"
    command_record = _short_output_path(output_dir, prefix, "_netconvert.cmd.txt")
    # One streamed pass over the source collects everything the plan and the program preservation read from it.
    source = _read_source_network(net_file, controlled_nodes=controlled_nodes_by_tls_func is None)
    source_tls_counts = source["counts"]

    if cluster_count == 0:
        plan_file.write_text(
            json.dumps(
                {
                    "tls_aggregation_status": "not_needed",
                    "tls_physical_cluster_count": 0,
                    "tls_program_policy": "not_applicable_no_tls_clusters",
                    **source_tls_counts,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        _write_representatives_csv(candidates_file, [])
        return {
            "status": "pass",
            "claim_status": "diagnostic-demo",
            "tls_aggregation_status": "not_needed",
            "tls_physical_cluster_count": 0,
            "tls_aggregation_plan_file": str(plan_file),
            "tls_aggregation_representatives_file": str(candidates_file),
            "tls_aggregation_variant_file": "",
            "tls_aggregation_command_record": "",
            "tls_aggregation_netconvert": {},
            "tls_program_policy": "not_applicable_no_tls_clusters",
            **source_tls_counts,
            "warnings": [],
        }

    clusters_path = Path(str(tls_audit_report.get("clusters_file", "")))
    if not clusters_path.exists():
        return {
            **_failure(f"TLS clusters file does not exist: {clusters_path}"),
            "tls_aggregation_plan_file": str(plan_file),
            "tls_aggregation_variant_file": "",
        }

    clusters = _read_clusters(clusters_path)
    try:
        if controlled_nodes_by_tls_func is not None:
            controlled_nodes_by_tls = controlled_nodes_by_tls_func(net_file)
        elif source["controlled_nodes_error"] is not None:
            raise source["controlled_nodes_error"]
        else:
            controlled_nodes_by_tls = source["controlled_nodes"]
    except Exception as exc:  # noqa: BLE001 - callback boundary is persisted as a blocked report.
        return {
            **_failure(f"could not derive TLS-controlled junctions: {type(exc).__name__}: {exc}"),
            "tls_aggregation_plan_file": str(plan_file),
            "tls_aggregation_representatives_file": str(candidates_file),
            "tls_aggregation_variant_file": "",
        }
    representatives = _representatives_for_clusters(clusters, controlled_nodes_by_tls)
    _write_representatives_csv(candidates_file, representatives)
    tls_join_dist_m = 20.0
    tls_representative_prune_dist_m = 35.0
    representative_node_ids = list(
        dict.fromkeys(row["representative_node_id"] for row in representatives if row["representative_node_id"])
    )
    representative_node_ids, spatially_pruned_representatives = _spatially_prune_representatives(
        representative_node_ids,
        source["positions"],
        tls_representative_prune_dist_m,
    )
    del source["positions"], source["controlled_nodes"]
    plan = {
        "tls_aggregation_status": "planned_for_review_variant",
        "net_file": str(net_file),
        "variant_file": str(variant_file),
        "tls_physical_cluster_count": len(clusters),
        "representative_count": len(representatives),
        "tls_set_representative_count": len(representative_node_ids),
        "tls_set_spatially_pruned_count": len(spatially_pruned_representatives),
        "tls_set_spatially_pruned_representatives": spatially_pruned_representatives,
        "tls_guess_signals_dist_m": tls_guess_signals_dist_m,
        "tls_program_policy": "discard_loaded_programs_rebuild_tls_set",
        **source_tls_counts,
        "review_policy": (
            "create a separate network with one real SUMO junction set as TLS per physical TLS cluster; "
            "do not overwrite the source network or treat the variant as map-confirmed"
        ),
        "representatives": representatives,
    }
    plan_file.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")

    if not representative_node_ids:
        return {
            **_failure("no representative junction ids could be derived from TLS clusters"),
            "tls_aggregation_plan_file": str(plan_file),
            "tls_aggregation_representatives_file": str(candidates_file),
            "tls_aggregation_variant_file": "",
        }

    command = with_geometry_precision([
        "netconvert",
        "--sumo-net-file",
        str(net_file),
        "--tls.discard-loaded",
        "--tls.set",
        ",".join(representative_node_ids),
        "--tls.rebuild",
        "--tls.join",
        "--tls.join-dist",
        str(int(tls_join_dist_m)),
        "--tls.default-type",
        "actuated",
        "--output-file",
        _command_path(variant_file, output_dir),
    ])
    if tls_guess_signals_dist_m is not None:
        command[command.index("--output-file") : command.index("--output-file")] = [
            "--tls.guess-signals",
            "--tls.guess-signals.dist",
            str(int(tls_guess_signals_dist_m)),
        ]
    command_record.write_text(" ".join(command) + "\n", encoding="utf-8")
    crash_retries: list[dict[str, Any]] = []
    command_runner = _retrying_crashed_commands(command_runner, crash_retries)
    try:
        result = _result_to_dict(command_runner(command, cwd=output_dir, timeout_seconds=timeout_seconds))
    except OSError as exc:
        return {
            **_failure(f"{type(exc).__name__}: {exc}"),
            "tls_aggregation_plan_file": str(plan_file),
            "tls_aggregation_representatives_file": str(candidates_file),
            "tls_aggregation_variant_file": str(variant_file),
            "tls_aggregation_command_record": str(command_record),
        }

    status = "pass" if result.get("status") == "pass" and variant_file.exists() else "fail"
    tls_program_preservation = (
        _preserve_compatible_tls_programs(net_file, variant_file, representatives, source_logics=source["tl_logics"])
        if status == "pass"
        else _empty_preservation()
    )
    tls_orphan_cleanup = _demote_uncontrolled_tls_artifacts(variant_file) if status == "pass" else _empty_tls_orphan_cleanup()
    counts = _tls_counts(variant_file) if variant_file.exists() else {}
    tls_connection_preservation = _tls_connection_preservation(source_tls_counts, counts) if status == "pass" else {}
    warnings = ["TLS aggregation variant requires Google Maps and Netedit review before adoption"]
    if source_tls_counts["source_tl_logic_count"] and not tls_program_preservation["tls_program_preserved_count"]:
        warnings.append(
            "TLS aggregation discards loaded tlLogic programs via --tls.discard-loaded; "
            "actuated/minDur/maxDur semantics are not preserved"
        )
    elif tls_program_preservation["tls_program_skipped_count"]:
        warnings.append("Some source tlLogic programs were not compatible with the rebuilt TLS link state length")
    if tls_connection_preservation.get("tls_controlled_connection_preservation_status") == "fail":
        warnings.append(
            "TLS aggregation lost "
            f"{tls_connection_preservation['tls_controlled_connection_regression_count']} controlled TLS connections; "
            "keep the source network for TLS parity review"
        )
    if status != "pass":
        warnings.append(f"TLS aggregation variant was not created: {variant_file}")
    return {
        "status": status,
        "claim_status": "blocked" if status == "pass" else "construction-invalid",
        "tls_aggregation_status": "variant_created_for_review" if status == "pass" else "failed",
        "tls_physical_cluster_count": len(clusters),
        "tls_representative_count": len(representatives),
        "tls_aggregation_plan_file": str(plan_file),
        "tls_aggregation_representatives_file": str(candidates_file),
        "tls_aggregation_variant_file": str(variant_file),
        "tls_aggregation_command_record": str(command_record),
        "tls_aggregation_netconvert": result,
        "tls_aggregation_crash_retries": crash_retries,
        "tls_program_policy": "discard_loaded_programs_rebuild_tls_set",
        "tls_set_representative_count": len(representative_node_ids),
        "tls_set_spatially_pruned_count": len(spatially_pruned_representatives),
        "tls_set_spatially_pruned_representatives": spatially_pruned_representatives,
        "tls_guess_signals_dist_m": tls_guess_signals_dist_m,
        **source_tls_counts,
        **tls_program_preservation,
        **tls_orphan_cleanup,
        **counts,
        **tls_connection_preservation,
        "warnings": warnings,
    }


def _read_clusters(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _command_path(path: Path, cwd: Path) -> str:
    try:
        return str(path.resolve().relative_to(cwd))
    except ValueError:
        return str(path)


def _representatives_for_clusters(
    clusters: list[Mapping[str, Any]],
    controlled_nodes_by_tls: Mapping[str, list[str]],
) -> list[dict[str, str]]:
    rows = []
    for cluster in clusters:
        tls_ids = _split_tls_ids(str(cluster.get("tls_ids", "")))
        node_counts: dict[str, int] = {}
        for tls_id in tls_ids:
            for node_id in controlled_nodes_by_tls.get(tls_id, []):
                node_counts[node_id] = node_counts.get(node_id, 0) + 1
        representative = ""
        if node_counts:
            representative = sorted(node_counts.items(), key=lambda item: (-item[1], item[0]))[0][0]
        rows.append(
            {
                "cluster_id": str(cluster.get("cluster_id", "")),
                "representative_node_id": representative,
                "tls_ids": ";".join(tls_ids),
                "tls_count": str(cluster.get("tls_count", len(tls_ids))),
                "google_maps_url": str(cluster.get("google_maps_url", "")),
            }
        )
    return rows


def _split_tls_ids(value: str) -> list[str]:
    return [item.strip() for item in value.replace(",", ";").split(";") if item.strip()]


def _controlled_nodes_by_tls(view: SumolibTlsView) -> dict[str, list[str]]:
    """The junctions each traffic light controls, as derived from sumolib's network: the junction with the
    controller id, if any, and the end junction of each incoming and the start junction of each outgoing edge of
    its loaded connections, without internal junctions."""
    mapping: dict[str, list[str]] = {}
    for tl_id, connections in view.controllers.items():
        node_ids = [tl_id] if tl_id in view.node_ids else []
        for first, _first_lane, last, _last_lane in connections:
            for node_id in (view.edge_ends[first][1], view.edge_ends[last][0]):
                if node_id is None:  # sumolib's edge without that junction has no node to name
                    raise AttributeError("'NoneType' object has no attribute 'getID'")
                if not node_id.startswith(":"):
                    node_ids.append(node_id)
        mapping[tl_id] = sorted(set(node_ids))
    return mapping


def _read_source_network(net_file: Path, *, controlled_nodes: bool) -> dict[str, Any]:
    """Read what the aggregation needs from its source network, one top-level element at a time.

    The result holds the source TLS program and connection counts, the positions of non-internal junctions, the
    tlLogic elements by id (the last one of an id wins) and, when asked, the junctions each traffic light
    controls as sumolib derives them. When sumolib could not load the network, ``controlled_nodes_error`` holds
    the error it raises instead.
    """
    counts = dict.fromkeys(
        (
            "source_tl_logic_count",
            "source_actuated_tl_logic_count",
            "source_tls_phase_count",
            "source_tls_phase_with_minmax_count",
            "source_tls_controlled_connection_count",
            "source_tl_connection_missing_linkindex_count",
        ),
        0,
    )
    positions: dict[str, tuple[float, float]] = {}
    tl_logics: dict[str, ET.Element] = {}
    view: SumolibTlsView | None = None
    error: Exception | None = None
    if controlled_nodes:
        try:
            view = SumolibTlsView()
        except ModuleNotFoundError as exc:
            error = RuntimeError("sumolib is required for TLS aggregation")
            error.__cause__ = exc
    stream = DirectChildren(binary_blocks(net_file))
    for element in stream:
        attributes = element.attrib
        if element.tag == "tlLogic":
            phases = element.findall("phase")
            counts["source_tl_logic_count"] += 1
            counts["source_actuated_tl_logic_count"] += attributes.get("type") == "actuated"
            counts["source_tls_phase_count"] += len(phases)
            counts["source_tls_phase_with_minmax_count"] += sum(
                1 for phase in phases if phase.attrib.get("minDur") or phase.attrib.get("maxDur")
            )
            if attributes.get("id"):
                tl_logics[attributes["id"]] = element
        elif element.tag == "connection" and attributes.get("tl"):
            key = "source_tls_controlled_connection_count" if attributes.get("linkIndex") else "source_tl_connection_missing_linkindex_count"
            counts[key] += 1
        elif element.tag == "junction":
            junction_id = attributes.get("id", "")
            if junction_id and not junction_id.startswith(":"):
                try:
                    positions[junction_id] = (float(attributes.get("x", "0")), float(attributes.get("y", "0")))
                except ValueError:
                    pass
        if view is not None and error is None:
            try:
                view.add(element, stream.root)
            except Exception as exc:  # noqa: BLE001 - any error of sumolib's load blocks the derivation.
                error = exc
    nodes = None
    if view is not None and error is None:
        try:
            view.finish(stream.root)
            nodes = _controlled_nodes_by_tls(view)
        except Exception as exc:  # noqa: BLE001 - any error of sumolib's load blocks the derivation.
            error = exc
    return {
        "counts": counts,
        "positions": positions,
        "tl_logics": tl_logics,
        "controlled_nodes": nodes,
        "controlled_nodes_error": error,
    }


def _spatially_prune_representatives(
    representative_node_ids: list[str],
    positions: Mapping[str, tuple[float, float]],
    join_dist_m: float,
) -> tuple[list[str], list[dict[str, Any]]]:
    kept: list[str] = []
    pruned: list[dict[str, Any]] = []
    max_distance_sq = join_dist_m * join_dist_m
    for node_id in representative_node_ids:
        position = positions.get(node_id)
        matched_kept = ""
        matched_distance_sq = 0.0
        if position is not None:
            for kept_id in kept:
                kept_position = positions.get(kept_id)
                if kept_position is None:
                    continue
                distance_sq = (position[0] - kept_position[0]) ** 2 + (position[1] - kept_position[1]) ** 2
                if distance_sq <= max_distance_sq:
                    matched_kept = kept_id
                    matched_distance_sq = distance_sq
                    break
        if matched_kept:
            pruned.append(
                {
                    "representative_node_id": node_id,
                    "kept_representative_node_id": matched_kept,
                    "distance_m": round(matched_distance_sq**0.5, 2),
                }
            )
        else:
            kept.append(node_id)
    return kept, pruned


def _write_representatives_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["cluster_id", "representative_node_id", "tls_ids", "tls_count", "google_maps_url"],
        )
        writer.writeheader()
        writer.writerows(rows)


def _tls_counts(net_file: Path) -> dict[str, int]:
    counts = {
        "tls_aggregated_traffic_light_junction_count": 0,
        "tls_aggregated_tl_logic_count": 0,
        "tls_aggregated_controlled_connection_count": 0,
        "tls_aggregated_tl_connection_missing_linkindex_count": 0,
    }
    for element in DirectChildren(binary_blocks(net_file)):
        if element.tag == "junction" and element.attrib.get("type") == "traffic_light":
            counts["tls_aggregated_traffic_light_junction_count"] += 1
        elif element.tag == "tlLogic":
            counts["tls_aggregated_tl_logic_count"] += 1
        elif element.tag == "connection" and element.attrib.get("tl"):
            if element.attrib.get("linkIndex"):
                counts["tls_aggregated_controlled_connection_count"] += 1
            else:
                counts["tls_aggregated_tl_connection_missing_linkindex_count"] += 1
    return counts


def _preserve_compatible_tls_programs(
    source_net_file: Path,
    variant_file: Path,
    representatives: list[Mapping[str, str]],
    *,
    source_logics: Mapping[str, ET.Element] | None = None,
) -> dict[str, Any]:
    """Put a compatible source program in place of each representative's rebuilt tlLogic.

    Both networks are streamed: only tlLogic elements are kept, and the variant is rewritten one top-level element
    at a time with the bytes ``ET.indent`` and ``ElementTree.write`` give the edited tree. ``source_logics`` are
    the source tlLogic elements by id when the caller has already read them.
    """
    source_by_id = (
        source_logics
        if source_logics is not None
        else _read_source_network(source_net_file, controlled_nodes=False)["tl_logics"]
    )
    target_by_id: dict[str, tuple[int, ET.Element]] = {}
    for index, element in enumerate(DirectChildren(binary_blocks(variant_file))):
        if element.tag == "tlLogic" and element.attrib.get("id"):
            target_by_id[element.attrib["id"]] = (index, element)
    replacements: dict[int, ET.Element] = {}
    preserved = 0
    skipped: list[dict[str, str]] = []
    for row in representatives:
        target_id = str(row.get("representative_node_id", ""))
        entry = target_by_id.get(target_id)
        if entry is None:
            skipped.append({"representative_node_id": target_id, "reason": "missing_target_tllogic"})
            continue
        index, target = entry
        source = next(
            (
                source_by_id[tls_id]
                for tls_id in _split_tls_ids(str(row.get("tls_ids", "")))
                if tls_id in source_by_id and _tls_program_compatible(source_by_id[tls_id], target)
            ),
            None,
        )
        if source is None:
            skipped.append({"representative_node_id": target_id, "reason": "no_compatible_source_tllogic"})
            continue
        if index in replacements:
            # The tree version looks the replaced element up again and fails.
            raise ValueError(f"{target!r} is not in list")
        replacement = ET.Element("tlLogic", dict(source.attrib))
        replacement.set("id", target_id)
        for child in source:
            replacement.append(copy.deepcopy(child))
        replacements[index] = replacement
        preserved += 1
    if preserved:
        rewrite_indented(variant_file, lambda index, element: replacements.get(index, element))
    return {
        "tls_program_preserved_count": preserved,
        "tls_program_skipped_count": len(skipped),
        "tls_program_skips": skipped,
    }


def _tls_program_compatible(source: ET.Element, target: ET.Element) -> bool:
    source_lengths = {len(phase.attrib.get("state", "")) for phase in source.findall("phase") if phase.attrib.get("state")}
    target_lengths = {len(phase.attrib.get("state", "")) for phase in target.findall("phase") if phase.attrib.get("state")}
    return bool(source_lengths) and source_lengths == target_lengths


def _demote_uncontrolled_tls_artifacts(net_file: Path) -> dict[str, Any]:
    """Demote traffic-light junctions without a controlled link and drop tlLogics without one.

    A first streamed pass collects junction ids and controlled links; the network is rewritten one top-level
    element at a time only when something changes, with the bytes ``ET.indent`` and ``ElementTree.write`` give.
    """
    junction_ids: set[str] = set()
    controlled_links: list[tuple[str, str]] = []
    traffic_light_junctions: list[tuple[int, str]] = []
    tl_logics: list[tuple[int, str]] = []
    for index, element in enumerate(DirectChildren(binary_blocks(net_file))):
        attributes = element.attrib
        if element.tag == "junction":
            junction_id = attributes.get("id", "")
            if junction_id and not junction_id.startswith(":"):
                junction_ids.add(junction_id)
            if attributes.get("type") == "traffic_light":
                traffic_light_junctions.append((index, junction_id))
        elif element.tag == "connection":
            tl_id = attributes.get("tl", "")
            if tl_id and attributes.get("linkIndex"):
                controlled_links.append((tl_id, attributes.get("via", "")))
        elif element.tag == "tlLogic":
            tl_logics.append((index, attributes.get("id", "")))
    controlled_junctions: set[str] = set()
    controlled_tls_ids: set[str] = set()
    for tl_id, via in controlled_links:
        controlled_tls_ids.add(tl_id)
        junction_id = _link_junction_id(tl_id, via, junction_ids)
        if junction_id:
            controlled_junctions.add(junction_id)
    demoted_at = {index: junction_id for index, junction_id in traffic_light_junctions if junction_id not in controlled_junctions}
    removed_at = {index: tl_id for index, tl_id in tl_logics if tl_id not in controlled_tls_ids}
    demoted = list(demoted_at.values())
    removed_tllogics = list(removed_at.values())

    def edit(index: int, element: ET.Element) -> ET.Element | None:
        if index in removed_at:
            return None
        if index in demoted_at:
            element.set("type", "priority")
        return element

    if demoted or removed_tllogics:
        rewrite_indented(net_file, edit)
    return {
        "tls_orphan_traffic_light_junction_demoted_count": len(demoted),
        "tls_orphan_traffic_light_junction_demoted_ids": sorted(demoted),
        "tls_uncontrolled_tllogic_removed_count": len(removed_tllogics),
        "tls_uncontrolled_tllogic_removed_ids": sorted(removed_tllogics),
    }


def _link_junction_id(tl_id: str, via: str, junction_ids: set[str]) -> str:
    """The longest junction id that the via lane names (``:<junction>_...``), else the controller id if it is one."""
    if via.startswith(":"):
        lane_id = via[1:]
        if lane_id in junction_ids:
            return lane_id
        end = len(lane_id)
        while (end := lane_id.rfind("_", 0, end)) >= 0:
            if lane_id[:end] in junction_ids:
                return lane_id[:end]
    return tl_id if tl_id in junction_ids else ""


def _empty_tls_orphan_cleanup() -> dict[str, Any]:
    return {
        "tls_orphan_traffic_light_junction_demoted_count": 0,
        "tls_orphan_traffic_light_junction_demoted_ids": [],
        "tls_uncontrolled_tllogic_removed_count": 0,
        "tls_uncontrolled_tllogic_removed_ids": [],
    }


def _empty_preservation() -> dict[str, Any]:
    return {"tls_program_preserved_count": 0, "tls_program_skipped_count": 0, "tls_program_skips": []}


def _tls_connection_preservation(source_counts: Mapping[str, int], variant_counts: Mapping[str, int]) -> dict[str, int | str]:
    source_controlled = int(source_counts.get("source_tls_controlled_connection_count", 0) or 0)
    variant_controlled = int(variant_counts.get("tls_aggregated_controlled_connection_count", 0) or 0)
    regression = max(0, source_controlled - variant_controlled)
    return {
        "tls_controlled_connection_preservation_status": "fail" if regression else "pass",
        "tls_controlled_connection_regression_count": regression,
    }


def _short_output_path(output_dir: Path, prefix: str, suffix: str) -> Path:
    candidate = output_dir / f"{prefix}{suffix}"
    if len(str(candidate.resolve())) < 239:
        return candidate
    digest = hashlib.sha1(prefix.encode("utf-8")).hexdigest()[:10]
    return output_dir / f"p_{digest}{suffix}"


def _int_field(report: Mapping[str, Any], key: str) -> int:
    try:
        return int(report.get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0


def _result_to_dict(result: Any) -> dict[str, Any]:
    return command_result_dict(result, unknown="raise")


def _failure(error: str) -> dict[str, Any]:
    return {
        "status": "fail",
        "claim_status": "construction-invalid",
        "tls_aggregation_status": "failed",
        "error": error,
        "warnings": [error],
    }
