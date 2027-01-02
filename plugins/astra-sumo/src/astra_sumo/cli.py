"""Small argparse-based ASTRA command line interface.

The CLI is intentionally a thin entry layer over the same business functions
used by the MCP tools.  It does not call the MCP server and the MCP server does
not spawn this CLI.
"""

from __future__ import annotations

import argparse
import codecs
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .core.json_stream import write_json

if TYPE_CHECKING:
    from .core.output_mask import OutputMask
    from .mcp_contract_tools import AstraToolResult

# The mask between this command and the program that reads its output; None unless ASTRA_MASK_DIR is set.
_mask: OutputMask | None = None

# What the commands call, imported when a command first needs it: ``astra --help`` and a usage error start without
# the MCP SDK, the tool models, sumolib or pyproj, and every other command without the MCP SDK. The names are
# attributes of this module as before, so ``cli.astra_preflight`` can still be read and replaced.
_LAZY_NAMES = {
    "create_server": "astra_sumo.server",
    "AstraToolResult": "astra_sumo.mcp_contract_tools",
    "astra_config_inspect": "astra_sumo.mcp_contract_tools",
    "astra_demand_audit": "astra_sumo.mcp_contract_tools",
    "astra_netedit_close": "astra_sumo.mcp_contract_tools",
    "astra_netedit_observe": "astra_sumo.mcp_contract_tools",
    "astra_netedit_open": "astra_sumo.mcp_contract_tools",
    "astra_network_audit": "astra_sumo.mcp_contract_tools",
    "astra_network_compare": "astra_sumo.mcp_contract_tools",
    "astra_network_import_matsim": "astra_sumo.mcp_contract_tools",
    "astra_place_resolve": "astra_sumo.mcp_contract_tools",
    "astra_preflight": "astra_sumo.mcp_contract_tools",
    "astra_review_create": "astra_sumo.mcp_contract_tools",
    "astra_run_compare": "astra_sumo.mcp_contract_tools",
    "sumo_network_routeability_audit": "astra_sumo.tools.osm_tools",
}


def __getattr__(name: str) -> Any:
    module = _LAZY_NAMES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


def _lazy(name: str) -> Any:
    """The object ``name`` of _LAZY_NAMES; one set on this module, such as a test double, is used as it is."""
    try:
        return globals()[name]
    except KeyError:
        return __getattr__(name)


