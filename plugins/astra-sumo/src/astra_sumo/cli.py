"""Small argparse-based ASTRA command line interface.

The CLI is intentionally a thin entry layer over the same business functions
used by the MCP tools.  It does not call the MCP server and the MCP server does
not spawn this CLI.
"""

from __future__ import annotations

import argparse
import codecs
import json
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import anyio

from .server import create_server
from .mcp_contract_tools import (
    AstraToolResult,
    astra_config_inspect,
    astra_demand_audit,
    astra_intersection_classify,
    astra_netedit_close,
    astra_netedit_observe,
    astra_netedit_open,
    astra_network_audit,
    astra_network_compare,
    astra_network_import_matsim,
    astra_place_resolve,
    astra_preflight,
    astra_review_create,
    astra_run_compare,
    astra_signal_classify,
)
from .tools.osm_tools import sumo_network_routeability_audit
from .core.movement_routeability import run_candidate_movement_probes
from .core.hamburg.hamburg_aerial_movement import build_hamburg_aerial_corridor_plan
from .core.hamburg.hamburg_aerial_corridor_candidate import (
    build_hamburg_aerial_combined_candidate,
)
from .core.hamburg.hamburg_aerial_signal import (
    build_hamburg_aerial_signal_binding,
    build_protected_signal_candidate_from_request,
)
from .core.hamburg.hamburg_aerial_count import build_hamburg_aerial_count_binding
from .core.hamburg.hamburg_aerial_demand import generate_hamburg_aerial_demand
from .core.hamburg.hamburg_lane_connection_repair import (
    build_hamburg_lane_connection_repair,
)


_WORKFLOW_TOOL_NAMES = (
    "hamburg_corridor_bind_tls_clusters",
    "hamburg_corridor_select",
    "sumo_run_config",
    "sumo_run_minimal_smoke",
    "sumo_collect_evidence",
    "sumo_osm_build_network",
    "sumo_osm_cleanup_workflow",
    "sumo_tls_audit",
    "sumo_tls_multisource_review",
    "sumo_network_connected_core",
    "sumo_network_routeability_probe",
    "sumo_network_routeability_audit",
    "sumo_network_connection_mode_audit",
    "sumo_network_connection_mode_calibration",
    "sumo_network_exact_semantic_regression_audit",
    "sumo_network_overlapping_junction_audit",
    "sumo_network_reference_join_audit",
    "sumo_network_reference_hierarchy_audit",
    "sumo_network_reference_scope_audit",
    "sumo_network_tls_warning_parity",
    "sumo_network_surface_overlap_audit",
    "sumo_network_surface_overlap_comparison",
    "sumo_network_junction_aggregation_variant",
    "sumo_network_scope_pruning_variant",
    "sumo_network_corridor_geometry_simplification_variant",
    "sumo_network_corridor_edit_ledger",
    "sumo_network_corridor_materialize_variant",
    "sumo_network_corridor_candidate_gates",
    "sumo_network_teacher_corridor_comparison",
    "sumo_network_tls_reference_cleanup_variant",
    "sumo_network_standard_nema_phase_binding",
    "sumo_network_teacher_guided_junction_variant",
    "sumo_network_teacher_guided_repair_queue",
    "sumo_network_tls_aggregation_variant",
    "sumo_intersection_model",
    "sumo_intersection_clean",
    "sumo_intersection_validate",
    "sumo_nema_four_way_reference_workflow",
    "sumo_intersection_scene_workflow",
    "sumo_road_semantic_bridge",
    "sumo_intersection_road_sumo_bind",
    "sumo_detector_route_support",
    "sumo_detector_count_constraints",
    "sumo_detector_route_sampler_calibrate",
    "sumo_hamburg_sandtorkai_digital_twin",
    "sumo_hamburg_named_count_scope",
    "sumo_hamburg_count_station_inventory",
    "sumo_hamburg_named_detector_bindings",
    "sumo_hamburg_sandtorkai_signal_observations",
    "sumo_hamburg_sandtorkai_named_replay",
    "sumo_hamburg_sandtorkai_execution_plan",
    "sumo_hamburg_2394_archetype_classify",
    "sumo_hamburg_2394_compound_geometry_first_pass",
    "sumo_hamburg_2394_tls_topology_materialize",
    "sumo_hamburg_sandtorkai_corridor_geometry_materialize",
    "sumo_hamburg_sandtorkai_mainline_scope_materialize",
    "sumo_hamburg_sandtorkai_corridor_tls_materialize",
    "sumo_hamburg_cached_detector_demand",
    "sumo_hamburg_corridor_candidate_detector_demand",
    "sumo_hamburg_corridor_candidate_map_bindings",
    "sumo_hamburg_corridor_candidate_signal_bindings",
    "sumo_hamburg_sandtorkai_corridor_candidate_package",
    "sumo_hamburg_sandtorkai_geometry_safe_digital_twin",
    "sumo_hamburg_official_tls_rebuild",
    "sumo_digital_twin_replay_validate",
)

def _exit_code(result: AstraToolResult | dict[str, Any]) -> int:
    status = result.get("status") if isinstance(result, dict) else result.status
    if not isinstance(status, str) or not status.strip():
        return 3
    status = status.strip().lower()
    if status in {"pass", "ok", "success", "complete", "ready", "measured", "no_effect"}:
        return 0
    if status in {"error", "fail", "failed", "invalid", "timeout"} or (
        status.startswith("blocked")
        or status.endswith(("_error", "-error", "_failed", "-failed"))
    ):
        return 3
    return 1


