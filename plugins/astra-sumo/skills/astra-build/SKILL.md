---
name: astra-build
description: Use when a request builds, cleans, audits, edits, compares or reviews a SUMO road network - an OSM area, an existing .net.xml, a MATSim network, a comparison with a reference network, aerial review images or NetEdit edits. Names the ASTRA commands to run, in order, and the outputs to read.
---

# ASTRA Build

This skill maps a network request to the ASTRA command that does the work. Find the request in the table, run its
steps in order and read the named outputs. Open a reference only when a step needs its detail.

## Calling ASTRA

- In a checkout: `.venv/Scripts/astra.exe <command> ... --json` (Linux: `.venv/bin/astra`). In an installed plugin:
  `uv run --isolated --frozen --script <plugin-dir>/scripts/run_astra_sumo.py --cli <command> ... --json`.
- Each command prints one JSON object. Exit code 0 means `pass`, `measured` or `no_effect`; 1 means review is
  needed (`review_required` and similar); 3 means `blocked`, `fail` or `error`. Read `status`, `warnings`,
  `findings` and the file paths in the result.
- Commands that take `<request.json>` read a JSON object whose keys are the stage's arguments. A request of `{}`
  returns an error that names the required arguments.
- Give every run a new output directory outside the input folders. Several commands reject an existing one.
- MCP: the default profile serves `astra.place.resolve`, `astra.network.audit`, `astra.network.compare`,
  `astra.network.import_matsim` and `astra.review.create`, which match the commands of the same name.
  `ASTRA_MCP_PROFILE=netedit` serves the four `astra.netedit.*` tools.

## Choose the path