def _is_tool_result(result: Any) -> bool:
    # A request command returns a dict, which is never the tool model: no need to import the model for it.
    return not isinstance(result, dict) and isinstance(result, _lazy("AstraToolResult"))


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
        write_json(spool.write, result, ensure_ascii=False, indent=2, sort_keys=True)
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
    exit_code = _exit_code(result)
    if _mask is not None:
        result = _mask.mask_result(result)
    if json_output:
        if _is_tool_result(result):
            print(result.model_dump_json(indent=2))
        else:
            _print_json(result)
    else:
        if _is_tool_result(result):
            print(f"{result.status}: {result.summary}")
            if result.next_actions:
                for action in result.next_actions:
                    print(f"next: {action}")
        else:
            print(str(result))
    return exit_code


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
    ("source", "hamburg"): ("astra_sumo.tools.source_tools", "sumo_source_hamburg_tables",
                            "Fetch detector and count tables from Hamburg's open counting stations."),
    ("source", "hamburg-lane-counts"): ("astra_sumo.tools.source_tools", "sumo_source_hamburg_lane_tables",
                                        "Fetch detector and count tables from Hamburg's lane-level count fields."),
    ("source", "paris"): ("astra_sumo.tools.source_tools", "sumo_source_paris_tables",
                          "Fetch detector and count tables from Paris's open permanent counting loops."),
    ("source", "paris-cameras"): ("astra_sumo.tools.source_tools", "sumo_source_paris_camera_tables",
                                  "Fetch detector and count tables from Paris's thermal cameras."),
    ("source", "zurich"): ("astra_sumo.tools.source_tools", "sumo_source_zurich_tables",
                           "Write detector and count tables from a Stadt Zürich hourly count file."),
    ("source", "hamburg-volumes"): ("astra_sumo.tools.source_tools", "sumo_source_hamburg_volumes",
                                    "Fetch Hamburg's daily road volumes, modelled per segment and measured per gauge."),
    ("source", "osm-trip-ends"): ("astra_sumo.tools.source_tools", "sumo_source_osm_trip_ends",
                                  "Write where trips begin and end from the buildings of an OpenStreetMap extract."),
    ("source", "population"): ("astra_sumo.tools.source_tools", "sumo_source_population",
                               "Fetch the residents per census cell of a box in Germany or France."),
    ("source", "hamburg-lanes"): ("astra_sumo.tools.source_tools", "sumo_source_hamburg_movements",
                                  "Fetch the lane movements of Hamburg's signalised intersections."),
    ("network", "lane-movements"): ("astra_sumo.tools.source_tools", "sumo_network_lane_movements",
                                    "Restate lane-to-road connections of a network from a movement table."),
    ("review", "junctions"): ("astra_sumo.tools.aerial_tools", "sumo_review_junction_views",
                              "Draw each junction's aerial photo and the network at the same extent, with labels."),
    ("review", "queue-strips"): ("astra_sumo.tools.aerial_tools", "sumo_review_queue_strips",
                                 "Draw signal approaches on aerial photos with a metre grid, to read queues off."),
    ("network", "aerial-edits"): ("astra_sumo.tools.aerial_tools", "sumo_network_aerial_edits",
                                  "Apply edits read off aerial photos through the controlled edit path."),
    ("review", "approaches"): ("astra_sumo.tools.aerial_tools", "sumo_review_approach_photos",
                               "Draw every approach to a light on aerial photos for a blind count of its lanes."),
    ("review", "lane-page"): ("astra_sumo.tools.aerial_tools", "sumo_review_lane_page",
                              "Write a page on which a person settles the lanes that the sources do not agree on."),
    ("network", "lane-audit"): ("astra_sumo.tools.aerial_tools", "sumo_network_lane_audit",
                                "Hold blind counts of the lanes against the network and write evidence for the build."),
    ("source", "hamburg-signals"): ("astra_sumo.tools.source_tools", "sumo_source_hamburg_signal_states",
                                    "Fetch what Hamburg's car signal groups showed in a time window."),
    ("network", "observed-signals"): ("astra_sumo.tools.source_tools", "sumo_network_observed_signals",
                                      "Write signal programs from observed signal-group states, lane by lane."),
    ("calibrate", "map-detectors"): ("astra_sumo.tools.digital_twin_tools", "sumo_detector_map",
                                     "Bind detectors to edges of a network and write the mapping for review."),
    ("calibrate", "lane-detectors"): ("astra_sumo.tools.source_tools", "sumo_calibrate_lane_detectors",
                                      "Bind detectors that count one lane each to lanes, through a movement table."),
    ("calibrate", "route-support"): ("astra_sumo.tools.demand_tools", "sumo_detector_route_support",
                                     "Check that every active detector lies on a candidate route."),
    ("calibrate", "count-constraints"): ("astra_sumo.tools.demand_tools", "sumo_detector_count_constraints",
                                         "Turn observed counts of complete cross-sections into edge constraints."),
    ("calibrate", "fit"): ("astra_sumo.tools.digital_twin_tools", "sumo_detector_route_sampler_calibrate",
                           "Fit demand to the count constraints with SUMO's routeSampler."),
    ("twin", "build"): ("astra_sumo.tools.digital_twin_tools", "sumo_detector_twin",
                        "Map detectors, fit demand to their counts, run SUMO with the detectors and compare."),
    ("twin", "vehicle-type"): ("astra_sumo.tools.digital_twin_tools", "sumo_twin_vehicle_type",
                               "Fit a car type to cited evidence on queue spacing and discharge headway."),
    ("twin", "report"): ("astra_sumo.tools.digital_twin_tools", "sumo_twin_report",
                         "Report how close finished twin runs are to counts they were not given."),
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
    return payload if _mask is None else _mask.reveal(payload)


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
    road_selection.add_argument("--scope", choices=("town", "corridor"), default=None,
                                help="What the model is for: keep what hand-made networks of that kind keep "
                                     "(replaces --keep-tier; a corridor needs --protect-way-id or --protect-edge-id).")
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
    verify_edit = network_sub.add_parser("verify-edit", help="Build and check one typed road edit in explore or release mode.")
    verify_edit.add_argument("ledger_file")
    verify_edit.add_argument("output_dir")
    verify_edit.add_argument("--netconvert-binary", default="netconvert")
    verify_edit.add_argument("--mode", choices=("explore", "release"), default="explore")
    verify_edit.add_argument("--facts-file", help="Measure the source and candidate against the same road facts.")
    _add_output_argument(verify_edit)
    check_change = network_sub.add_parser(
        "check-change", help="Compare a network before and after an edit and list what broke.")
    check_change.add_argument("before_net_file")
    check_change.add_argument("after_net_file")
    check_change.add_argument("output_dir")
    check_change.add_argument("--declared", default=None,
                              help="CSV with kind,id,to,why: what the edit was meant to change or break, with the reason.")
    check_change.add_argument("--signal-states", nargs=2, default=None, metavar=("BEFORE", "AFTER"),
                              help="SaveTLSSwitchStates files of one drive on each network: compares the greens as driven.")
    check_change.add_argument("--hours", nargs=2, type=float, default=(7.0, 9.0), metavar=("FROM", "TO"))
    _add_output_argument(check_change)
    compare_reference = network_sub.add_parser(
        "compare-reference", help="Compare a built network with a reference network of the same area.")
    compare_reference.add_argument("net_file")
    compare_reference.add_argument("reference_net_file")
    compare_reference.add_argument("output_dir")
    compare_reference.add_argument("--bbox", default=None, help="Clip the reference to west,south,east,north first.")
    compare_reference.add_argument("--netconvert-binary", default="netconvert")
    _add_output_argument(compare_reference)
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

    _add_request_commands(subparsers, {"run": run_sub, "network": network_sub, "review": review_sub})

    mcp = subparsers.add_parser("mcp", help="Run the ASTRA MCP server.")
    mcp_sub = mcp.add_subparsers(dest="mcp_command", required=True)
    serve = mcp_sub.add_parser("serve", help="Start the stdio MCP server.")
    serve.add_argument("--profile", choices=("default", "netedit"), default="default")

    return parser