_JSON_CHUNK_SIZE = 1 << 20


def _print_json(result: dict[str, Any]) -> None:
    """Print ``json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)`` without building the string.

    A city workflow result is about a gigabyte of JSON. It is encoded into a temporary file and copied to stdout,
    so a result that cannot be serialized still prints nothing. Before the copy every character is encoded as
    stdout encodes it, so a result stdout cannot encode also prints nothing, as ``print`` of the whole string.
    """
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="surrogatepass", newline="") as spool:
        json.dump(result, spool, ensure_ascii=False, indent=2, sort_keys=True)
        if sys.stdout is None:  # print writes nothing without a stdout
            return
        encoding = getattr(sys.stdout, "encoding", None)
        if encoding:
            encoder = codecs.getincrementalencoder(encoding)(getattr(sys.stdout, "errors", None) or "strict")
            spool.seek(0)
            while chunk := spool.read(_JSON_CHUNK_SIZE):
                encoder.encode(chunk)
            encoder.encode("", final=True)
        spool.seek(0)
        shutil.copyfileobj(spool, sys.stdout)
    print()


def _emit(result: AstraToolResult | dict[str, Any], *, json_output: bool) -> int:
    if json_output:
        if isinstance(result, AstraToolResult):
            print(result.model_dump_json(indent=2))
        else:
            _print_json(result)
    else:
        if isinstance(result, AstraToolResult):
            print(f"{result.status}: {result.summary}")
            if result.next_actions:
                for action in result.next_actions:
                    print(f"next: {action}")
        else:
            print(str(result))
    return _exit_code(result)


def _add_output_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit a structured JSON result.",
    )


# The stages of the product that take a JSON request file: the object's keys are the function's keyword arguments.
# (command, subcommand) -> (module, function, help)
_REQUEST_COMMANDS: dict[tuple[str, str | None], tuple[str, str, str]] = {
    ("build", None): ("astra_sumo.tools.osm_tools", "sumo_osm_cleanup_workflow",
                      "Build a reviewable SUMO network of an area from OpenStreetMap."),
    ("calibrate", "route-support"): ("astra_sumo.tools.demand_tools", "sumo_detector_route_support",
                                     "Check that every active detector lies on a candidate route."),
    ("calibrate", "count-constraints"): ("astra_sumo.tools.demand_tools", "sumo_detector_count_constraints",
                                         "Turn observed counts of complete cross-sections into edge constraints."),
    ("calibrate", "fit"): ("astra_sumo.tools.digital_twin_tools", "sumo_detector_route_sampler_calibrate",
                           "Fit demand to the count constraints with SUMO's routeSampler."),
    ("twin", "replay"): ("astra_sumo.tools.digital_twin_tools", "sumo_digital_twin_replay_validate",
                         "Replay demand against observed signal states and compare the detector counts."),
    ("run", "config"): ("astra_sumo.tools.run_tools", "sumo_run_config", "Run one .sumocfg with captured output."),
}


def _add_request_commands(subparsers: Any, existing: dict[str, Any]) -> None:
    """Register the request-file commands; ``existing`` holds subcommand groups that are already there."""
    groups: dict[str, Any] = dict(existing)
    for (command, subcommand), (_module, _function, description) in _REQUEST_COMMANDS.items():
        if subcommand is None:
            parser = subparsers.add_parser(command, help=description)
        else:
            if command not in groups:
                group = subparsers.add_parser(command, help=f"{command.capitalize()} stage of the product.")
                groups[command] = group.add_subparsers(dest=f"{command}_command", required=True)
            parser = groups[command].add_parser(subcommand, help=description)
        parser.add_argument("request_file")
        _add_output_argument(parser)


def _request_command(args: argparse.Namespace) -> tuple[str, str] | None:
    key = (args.command, getattr(args, f"{args.command}_command", None))
    entry = _REQUEST_COMMANDS.get(key)
    return None if entry is None else (entry[0], entry[1])


