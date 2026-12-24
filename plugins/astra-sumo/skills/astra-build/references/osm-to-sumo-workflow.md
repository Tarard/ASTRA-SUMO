# OSM builds

## Build request

`astra build <request.json> --json` takes these keys:

| Key | Value |
|---|---|
| `output_dir` | a new directory |
| `bbox` | `west,south,east,north` in WGS84 degrees |
| `profile` | `standard` (the only profile) |
| `traffic_layers` | required: a comma list of `passenger`, `bicycle`, `pedestrian`, `bus` |
| `network_layers` | optional: `vehicle`, `multimodal` or both; each needs its modes in `traffic_layers`; omitted means `multimodal` when `bicycle` or `pedestrian` is requested, plus `vehicle` when a vehicle mode such as `passenger` or `bus` is |
| `source_osm_path` | optional frozen OSM XML (`.osm`, `.osm.xml` or `.gz`, not `.osm.pbf`); without it the bbox is downloaded from Overpass |
| `timeout_seconds` | default 240; per call, not for the whole run: each netconvert, sumo and duarouter call and, without `source_osm_path`, each Overpass request (up to 6 attempts per tile with pauses of about five minutes in all; when the public server stays away, try later or pass an extract as `source_osm_path`) |
| `traffic_side` | `auto` (default): left- or right-hand traffic from bundled country boundaries, no network needed; `right` or `left` sets it. Check `traffic_side` in the result; next to a left/right border the country is looked up online, and a failed lookup builds right-hand and opens the `traffic_side` review gate |
| `stop_lines_at_signal_nodes` | `false` (default). `true` ends each signalled road at the map's signal node; see "Roads that end at the signal node" |

```json
{"output_dir": "outputs/area-v1", "bbox": "<west>,<south>,<east>,<north>", "profile": "standard", "traffic_layers": "passenger"}
```

- `passenger` or `bus` imports every drivable class, including residential, unclassified and service roads. For a
  one-line request use `passenger` and say so. Add `bicycle` or `pedestrian` only when the study needs those
  networks; the vehicle network is the same with and without them.
- Every build makes one `multimodal` master from the roads plus cycleways, footways, paths and steps, because the
  junction joins, the signal groups and the cycle check work on it: `--osm.bike-access` for bicycles;
  `--osm.sidewalks`, `--osm.crossings`, `--crossings.guess` and `--walkingareas` for pedestrians; no signal
  guessing, and the signal groups of a vehicle-road build of the same input. With a vehicle mode in
  `traffic_layers`, the `vehicle` layer is cut from the master by removing edges, so both layers share edge, lane,
  junction and signal ids. `bicycle` or `pedestrian` in the request chooses the modes of the master and writes it
  as the `multimodal` layer; a request without them builds the master with both and writes only the `vehicle`
  layer. Sidewalks appear only where OSM tags them on the road; `sidewalk=separate` roads rely on the mapped
  footways. Bike lanes come only from `cycleway:left`, `cycleway:right` or `cycleway:both`; a plain
  `cycleway=lane` or `cycleway=track` gets none. Crossings at signals change the programs netconvert generates;
  the vehicle layer keeps those programs, and a twin run plans them again for the network it runs
  (`supply.unserved_phases`).
- A city-wide bbox from `astra place resolve` is usually far larger than the study area. Narrow it first. When the
  study area really is the whole city, a multimodal master can reach about 1 GB and its SUMO load check can need
  about 7 GiB of memory: leave that much free and run nothing else heavy alongside. Keep `timeout_seconds` at a few
  times the longest expected call (minutes, not hours), because a call that hangs runs until the limit. Without
  `source_osm_path` it is also the Overpass query limit, so keep it above what the download needs. Redirect stdout
  to a file: the printed result runs to hundreds of MB.

## Roads that end at the signal node

netconvert ends a road at the edge of the junction polygon, often some metres before or behind the place where the map
has the signal. With `stop_lines_at_signal_nodes` the build moves the end to the signal node on the way of the road.
Leave it off unless the user asks for it. What is known about the rule, from a blind comparison with aerial photos:

"Passed in two of three cities, both in Lower Saxony (Brunswick, Hanover); Ingolstadt missed the 3 m mark by two
places. In all three the rule's line is nearer to the photo than the road end of the networks of 22 December 2026: 90
of 98 places, 7 worse. Within 3 m at about three of four. Only places the rule moves by 3 m or more; traffic not
tested." The photos judged the rule, not the built network. Of the moves of 3 m or more the build makes a part: 270 of
381 in nine cities. Seen afterwards, not tested by itself: moving a road end forward was worse at 5 of 16 places,
moving it back at 2 of 82.

- The change is in `net_file` only (`stop_lines/*_stop_lines.net.xml`). The written layers, the connected core and
  the master stay as they are. The audits run on the changed network.
- `stop_lines.status`: `measured` (roads moved), `no_effect` (none to move) or `blocked` with a `reason`; then
  `net_file` is the network before the step and `warnings` says so.