def _dispatch(args: argparse.Namespace) -> int:
    json_output = bool(getattr(args, "json", False))

    request_command = _request_command(args)
    if request_command is not None:
        import importlib

        function = getattr(importlib.import_module(request_command[0]), request_command[1])
        return _emit(function(**_load_request(args.request_file)), json_output=json_output)
    if args.command == "preflight":
        return _emit(_lazy("astra_preflight")(), json_output=json_output)
    if args.command == "config" and args.config_command == "inspect":
        return _emit(
            _lazy("astra_config_inspect")(args.baseline_config, args.variant_config),
            json_output=json_output,
        )
    if args.command == "run" and args.run_command == "compare":
        return _emit(
            _lazy("astra_run_compare")(
                baseline_summary=args.baseline_summary,
                baseline_tripinfo=args.baseline_tripinfo,
                variant_summary=args.variant_summary,
                variant_tripinfo=args.variant_tripinfo,
            ),
            json_output=json_output,
        )
    if args.command == "place" and args.place_command == "resolve":
        return _emit(_lazy("astra_place_resolve")(args.place_name, limit=args.limit), json_output=json_output)
    if args.command == "network" and args.network_command == "audit":
        return _emit(
            _lazy("astra_network_audit")(
                args.net_file,
                args.output_dir,
                profile=args.profile,
                prefix=args.prefix,
            ),
            json_output=json_output,
        )
    if args.command == "network" and args.network_command == "compare":
        return _emit(
            _lazy("astra_network_compare")(
                args.source_net_file,
                args.candidate_net_file,
                args.output_dir,
                prefix=args.prefix,
            ),
            json_output=json_output,
        )
    if args.command == "network" and args.network_command == "import-matsim":
        return _emit(
            _lazy("astra_network_import_matsim")(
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
    if args.command == "network" and args.network_command == "compare-reference":
        from .core.reference.reference_comparison import compare_with_reference

        return _emit(compare_with_reference(net_file=Path(args.net_file), reference_net_file=Path(args.reference_net_file),
            output_dir=Path(args.output_dir), bbox=args.bbox, netconvert_binary=args.netconvert_binary),
            json_output=json_output)
    if args.command == "network" and args.network_command == "check-change":
        from .core.network.change_check import check_network_change

        before_states, after_states = map(Path, args.signal_states) if args.signal_states else (None, None)
        return _emit(check_network_change(before_file=Path(args.before_net_file), after_file=Path(args.after_net_file),
            output_dir=Path(args.output_dir), declared_file=Path(args.declared) if args.declared else None,
            before_signal_states=before_states, after_signal_states=after_states, hours=tuple(args.hours)),
            json_output=json_output)
    if args.command == "network" and args.network_command == "verify-edit":
        from .core.network.network_edit_applicability import verify_network_edit

        return _emit(verify_network_edit(ledger_file=args.ledger_file, output_dir=args.output_dir,
            netconvert_binary=args.netconvert_binary, mode=args.mode, facts_file=args.facts_file), json_output=json_output)
    if args.command == "network" and args.network_command == "select-roads":
        from .core.road.road_hierarchy import build_road_hierarchy_variant

        return _emit(build_road_hierarchy_variant(net_file=args.net_file, output_dir=args.output_dir,
            keep_tier=args.keep_tier, protected_edge_ids=args.protect_edge_id, protected_way_ids=args.protect_way_id,
            vehicle_class=args.vehicle_class, netconvert_binary=args.netconvert_binary, sumo_binary=args.sumo_binary,
            entry_min_lane_length_m=args.entry_min_lane_length, scope=args.scope),
            json_output=json_output)
    if args.command == "network" and args.network_command == "calibrate":
        from .core.network_calibration import evaluate_network_calibration

        return _emit(
            evaluate_network_calibration(net_file=args.net_file, facts_file=args.facts_file,
                                         output_file=args.output_file, parent_net_file=args.parent_net_file, mode=args.mode),
            json_output=json_output,
        )
    if args.command == "network" and args.network_command == "routeability":
        return _emit(
            _lazy("sumo_network_routeability_audit")(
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
            _lazy("astra_demand_audit")(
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
            _lazy("astra_review_create")(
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
        opened = _lazy("astra_netedit_open")(args.source_net_file, str(destination / "candidate.net.xml"), str(destination),
                                    args.expected_source_sha256, gui_settings_file=args.gui_settings_file)
        if opened.status != "pass":
            return _emit(opened, json_output=json_output)
        session_id = opened.payload["session_id"]
        try:
            observed = _lazy("astra_netedit_observe")(session_id)
        finally:
            closed = _lazy("astra_netedit_close")(session_id, mode="abort", reason="one_shot_review_complete")
        if closed.status != "pass":
            return _emit(closed, json_output=json_output)
        if observed.status != "pass":
            return _emit(observed, json_output=json_output)
        return _emit({"status": "pass", "claim_status": "diagnostic-demo",
                      "summary": "Captured and closed the NetEdit review copy without saving edits.",
                      "observation": observed.model_dump(mode="json"), "close": closed.model_dump(mode="json")},
                     json_output=json_output)
    if args.command == "mcp" and args.mcp_command == "serve":
        import anyio

        server = _lazy("create_server")(args.profile)

        async def _run() -> None:
            await server.run_stdio_async()

        anyio.run(_run)
        return 0

    parser = _build_parser()
    parser.print_help(sys.stderr)
    return 2


def _main_filtered(args: argparse.Namespace) -> int:
    """Run the command with tokens revealed on the way in and its output masked on the way out."""
    from .core.output_mask import filtered_error, from_environment

    global _mask
    name = " ".join(str(value) for key, value in vars(args).items() if key == "command" or key.endswith("_command"))
    json_output = bool(getattr(args, "json", False))
    mask, printed = None, io.StringIO()
    try:
        mask = _mask = from_environment()
        is_request = _request_command(args) is not None
        with mask.program_output_withheld(), contextlib.redirect_stdout(printed):
            for key, value in vars(args).items():
                if key != "command" and not key.endswith("_command"):
                    # A request command reads its own request file, in _load_request.
                    setattr(args, key, mask.reveal(value, files=not (is_request and key == "request_file")))
            exit_code = _dispatch(args)
        mask.log_sent(name, printed.getvalue())
        sys.stdout.write(printed.getvalue())
        return exit_code
    except Exception as exc:  # noqa: BLE001 - as in main, and nothing unmasked may be printed.
        error = filtered_error(mask, name, exc)
        if json_output:
            print(json.dumps({"status": "error", "error": error}, ensure_ascii=False))
        else:
            print(f"error: {error}", file=sys.stderr)
        return 3
    finally:
        _mask = None


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if os.environ.get("ASTRA_MASK_DIR", "").strip() and args.command != "mcp":  # the server masks its own tools
        return _main_filtered(args)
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