def _load_request(path: str) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("workflow request must be a JSON object")
    return payload


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="astra")
    parser.add_argument("--json", action="store_true", help="Emit a structured JSON result for every subcommand.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight = subparsers.add_parser("preflight", help="Check Python, SUMO, and ASTRA environment.")
    _add_output_argument(preflight)

    config = subparsers.add_parser("config", help="Inspect config pairs.")
    config_sub = config.add_subparsers(dest="config_command", required=True)
    inspect = config_sub.add_parser("inspect", help="Inspect a baseline and variant .sumocfg pair.")
    inspect.add_argument("baseline_config")
    inspect.add_argument("variant_config")
    _add_output_argument(inspect)

    run = subparsers.add_parser("run", help="Run bounded SUMO comparisons.")
    run_sub = run.add_subparsers(dest="run_command", required=True)
    compare = run_sub.add_parser("compare", help="Compare baseline and variant outputs.")
    compare.add_argument("--baseline-summary")
    compare.add_argument("--baseline-tripinfo")
    compare.add_argument("--variant-summary")
    compare.add_argument("--variant-tripinfo")
    _add_output_argument(compare)

    place = subparsers.add_parser("place", help="Resolve OSM places.")
    place_sub = place.add_subparsers(dest="place_command", required=True)
    resolve = place_sub.add_parser("resolve", help="Resolve a place name to a candidate OSM area.")
    resolve.add_argument("place_name")
    resolve.add_argument("--limit", type=int, default=1)
    _add_output_argument(resolve)

    intersection = subparsers.add_parser("intersection", help="Intersection classification.")
    intersection_sub = intersection.add_subparsers(dest="intersection_command", required=True)
    classify = intersection_sub.add_parser("classify", help="Classify one local OSM intersection.")
    classify.add_argument("osm_file")
    classify.add_argument("seed_osm_node_id")
    classify.add_argument("--traffic-side", default="right", choices=("left", "right"))
    classify.add_argument("--road-network-evidence-file")
    _add_output_argument(classify)

    signal = subparsers.add_parser("signal", help="Signal inventory classification.")
    signal_sub = signal.add_subparsers(dest="signal_command", required=True)
    signal_classify = signal_sub.add_parser("classify", help="Classify one OCIT-C signal inventory.")
    signal_classify.add_argument("ocit_file")
    signal_classify.add_argument("--expected-node-id")
    _add_output_argument(signal_classify)

    network = subparsers.add_parser("network", help="Network audits and comparisons.")
    network_sub = network.add_subparsers(dest="network_command", required=True)
    audit = network_sub.add_parser("audit", help="Audit one local SUMO network.")
    audit.add_argument("net_file")
    audit.add_argument("output_dir")
    audit.add_argument("--profile", default="standard", choices=("quick", "standard"))
    audit.add_argument("--prefix", default="network_audit")
    _add_output_argument(audit)
    network_compare = network_sub.add_parser("compare", help="Compare source and candidate networks.")
    network_compare.add_argument("source_net_file")
    network_compare.add_argument("candidate_net_file")
    network_compare.add_argument("output_dir")
    network_compare.add_argument("--prefix", default="network_compare")
    _add_output_argument(network_compare)
    road_selection = network_sub.add_parser("select-roads", help="Select main roads with necessary approaches and traffic boundaries.")
    road_selection.add_argument("net_file")
    road_selection.add_argument("output_dir")
    road_selection.add_argument("--keep-tier", choices=("major", "collector", "local"), default="major")
    road_selection.add_argument("--protect-edge-id", action="append", default=[])
    road_selection.add_argument("--protect-way-id", action="append", default=[])
    road_selection.add_argument("--vehicle-class", default="passenger")
    road_selection.add_argument("--entry-min-lane-length", type=float, default=None)
    road_selection.add_argument("--netconvert-binary", default="netconvert")
    road_selection.add_argument("--sumo-binary", default="sumo")
    _add_output_argument(road_selection)
    calibration = network_sub.add_parser("calibrate", help="Measure a network against dated road facts.")
    calibration.add_argument("net_file")
    calibration.add_argument("facts_file")
    calibration.add_argument("output_file")
    calibration.add_argument("--parent-net-file")
    calibration.add_argument("--mode", choices=("explore", "release"), default="explore")
    _add_output_argument(calibration)
    effect_review = network_sub.add_parser("review-effects", help="Order traffic findings by model effect and evidence.")
    effect_review.add_argument("net_file")
    effect_review.add_argument("output_dir")
    effect_review.add_argument("--parent-net-file")
    effect_review.add_argument("--vehicle-class", default="passenger")
    _add_output_argument(effect_review)
    verify_edit = network_sub.add_parser("verify-edit", help="Build and check one typed road edit in explore or release mode.")
    verify_edit.add_argument("ledger_file")
    verify_edit.add_argument("output_dir")
    verify_edit.add_argument("--netconvert-binary", default="netconvert")
    verify_edit.add_argument("--mode", choices=("explore", "release"), default="explore")
    verify_edit.add_argument("--facts-file", help="Measure the source and candidate against the same road facts.")
    _add_output_argument(verify_edit)
    references = network_sub.add_parser("reference-corpus", help="Prepare public network targets for daily development.")
    references.add_argument("catalog_file")
    references.add_argument("cache_dir")
    references.add_argument("output_dir")
    references.add_argument("--netconvert-binary", default="netconvert")
    _add_output_argument(references)
    reference_check = network_sub.add_parser("reference-check", help="Compare node grouping with a published model.")
    reference_check.add_argument("dataset_file")
    reference_check.add_argument("request_file")
    reference_check.add_argument("output_file")
    _add_output_argument(reference_check)
    compare_reference = network_sub.add_parser(
        "compare-reference", help="Compare a built network with a reference network of the same area.")
    compare_reference.add_argument("net_file")
    compare_reference.add_argument("reference_net_file")
    compare_reference.add_argument("output_dir")
    compare_reference.add_argument("--bbox", default=None, help="Clip the reference to west,south,east,north first.")
    compare_reference.add_argument("--netconvert-binary", default="netconvert")
    _add_output_argument(compare_reference)
    parking = network_sub.add_parser("parking-facilities", help="Recognize parking buildings and preserve their detailed roads.")
    parking.add_argument("net_file")
    parking.add_argument("osm_file")
    parking.add_argument("output_dir")
    parking.add_argument("--expected-net-sha256", required=True)
    parking.add_argument("--expected-osm-sha256", required=True)
    _add_output_argument(parking)
    routeability = network_sub.add_parser(
        "routeability",
        help="Run the long completion-aware SUMO routeability audit outside MCP.",
    )
    routeability.add_argument("net_file")
    routeability.add_argument("output_dir")
    routeability.add_argument("--prefix", default="routeability_audit")
    routeability.add_argument("--vehicle-count", type=int, default=100)
    routeability.add_argument("--seed", type=int, default=42)
    routeability.add_argument("--initial-end", type=int, default=300)
    routeability.add_argument("--max-end", type=int, default=2400)
    routeability.add_argument("--timeout-seconds", type=float, default=240.0)
    _add_output_argument(routeability)
    import_matsim = network_sub.add_parser(
        "import-matsim",
        help="Import a MATSim network_v2 file into SUMO without losing a value, with a roundtrip check.",
    )
    import_matsim.add_argument("network_file")
    import_matsim.add_argument("output_dir", help="New or empty output directory.")
    import_matsim.add_argument("--name", default="network", help="File stem for the generated files.")
    import_matsim.add_argument("--boundary", help="GeoJSON polygon to cut the network to.")
    import_matsim.add_argument("--boundary-crs", default="EPSG:4326")
    import_matsim.add_argument(
        "--rule", choices=("touch", "inside"), default="touch",
        help="touch: a node inside or the segment crosses the boundary; inside: both nodes inside.",
    )
    import_matsim.add_argument("--exclude-modes", help="Comma list, e.g. pt: drop links whose modes are all listed.")
    import_matsim.add_argument("--network-crs", help="CRS when the network has no coordinateReferenceSystem.")
    import_matsim.add_argument("--mode-map", help="JSON {matsim_mode: [SUMO vClass, ...]} overriding defaults.")
    import_matsim.add_argument("--internal-links", action="store_true", help="Build junction-internal lanes.")
    import_matsim.add_argument("--roundabouts-guess", action="store_true", help="Let netconvert guess roundabouts.")
    _add_output_argument(import_matsim)
    boundary = network_sub.add_parser(
        "boundary-completeness",
        help="Classify every passenger entry and exit, count reachable pairs and load every boundary endpoint in SUMO.",
    )
    boundary.add_argument("net_file")
    boundary.add_argument("output_dir")
    boundary.add_argument("--bbox", help="W,S,E,N WGS84 cut of the network; without it the network extent is the cut.")
    boundary.add_argument("--prefix", default="boundary_completeness")
    boundary.add_argument("--margin-m", type=float, default=50.0)
    boundary.add_argument("--vehicles-per-entry", type=int, default=4)
    boundary.add_argument("--min-vehicles-per-exit", type=int, default=2)
    boundary.add_argument("--demand-seconds", type=int, default=1800)
    boundary.add_argument("--seed", type=int, default=42)
    boundary.add_argument("--static-only", action="store_true", help="Classify and count reachable pairs without SUMO.")
    boundary.add_argument("--timeout-seconds", type=float, default=900.0)
    _add_output_argument(boundary)
    replay = network_sub.add_parser(
        "load-replay", help="Replay one frozen trip file on several networks and compare what the same demand did.")
    replay.add_argument("trip_file")
    replay.add_argument("output_dir")
    replay.add_argument("--net", action="append", required=True, metavar="NAME=NET_FILE",
                        help="A network to replay on; repeat it. The first one is the reference of the comparison.")
    replay.add_argument("--seed", type=int, default=42)
    replay.add_argument("--initial-end", type=int, default=2700)
    replay.add_argument("--max-end", type=int, default=3600)
    replay.add_argument("--timeout-seconds", type=float, default=2400.0)
    _add_output_argument(replay)
    movements = network_sub.add_parser("movement-probes", help="Test every declared official movement through its full internal lane chain.")
    movements.add_argument("candidate_manifest")
    movements.add_argument("output_dir")
    movements.add_argument("--sumo-binary", default="sumo")
    movements.add_argument("--seed", type=int, default=104)
    movements.add_argument("--end", type=int, default=600)
    movements.add_argument("--timeout-seconds", type=float, default=120.0)
    _add_output_argument(movements)

    demand = subparsers.add_parser("demand", help="Demand and detector audits.")
    demand_sub = demand.add_subparsers(dest="demand_command", required=True)
    audit_counts = demand_sub.add_parser("audit", help="Compare expected and observed detector counts.")
    audit_counts.add_argument("expected_counts_csv")
    audit_counts.add_argument("detector_output_xml")
    audit_counts.add_argument("output_dir")
    audit_counts.add_argument("--prefix", default="demand_audit")
    _add_output_argument(audit_counts)

    review = subparsers.add_parser("review", help="Create review artifacts.")
    review_sub = review.add_subparsers(dest="review_command", required=True)
    render = review_sub.add_parser("render", help="Draw fixed Before/After views over bounded imagery or a registered screenshot.")
    render.add_argument("request_file")
    render.add_argument("output_dir")
    _add_output_argument(render)
    motion = review_sub.add_parser("motion", help="Draw one or two SUMO runs side by side from their FCD output as a GIF.")
    motion.add_argument("request_file")
    motion.add_argument("output_dir")
    _add_output_argument(motion)
    replay_motion = review_sub.add_parser(
        "replay-motion", help="Record a window of one or two networks of a load replay and draw them side by side.")
    replay_motion.add_argument("replay_report", help="load-replay.json of astra network load-replay")
    replay_motion.add_argument("output_dir")
    replay_motion.add_argument("--bbox", required=True, help="W,S,E,N WGS84 window to draw.")
    replay_motion.add_argument("--begin", type=int, required=True, help="First simulated second to draw.")
    replay_motion.add_argument("--end", type=int, required=True, help="Last simulated second to draw.")
    replay_motion.add_argument("--network", action="append", metavar="NAME",
                               help="A network of the report; repeat for a second panel. Default: the first two.")
    replay_motion.add_argument("--buildings", help="SUMO polygon file drawn under the lanes.")
    replay_motion.add_argument("--pixels-per-metre", type=float, default=1.5)
    replay_motion.add_argument("--no-signals", action="store_true", help="Record and draw no signal states.")
    replay_motion.add_argument("--timeout-seconds", type=float, default=1800.0)
    _add_output_argument(replay_motion)
    create = review_sub.add_parser("create", help="Create a network review HTML page.")
    create.add_argument("output_dir")
    create.add_argument("--net-file")
    create.add_argument("--title", default="SUMO Network Review")
    create.add_argument("--claim-status", default="diagnostic-demo")
    create.add_argument("--raw-net-file")
    create.add_argument("--connected-core-file")
    create.add_argument("--tls-review-file")
    create.add_argument("--topology-audit-report-file")
    create.add_argument("--junction-aggregation-report-file")
    create.add_argument("--routeability-audit-report-file")
    _add_output_argument(create)

    hamburg = subparsers.add_parser("hamburg", help="Hamburg official-data workflows.")
    hamburg_sub = hamburg.add_subparsers(dest="hamburg_command", required=True)
    topology = hamburg_sub.add_parser(
        "build-network",
        help="Rebuild and check a road network from OSM, MAP/KML, and aerial images without count calibration.",
    )
    topology.add_argument("request_file")
    topology.add_argument("output_dir")
    _add_output_argument(topology)
    road_uses = hamburg_sub.add_parser(
        "inspect-road-uses", help="Review local road-use evidence without changing the network.",
    )
    road_uses.add_argument("request_file")
    road_uses.add_argument("output_dir")
    _add_output_argument(road_uses)
    aerial_movements = hamburg_sub.add_parser(
        "aerial-movements",
        help="Select official or aerial-traced movement geometry from a hash-bound request.",
    )
    aerial_movements.add_argument("request_file")
    aerial_movements.add_argument("output_dir")
    _add_output_argument(aerial_movements)
    combined_aerial = hamburg_sub.add_parser(
        "combine-aerial-movements",
        help="Build and test a separate SUMO corridor candidate from selected movements.",
    )
    combined_aerial.add_argument("request_file")
    combined_aerial.add_argument("output_dir")
    _add_output_argument(combined_aerial)
    aerial_signals = hamburg_sub.add_parser(
        "bind-aerial-signals",
        help="Bind exact official primary-signal identities to an aerial candidate.",
    )
    aerial_signals.add_argument("request_file")
    aerial_signals.add_argument("output_dir")
    _add_output_argument(aerial_signals)
    protected_signals = hamburg_sub.add_parser(
        "build-protected-signals",
        help="Build a hash-bound protected-only signal candidate.",
    )
    protected_signals.add_argument("request_file")
    protected_signals.add_argument("output_dir")
    _add_output_argument(protected_signals)
    lane_repair = hamburg_sub.add_parser(
        "repair-lane-connections",
        help="Rebuild the reviewed Hamburg fanouts and diverge as a separate candidate.",
    )
    lane_repair.add_argument("source_net")
    lane_repair.add_argument("output_dir")
    lane_repair.add_argument("--connection-patch", help="Apply this explicit lane patch instead of the legacy LSA119 case repair.")
    lane_repair.add_argument("--patch-sha256", help="Expected SHA-256 of --connection-patch.")
    lane_repair.add_argument("--netconvert-binary", default="netconvert")
    lane_repair.add_argument("--sumo-binary", default="sumo")
    lane_repair.add_argument("--timeout-seconds", type=float, default=240.0)
    _add_output_argument(lane_repair)
    aerial_counts = hamburg_sub.add_parser(
        "bind-aerial-counts",
        help="Bind frozen official count fields to an aerial candidate.",
    )
    aerial_counts.add_argument("request_file")
    aerial_counts.add_argument("output_dir")
    _add_output_argument(aerial_counts)
    aerial_demand = hamburg_sub.add_parser(
        "generate-aerial-demand",
        help="Generate detector-constrained plausible demand for an aerial candidate.",
    )
    aerial_demand.add_argument("request_file")
    aerial_demand.add_argument("output_dir")
    _add_output_argument(aerial_demand)

    netedit = subparsers.add_parser("netedit", help="One-shot NetEdit review; multi-step editing uses persistent MCP.")
    netedit_sub = netedit.add_subparsers(dest="netedit_command", required=True)
    netedit_review = netedit_sub.add_parser("review", help="Open, capture, and close a diagnostic copy in one process.")
    netedit_review.add_argument("source_net_file")
    netedit_review.add_argument("output_dir")
    netedit_review.add_argument("expected_source_sha256")
    netedit_review.add_argument("--gui-settings-file")
    _add_output_argument(netedit_review)
    netedit_open = netedit_sub.add_parser("open", help="Open a hash-bound NetEdit review session.")
    netedit_open.add_argument("source_net_file")
    netedit_open.add_argument("candidate_net_file")
    netedit_open.add_argument("output_dir")
    netedit_open.add_argument("expected_source_sha256")
    netedit_open.add_argument("--gui-settings-file")
    netedit_open.add_argument("--selection-file")
    netedit_open.add_argument("--target-source-junction-ids", nargs="*")
    netedit_open.add_argument("--target-candidate-junction-ids", nargs="*")
    _add_output_argument(netedit_open)
    netedit_observe = netedit_sub.add_parser("observe", help="Observe the active NetEdit session.")
    netedit_observe.add_argument("session_id")
    netedit_observe.add_argument("--object-type", choices=("junction", "edge", "lane", "connection", "tlLogic"))
    netedit_observe.add_argument("--object-id")
    _add_output_argument(netedit_observe)
    netedit_act = netedit_sub.add_parser("act", help="Execute one whitelisted NetEdit action.")
    netedit_act.add_argument("session_id")
    netedit_act.add_argument("action")
    netedit_act.add_argument("expected_screenshot_sha256")
    netedit_act.add_argument("--x", type=int)
    netedit_act.add_argument("--y", type=int)
    netedit_act.add_argument("--to-x", type=int)
    netedit_act.add_argument("--to-y", type=int)
    _add_output_argument(netedit_act)
    netedit_close = netedit_sub.add_parser(
        "close",
        help="Finalize or abort the active NetEdit session.",
    )
    netedit_close.add_argument("session_id")
    netedit_close.add_argument("--mode", choices=("finalize", "abort"), required=True)
    netedit_close.add_argument("--expected-screenshot-sha256")
    netedit_close.add_argument("--reason")
    _add_output_argument(netedit_close)

    _add_request_commands(subparsers, {"run": run_sub})
    workflow = subparsers.add_parser(
        "workflow",
        help="Run an allowlisted long or specialized workflow from a JSON request file.",
    )
    workflow.add_argument("tool", choices=(*_WORKFLOW_TOOL_NAMES, 'selected'), metavar="TOOL")
    workflow.add_argument("request_file")
    workflow.add_argument('--execute', action='store_true', help='Execute a validated model selection; selected mode otherwise only checks readiness.')
    _add_output_argument(workflow)
    catalog = subparsers.add_parser('workflows', help='List scenarios and real workflow/function inputs for host-LLM selection.')
    catalog.add_argument('--scenario', help='Show one scenario by its registered ID.')
    _add_output_argument(catalog)

    mcp = subparsers.add_parser("mcp", help="Run the ASTRA MCP server.")
    mcp_sub = mcp.add_subparsers(dest="mcp_command", required=True)
    serve = mcp_sub.add_parser("serve", help="Start the stdio MCP server.")
    serve.add_argument("--profile", choices=("legacy", "default", "netedit"), default="default")

    return parser


def _dispatch(args: argparse.Namespace) -> int:
    json_output = bool(getattr(args, "json", False))

    request_command = _request_command(args)
    if request_command is not None:
        import importlib

        function = getattr(importlib.import_module(request_command[0]), request_command[1])
        return _emit(function(**_load_request(args.request_file)), json_output=json_output)
    if args.command == "preflight":
        return _emit(astra_preflight(), json_output=json_output)
    if args.command == "config" and args.config_command == "inspect":
        return _emit(
            astra_config_inspect(args.baseline_config, args.variant_config),
            json_output=json_output,
        )
    if args.command == "run" and args.run_command == "compare":
        return _emit(
            astra_run_compare(
                baseline_summary=args.baseline_summary,
                baseline_tripinfo=args.baseline_tripinfo,
                variant_summary=args.variant_summary,
                variant_tripinfo=args.variant_tripinfo,
            ),
            json_output=json_output,
        )
    if args.command == "place" and args.place_command == "resolve":
        return _emit(astra_place_resolve(args.place_name, limit=args.limit), json_output=json_output)
    if args.command == "intersection" and args.intersection_command == "classify":
        return _emit(
            astra_intersection_classify(
                args.osm_file,
                args.seed_osm_node_id,
                traffic_side=args.traffic_side,
                road_network_evidence_file=args.road_network_evidence_file,
            ),
            json_output=json_output,
        )
    if args.command == "signal" and args.signal_command == "classify":
        return _emit(
            astra_signal_classify(args.ocit_file, expected_node_id=args.expected_node_id),
            json_output=json_output,
        )
    if args.command == "network" and args.network_command == "audit":
        return _emit(
            astra_network_audit(
                args.net_file,
                args.output_dir,
                profile=args.profile,
                prefix=args.prefix,
            ),
            json_output=json_output,
        )
    if args.command == "network" and args.network_command == "compare":
        return _emit(
            astra_network_compare(
                args.source_net_file,
                args.candidate_net_file,
                args.output_dir,
                prefix=args.prefix,
            ),
            json_output=json_output,
        )
    if args.command == "network" and args.network_command == "import-matsim":
        return _emit(
            astra_network_import_matsim(
                args.network_file,
                args.output_dir,
                name=args.name,
                boundary_file=args.boundary,
                boundary_crs=args.boundary_crs,
                rule=args.rule,
                exclude_modes=args.exclude_modes.split(",") if args.exclude_modes else None,
                network_crs=args.network_crs,
                mode_map_file=args.mode_map,
                internal_links=args.internal_links,
                roundabouts_guess=args.roundabouts_guess,
            ),
            json_output=json_output,
        )
    if args.command == "network" and args.network_command == "reference-corpus":
        from .core.public_reference_corpus import build_public_reference_corpus

        return _emit(build_public_reference_corpus(catalog_file=args.catalog_file, cache_dir=args.cache_dir,
            output_dir=args.output_dir, netconvert_binary=args.netconvert_binary), json_output=json_output)
    if args.command == "network" and args.network_command == "reference-check":
        from .core.public_reference_corpus import compare_public_reference

        return _emit(compare_public_reference(dataset_file=args.dataset_file, request_file=args.request_file,
            output_file=args.output_file), json_output=json_output)
    if args.command == "network" and args.network_command == "compare-reference":
        from .core.reference.reference_comparison import compare_with_reference

        return _emit(compare_with_reference(net_file=Path(args.net_file), reference_net_file=Path(args.reference_net_file),
            output_dir=Path(args.output_dir), bbox=args.bbox, netconvert_binary=args.netconvert_binary),
            json_output=json_output)
    if args.command == "network" and args.network_command == "parking-facilities":
        from .core.parking_facilities import build_parking_facility_model

        return _emit(build_parking_facility_model(net_file=args.net_file, osm_file=args.osm_file,
            output_dir=args.output_dir, expected_net_sha256=args.expected_net_sha256,
            expected_osm_sha256=args.expected_osm_sha256), json_output=json_output)
    if args.command == "network" and args.network_command == "verify-edit":
        from .core.network.network_edit_applicability import verify_network_edit

        return _emit(verify_network_edit(ledger_file=args.ledger_file, output_dir=args.output_dir,
            netconvert_binary=args.netconvert_binary, mode=args.mode, facts_file=args.facts_file), json_output=json_output)
    if args.command == "network" and args.network_command == "select-roads":
        from .core.road.road_hierarchy import build_road_hierarchy_variant

        return _emit(build_road_hierarchy_variant(net_file=args.net_file, output_dir=args.output_dir,
            keep_tier=args.keep_tier, protected_edge_ids=args.protect_edge_id, protected_way_ids=args.protect_way_id,
            vehicle_class=args.vehicle_class, netconvert_binary=args.netconvert_binary, sumo_binary=args.sumo_binary,
            entry_min_lane_length_m=args.entry_min_lane_length),
            json_output=json_output)
    if args.command == "network" and args.network_command == "review-effects":
        from .core.traffic_effect_review import build_network_traffic_effect_review

        return _emit(build_network_traffic_effect_review(net_file=args.net_file, output_dir=args.output_dir,
            parent_net_file=args.parent_net_file, vehicle_class=args.vehicle_class), json_output=json_output)
    if args.command == "network" and args.network_command == "calibrate":
        from .core.network_calibration import evaluate_network_calibration

        return _emit(
            evaluate_network_calibration(net_file=args.net_file, facts_file=args.facts_file,
                                         output_file=args.output_file, parent_net_file=args.parent_net_file, mode=args.mode),
            json_output=json_output,
        )
    if args.command == "network" and args.network_command == "movement-probes":
        return _emit(
            run_candidate_movement_probes(candidate_manifest=args.candidate_manifest, output_dir=args.output_dir,
                sumo_binary=args.sumo_binary, seed=args.seed, end_time_s=args.end, timeout_seconds=args.timeout_seconds),
            json_output=json_output,
        )
    if args.command == "network" and args.network_command == "routeability":
        return _emit(
            sumo_network_routeability_audit(
                net_file=args.net_file,
                output_dir=args.output_dir,
                prefix=args.prefix,
                vehicle_count=args.vehicle_count,
                seed=args.seed,
                initial_end=args.initial_end,
                max_end=args.max_end,
                timeout_seconds=args.timeout_seconds,
            ),
            json_output=json_output,
        )
    if args.command == "network" and args.network_command == "boundary-completeness":
        from .core.boundary_completeness import run_boundary_completeness_audit

        return _emit(run_boundary_completeness_audit(net_file=Path(args.net_file), output_dir=Path(args.output_dir),
            prefix=args.prefix, boundary=args.bbox, margin_m=args.margin_m, vehicles_per_entry=args.vehicles_per_entry,
            min_vehicles_per_exit=args.min_vehicles_per_exit, demand_seconds=args.demand_seconds, seed=args.seed,
            run_simulation=not args.static_only, timeout_seconds=args.timeout_seconds), json_output=json_output)
    if args.command == "network" and args.network_command == "load-replay":
        from .core.load_replay import run_load_replay

        if any("=" not in item for item in args.net):
            raise ValueError("Give every network as NAME=NET_FILE.")
        return _emit(run_load_replay(trip_file=args.trip_file, networks=dict(item.split("=", 1) for item in args.net),
                                     output_dir=args.output_dir, seed=args.seed, initial_end=args.initial_end,
                                     max_end=args.max_end, timeout_seconds=args.timeout_seconds), json_output=json_output)
    if args.command == "demand" and args.demand_command == "audit":
        return _emit(
            astra_demand_audit(
                args.expected_counts_csv,
                args.detector_output_xml,
                args.output_dir,
                prefix=args.prefix,
            ),
            json_output=json_output,
        )
    if args.command == "review" and args.review_command == "render":
        from .core.network.network_aerial_review import render_network_aerial_review

        return _emit(render_network_aerial_review(request_file=args.request_file, output_dir=args.output_dir),
                     json_output=json_output)
    if args.command == "review" and args.review_command == "replay-motion":
        from .core.replay_motion import record_replay_motion

        return _emit(record_replay_motion(
            replay_report=args.replay_report, output_dir=args.output_dir, bbox=args.bbox, begin_s=args.begin,
            end_s=args.end, networks=args.network, buildings=args.buildings, pixels_per_metre=args.pixels_per_metre,
            signals=not args.no_signals, timeout_seconds=args.timeout_seconds), json_output=json_output)
    if args.command == "review" and args.review_command == "motion":
        from .core.motion_review import render_motion_review

        return _emit(render_motion_review(request_file=args.request_file, output_dir=args.output_dir),
                     json_output=json_output)
    if args.command == "review" and args.review_command == "create":
        return _emit(
            astra_review_create(
                args.output_dir,
                net_file=args.net_file,
                title=args.title,
                claim_status=args.claim_status,
                raw_net_file=args.raw_net_file,
                connected_core_file=args.connected_core_file,
                tls_review_file=args.tls_review_file,
                topology_audit_report_file=args.topology_audit_report_file,
                junction_aggregation_report_file=args.junction_aggregation_report_file,
                routeability_audit_report_file=args.routeability_audit_report_file,
            ),
            json_output=json_output,
        )
    if args.command == "netedit":
        if args.netedit_command != "review":
            return _emit({"status": "blocked", "error": "Multi-step NetEdit commands require a persistent MCP session. Use 'astra netedit review' for a one-shot CLI review."}, json_output=json_output)
        destination = Path(args.output_dir).resolve()
        if destination.exists():
            raise ValueError("Choose a new NetEdit review output directory.")
        opened = astra_netedit_open(args.source_net_file, str(destination / "candidate.net.xml"), str(destination),
                                    args.expected_source_sha256, gui_settings_file=args.gui_settings_file)
        if opened.status != "pass":
            return _emit(opened, json_output=json_output)
        session_id = opened.payload["session_id"]
        try:
            observed = astra_netedit_observe(session_id)
        finally:
            closed = astra_netedit_close(session_id, mode="abort", reason="one_shot_review_complete")
        if closed.status != "pass":
            return _emit(closed, json_output=json_output)
        if observed.status != "pass":
            return _emit(observed, json_output=json_output)
        return _emit({"status": "pass", "claim_status": "diagnostic-demo",
                      "summary": "Captured and closed the NetEdit review copy without saving edits.",
                      "observation": observed.model_dump(mode="json"), "close": closed.model_dump(mode="json")},
                     json_output=json_output)
    if args.command == 'workflows':
        from .core.workflow_catalog import get_workflow_catalog
        return _emit(get_workflow_catalog(args.scenario), json_output=json_output)
    if args.command == "workflow":
        if args.tool == 'selected':
            from .core.workflow_catalog import run_selected_workflow
            return _emit(run_selected_workflow(_load_request(args.request_file), execute=args.execute), json_output=json_output)
        if args.execute:
            raise ValueError('--execute is only used with workflow selected.')
        from .legacy_tools import WORKFLOW_TOOLS

        return _emit(
            WORKFLOW_TOOLS[args.tool](**_load_request(args.request_file)),
            json_output=json_output,
        )
    if args.command == "hamburg" and args.hamburg_command == "build-network":
        from .core.hamburg.hamburg_topology_workflow import build_hamburg_topology_workflow

        return _emit(
            build_hamburg_topology_workflow(request_file=args.request_file, output_dir=args.output_dir),
            json_output=json_output,
        )
    if args.command == "hamburg" and args.hamburg_command == "inspect-road-uses":
        from .core.hamburg.hamburg_road_use_review import build_hamburg_road_use_review

        return _emit(
            build_hamburg_road_use_review(request_file=args.request_file, output_dir=args.output_dir),
            json_output=json_output,
        )
    if args.command == "hamburg" and args.hamburg_command == "aerial-movements":
        return _emit(
            build_hamburg_aerial_corridor_plan(
                request_file=args.request_file,
                output_dir=args.output_dir,
            ),
            json_output=json_output,
        )
    if (
        args.command == "hamburg"
        and args.hamburg_command == "combine-aerial-movements"
    ):
        return _emit(
            build_hamburg_aerial_combined_candidate(
                request_file=args.request_file,
                output_dir=args.output_dir,
            ),
            json_output=json_output,
        )
    if args.command == "hamburg" and args.hamburg_command == "bind-aerial-signals":
        return _emit(
            build_hamburg_aerial_signal_binding(
                request_file=args.request_file,
                output_dir=args.output_dir,
            ),
            json_output=json_output,
        )
    if args.command == "hamburg" and args.hamburg_command == "build-protected-signals":
        return _emit(
            build_protected_signal_candidate_from_request(
                request_file=args.request_file,
                output_dir=args.output_dir,
            ),
            json_output=json_output,
        )
    if args.command == "hamburg" and args.hamburg_command == "repair-lane-connections":
        return _emit(
            build_hamburg_lane_connection_repair(
                source_net=args.source_net,
                output_dir=args.output_dir,
                connection_patch_file=args.connection_patch,
                expected_connection_patch_sha256=args.patch_sha256,
                netconvert_binary=args.netconvert_binary,
                sumo_binary=args.sumo_binary,
                timeout_seconds=args.timeout_seconds,
            ),
            json_output=json_output,
        )
    if args.command == "hamburg" and args.hamburg_command == "bind-aerial-counts":
        return _emit(
            build_hamburg_aerial_count_binding(
                request_file=args.request_file,
                output_dir=args.output_dir,
            ),
            json_output=json_output,
        )
    if args.command == "hamburg" and args.hamburg_command == "generate-aerial-demand":
        return _emit(
            generate_hamburg_aerial_demand(
                request_file=args.request_file,
                output_dir=args.output_dir,
            ),
            json_output=json_output,
        )
    if args.command == "mcp" and args.mcp_command == "serve":
        server = create_server(args.profile)

        async def _run() -> None:
            await server.run_stdio_async()

        anyio.run(_run)
        return 0

    parser = _build_parser()
    parser.print_help(sys.stderr)
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return _dispatch(args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary must not leak tracebacks.
        if getattr(args, "json", False):
            print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