| Request | Steps, in order | Read |
|---|---|---|
| Network for a place or bbox from OSM | `astra place resolve "<place>" --json` when only a name is given (check `payload.candidate_display_name`, take `payload.candidate_bbox`); write the build request; `astra build <request.json> --json > build.json` (the report can be tens of megabytes) | `status`, `review_required_gates`, `net_file`, `network_layers`, `workflow_review_html_file`, `network_handoff_file`; request and gates in `references/osm-to-sumo-workflow.md`. Only when the user asks about lights that stop cars for nobody: `one_stage_lights_keep_cycle` in the request, then `one_stage_lights` in the result |
| Network from a MATSim `network.xml` | `astra network import-matsim <network.xml[.gz]> <new-dir> --name <stem> --json`; then `astra network audit` and `astra network routeability` on it | `status`, the round-trip check; `references/matsim-to-sumo-import.md` |
| Check an existing network | `astra network audit <net.xml> <new-dir> --json` (`--profile quick` checks topology only); `astra network routeability <net.xml> <new-dir> --json`; `astra network boundary-completeness <net.xml> <new-dir> --json` | findings per audit, completion counts, boundary endpoints |
| Compare a source and a candidate | `astra network compare <source.net.xml> <candidate.net.xml> <new-dir> --json`; `astra network routeability` on the candidate | Connection Mode changes the candidate introduces |
| Did an edit, by whatever tool, break something? | `astra network check-change <before.net.xml> <after.net.xml> <new-dir> --declared <list.csv> --json`. The list names what the edit was meant to touch: columns `kind,id,to,why`, `kind` = `road`, `junction`, `signal`, `network` (a setting of the whole network), or a fault the edit is meant to make (such as `way lost`); `*` stands for any text, every line needs a reason. Two drives: add `--signal-states <before.tls.xml> <after.tls.xml> --hours 7 9` (SUMO's `SaveTLSSwitchStates`) | `status` (`pass` or `review_required`), `faults`, `changes_outside_declared`, `declared_but_unchanged` (ordered but not built, or a wrong id), `crossings_not_compared` (pairs of crossing streams that could not be followed: not looked at, even in a `pass`). A `pass` says that no fault was found among what is compared; `not_compared` and `tolerances` in the report name the rest |
| Compare a built network with a reference network of the same area | `astra network compare-reference <built.net.xml> <reference.net.xml> <new-dir> --bbox=<west,south,east,north> --json` (write `--bbox=` with the equals sign: a negative longitude otherwise reads as an option) | `status`, `check_status` (road hierarchy, road scope, junction joins, topology, road connectivity), `review_required_checks`, `reference-comparison.json`; a difference is `review_required`, never a failed build |
| One typed edit: junction join or shape, lane connection, lane count, width, permissions, speed, stop line, duplicate signal | ledger with one operation; `astra network verify-edit <ledger.json> <new-dir> --json` (`--facts-file <facts.json>` also measures road facts) | `status`, changes outside the declared scope, the candidate path |
| Lane-to-road connections a city publishes for its junctions (Hamburg: `astra source hamburg-lanes <request.json> --json` with `output_dir`, `bbox` writes `movements.csv`, dl-de/by-2-0, fetched online; any city: a table with `intersection`, `lane`, `lon`, `lat`, `heading_deg`, `exit_lon`, `exit_lat`, `exit_heading_deg`, one row per movement of a car lane at its stop line) | `astra network lane-movements <request.json> --json` with `net_file`, `movements_csv`, `output_dir` (new) | `status`, `approach_states` (`restated`, `as_observed`, `fewer_lanes_than_observed`, `more_lanes_than_observed`, `movements_not_whole_on_the_network`), `candidate_net_file`, `connections_changed_outside_the_restated_approaches`; `lane-movements.json` lists every approach. Only approaches with the observed number of car lanes change; the others are listed for review. The signal programs of the network stay unless a restated approach has a connection the kept program has no state for; then netconvert plans every program again and `signal_programs.planned_again` says so |
| A network cut to what the model is for | Ask what is studied, then for a corridor `astra network select-roads <net.xml> <new-dir> --scope corridor --json` (see "How much of the street network" below); repeat `--protect-edge-id` or `--protect-way-id` for study and detector roads | `scope` (km kept and left out, by reason), added approaches and boundaries (`boundaries.json`, used by `$astra-calibrate`) |
| Main roads only | `astra network select-roads <net.xml> <new-dir> --keep-tier major --json`; repeat `--protect-edge-id` or `--protect-way-id` for study and detector roads | kept tiers, added approaches and boundaries (`boundaries.json`, used by `$astra-calibrate`) |
| Measure against dated road facts | `astra network calibrate <net.xml> <facts.json> <out.json> --json` (`--parent-net-file` to compare a parent) | per-fact `measured`, `no_effect` or `blocked` |
| Optional, when aerial photos of the area exist: the number of lanes at the lights against the photo | `astra review approaches <request.json> --json` with `net_file`, `output_dir`, `imagery` (as in the next row, or a list with the newest photo first; give `resolution_m`), optional `edge_ids`, `bbox`, `limit`; two readers who do not know the network write what they see; `astra network lane-audit <request.json> --json` with `network_file`, `readings_files`, `output_dir`, then also `third_file`, `checks_file`, `official_file`, `person_file`; `astra review lane-page <request.json> --json` writes the page on which a person settles what is open; then `astra build` again with `lane_evidence_file` | `agree_with_the_network`, `corrections`, `open_for_a_person`; then `build.filter_stats.lane_evidence`; the question for the readers and the order of the steps in `references/approach-lanes.md` |
| Optional, when aerial photos of the area exist: compare each junction with its photo and correct it | `astra review junctions <request.json> --json` with `net_file`, `output_dir`, `imagery` (`wms_url`, `layer`, `crs` in metres, optional `time`; or `path`, `crs`, `bbox` of an image file; always `attribution` and `licence`), optional `junction_ids`, `limit`, `margin_m`, `width_px`. Open `aerial.jpg`, `network.png` and `view.json` of each view yourself and write what the photo shows otherwise into an edit file; then `astra network aerial-edits <request.json> --json` with `edits_file`, `output_dir`, optional `min_confidence` (0.6) | `views.json`; then `applied`, `left_out` (with reasons), `candidate_net_file`, and each edit's `report_file`; format and reading order in `references/aerial-junction-edits.md` |
| Review images | `astra review render <request.json> <new-dir> --json` with a georeferenced image; `astra review create <new-dir> --net-file <net.xml> --json` without one | `render_status`, `review.html`; request in `references/review-images.md` |
| Manual NetEdit edit or a NetEdit display question | `astra-netedit`, `astra netedit review`, the `astra.netedit.*` loop or `netedit_background_review.py` | `references/review-images.md` |

## How much of the street network

Ask what the user wants to study, and say which of the two you chose:

- An area (a town, its centre, a district): choose the box of the build to be that area (`astra place resolve "<district, town>"` gives one) and cut nothing inside it. People who model an area keep nearly every public street in it, dead ends included; what they choose is the boundary.
- A corridor (one road, one junction group, a route between counted points): build the box around it, then `--scope corridor` with `--protect-way-id` for every OSM way of the roads studied and of the roads with detectors. Only those roads stay, with the first piece of each street that meets them as an approach. Protect the whole route, not only the counted pieces: pieces that do not connect give a network no vehicle can cross, and `astra twin build` then finds no route over a counted edge.

The rules come from sixteen published hand-made networks set against the OSM of their date; they say what such networks keep, not which choice is right for a question. A scope smaller than the traffic studied hides the queues that would form outside it.

Every builder and variant writes a separate candidate. After a change, run `astra network compare`,
`astra network audit` and `astra network routeability` on the candidate before calling it better. Count fitting on
a finished network belongs to `$astra-calibrate`. Report the source basis, the candidate paths, each command's
`status` and what remains unreviewed.

## Facts that prevent mistakes

- Never edit or overwrite an input. Change PlainXML and rebuild with `netconvert`, or use `astra network verify-edit`.
  Never hand-edit a generated `.net.xml`, and save GUI edits only to a candidate.
- SUMO load, `netconvert` success, routeability and images are construction evidence. They do not prove that
  topology, lanes, signals or geometry match the field.
- An OSM node, a physical conflict core, a SUMO junction and a signal controller are different objects. Distance can
  nominate a junction join; it never proves one.
- The cleanup cannot record light reviews, so over an area with traffic lights a structurally sound run ends
  `review_required` (exit 1) with `gate_status.tls_reality_audit` `review_required`. Every open review item caps a
  sound run at `review_required` and is listed in `review_required_gates`; a broken build or structure makes it
  `fail`.
- Check that a traffic light exists on a map that suits the region: Google Maps where it is reliable; Amap, Baidu or
  Tencent in mainland China, stating the WGS84/GCJ-02/BD-09 conversion. Use the current map unless the user names
  a past date.
- Keep the source year and authority. A newer map does not replace a dated drawing, and a download date is not a
  data year.
- Use Google Maps only for manual visual checks: no scraping, tracing or derived datasets. Do not reproduce RiLSA,
  DIN/EN or OCIT text.
- For lane-count edits on shared roads, set `vehicle_class`; `num_lanes` still counts every SUMO lane. Read
  `new_lane_service` before calling a new lane a through lane. Widen a sidewalk with `set_lane_width`. A new
  movement at a signal in `connections` needs `tl` and `linkIndex` of that junction's existing controller.
- Never drive NetEdit with generic mouse or keyboard input on the user's desktop.

## References

- `references/osm-to-sumo-workflow.md`: the build request, its gates and outputs.
- `references/review-images.md`: the `astra review render` request, image colours, schematic review page, NetEdit
  options.
- `references/matsim-to-sumo-import.md`: the MATSim import and its round-trip check.
- `references/aerial-junction-edits.md`: junctions compared with aerial photos, and the edit file.
- `references/approach-lanes.md`: lanes at the lights read off aerial photos, and how they become evidence for a build.