- `stop_lines.roads` has a row for every signalled road: `node`, `move_m` (minus = back), `state`, `reasons`, the
  length before and after, and `joined_pieces`. `silent`: the rule does not speak (no signal node on the way; three or
  more car road ends meet at the node; it is the nearest node of approaches from different directions; more than 20 m;
  the node is on another OSM way). `in_place`: the road ends at the node. `not_moved`: the move is under 3 m, which
  the comparison with photos did not cover; it is listed with its metres and not built. `not_built`: the rule speaks
  and the road stays as it was.
- A road whose node lies before the start of a short last piece is joined with the pieces before it. The joined road
  keeps the id of the last piece; the ids in `joined_pieces` are gone from `net_file`, so map detectors after the
  build. Pieces with a signal, a pedestrian crossing, a branch or other lanes between them stay apart.
- Gap: of the moves of 3 m or more, about half of the roads that end too early (before the node) are not built, and
  about a quarter of those that end too late. Count them in `stop_lines.counts` and `stop_lines.reasons` and name
  them; they are no result of the rule.
- A move is taken only when every lane of the road makes it, every other road keeps its length within 0.1 m, and
  connections, lanes, right of way and signal programs stay. That says nothing about queues or travel times.
- A moved road can be very short: in nine cities 5 of 270 are under 3 m, the shortest 1.2 m. Two of them were under
  0.3 m before.
- SUMO places the loops of actuated signals itself: 2 s of driving before the end of the lane, less where the shortest
  green is short, and never past the last lane that is the only way into the next. A shorter road can so send a loop
  back onto a walking area, where it sees no car. Such a road is not built (`signal_loop_where_no_car_drives`). In
  nine cities the 6,882 loops serve the same signal and lane as before, and none lies newly on a lane closed to cars.
  On a road of a few metres a loop can lie closer to the end than before.

## Reading the build result

- Read `<output_dir>/workflow.manifest.json` first. It lists the inputs with their SHA-256, one row per stage
  (`pass`, `review_required`, `blocked` or `not_applicable`, with the reason and the artifact hash),
  `first_incomplete_stage`, `next_action` and the counts of what the build changed (signal centres, demoted
  signals, joined junctions, deleted turns, widened lanes). `network-handoff.json` names the networks to pass on.
  Both repeat the gates below; they add no decision. The result also carries `workflow_record_file`,
  `network_handoff_file`, `first_incomplete_stage` and `next_action`.
- `gate_status` holds one value per check, among them `network_build`, `connectivity`, `topology_audit`,
  `routeability_audit`, `connection_mode_audit`, `boundary_completeness`, `tls_reality_audit`, `standard_nema_scan`,
  `netedit` and `sumo_gui`. `tls_aggregation` appears when the aggregation ran, `network_layers` and
  `master_tls_cycles` when the run has layers.
- `boundary_completeness` classifies every passenger entry and exit against the request bbox (`cut_boundary`,
  `dead_end`, `interior_gap`) and loads every cut, gap and trap endpoint in SUMO. Gaps, dead ends without a
  turnaround, unreachable cut endpoints, edges on no boundary path or a vehicle that does not arrive (collided and
  teleported vehicles count as not arrived) set it to `review_required`; the endpoints are in
  `boundary_completeness_endpoints_file`. Without the SUMO binaries only the load is `blocked`, as for
  `routeability_audit`. Its load is four vehicles per entry and finds unreachable endpoints, not queues; for a
  heavier load or a comparison with another build under the same trips use `astra network load-replay`.
- `routeability_audit` is `review_required` when every sampled vehicle finished its route and the only events were
  collisions inside junctions; `routeability_audit.junction_collisions` lists the junction and the two movements of
  each. Anything else that keeps a vehicle from arriving normally is `fail`.
- `status: fail` means a broken build or structure. Open review items cap a sound run at `review_required` (exit code
  1); `review_required_gates` lists each such gate with its `reason`.
- `netedit` and `sumo_gui` read `blocked` when the run reaches its final gates, because the cleanup opens no GUI,
  and `not_started` when it stops before that, including after a failed build. `tls_aggregation` reads `blocked`
  when it wrote a review variant. None of these values fails the run by itself.
  `topology_audit: blocked` means suspicious dense junction clusters and is a review item. To compare the
  result with a reference network, run `astra network compare-reference` on the built network afterwards.
- `network_layers` has one entry per layer with `net_file`, `sha256`, `derived_from_sha256`, `modes`, `edge_count`,
  `removed_edge_count`, `identity` and `gate`. `master_net_file` is the master. The traffic-light audit and
  aggregation run once on the master. The connectivity, topology, routeability, connection-mode and NEMA checks run
  on `passenger_gate_net_file`: the vehicle layer when one was cut and is usable, otherwise the master. `net_file` is
  that network or its connected core. `identity: measured` means the derived layer kept the master's ids,
  permissions, coordinate frame (netOffset and projection) and the signal timeline of every retained link; phase
  indices are per layer. netconvert recomputes junction shapes, lane geometry and lengths, junction types and
  connection right of way around removed edges: `identity.geometry` and `identity.right_of_way` count them without
  gating. A crossing that keeps some of its crossed edges stays the same signal link (`identity.reduced_crossings`).
  netconvert re-plans the program of a controller that lost a whole crossing; a second conversion loads the master
  program back with `--tllogic-files` (`identity.signal_restore`, `measured` when it replaced the first cut).
  Restored programs have their state strings trimmed to the first cut's length. A program that netconvert left with
  the master's state strings gets one `Unused states in tlLogic ... after tl-index N` warning on the layer's SUMO
  load when its highest link indices were removed, N being the highest link index the layer kept; that is expected.
  Re-planned crossing timelines the restore could not keep set the layer gate to `review_required` with reason
  `crossing_signal_timelines_replanned`, controllers in `identity.replanned_crossing_controllers`. Sidewalk and bike
  lanes on road edges stay in the vehicle layer.
- `network_layers.multimodal.components` gives the largest-component share of the bicycle and pedestrian edges,
  measured without pruning; below 98 % sets the layer gate to `review_required`. `plain_cycleway_tags` counts the
  road ways with a plain `cycleway=lane|track` that got no bike lane. `master_tls_cycles` lists every program's cycle
  and, in `long_cycle_controllers`, those above 120 s; any such controller sets `gate_status.master_tls_cycles` to
  `review_required` (reason `long_signal_cycles`). The master's signal groups come from a vehicle-road build of the
  same input (`build.netconvert_signal_grouping`), so cycleways and paths do not join neighbouring signals; bicycle and
  crossing links can still add phases to a controller, and the vehicle layer inherits them. Crossing signals stay
  out of the groups and keep their own controller: every `highway=crossing` node and, off a vehicle-road junction
  (at most two road neighbours), a node with `crossing=traffic_signals`, `crossing:signals=yes` or a crossing-only
  `traffic_signals` value (`crossing`, `pedestrian_crossing`, `cyclist_crossing`, `hawk`), except a
  `highway=traffic_signals` stop line with `traffic_signals:direction`. Joined to the junction signals at Georgplatz
  in Dresden they made one 612 s program. `split_controller_count` counts the groups they left, `split_controllers`
  lists the first 20, and a group left with one signal is dissolved. When the routeability
  audit does not pass,
  `routeability_long_signal_cycles` names the unfinished vehicles whose routes pass such a controller.
- An OSM turn restriction with `except=bicycle` next to a bike lane becomes a bicycle-only connection into a lane
  without bicycles; `connection_mode_audit` lists it as the review finding
  `non_motorized_connection_without_lane_permission`, not as a structural failure.
- Current limitation: the printed result embeds the whole `connection_mode_audit` with its per-junction rows, so a
  city run prints hundreds of MB. Read `status`, `gate_status` and the file paths from the redirected output with a
  streaming parser. `workflow_report_file` (in `review/`) holds the same report without the review-page fields and
  is about as large.
- The routeability audit routes on edges with duarouter, then simulates with sumo. The routes do not account for
  lane-change bans (`changeLeft`/`changeRight`, from the OSM `change` and `change:*` tags). netconvert lifts a ban
  that would create a dead end, but a vehicle can still be stuck at a lane end its route cannot legally leave. Check
  the OSM change tags and the road marking on that lane before treating such an unfinished vehicle as a network
  fault.
- `build.osm_access_correction` describes the access correction. `decisions` lists each settled way finding with its
  `rule` and `reason`; `review` keeps only open items. `added_class_movements` measures each class a lane gained:
  rows with `status: no_effect` were reverted (`new_class_has_no_loaded_movement`), because the correction creates no
  movement. `unevaluated_outside_gate` counts access tags on ways without `vehicle=no` or `motor_vehicle=no`, which
  the correction does not read. `network_build: review_required` carries reason `osm_access_findings_open` (open
  `review` items, such as time windows without a scenario date) or `newly_allowed_modes_require_connectivity_review`
  (an addition could not be reverted).
- When strict connectivity fails, the run extracts the largest passenger component and checks that instead:
  `connected_core_file`, with the dropped parts in `connected_core_discarded_components_review_file`. The core is a
  further netconvert cut of `passenger_gate_net_file`: `--keep-edges.postload` first, then a plain keep-edges cut
  when that fails (`connected_core.fallback_used`, `connected_core.command_attempts`). When the fallback succeeds,
  `connected_core.netconvert` holds only its result, so the report does not say why the first attempt failed. The
  postload attempt can run until `timeout_seconds` before the fallback starts, so building the core can take up to
  twice `timeout_seconds`. The core gets no signal identity check. `connectivity: partial` means no strictly
  connected core was found but the largest passenger component covers at least 98 % of passenger edges; treat that
  result as a diagnostic.
- `claim_tiers.highest_passed_tier` and each tier's `failed_gates` say which checks still block a stronger claim.
- `workflow_review_html_file` is the review page the run writes itself. `warnings` report that review variants were
  created; the TLS variant path is `tls_aggregation_variant_file`. No variant is adopted until reviewed.
