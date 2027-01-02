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
| `one_stage_lights_keep_cycle` | `false` (default). `true`: lights with one green stage for cars run their planned cycle; see "Lights with one car stage" |
| `scenario_window` | optional: the modelled day and hours in local time, `2026-12-01T06:00/2026-12-01T10:00`. Roads that OSM closes to cars in these hours go into `time_bans.file`; load it beside the network. Ask the user for the day when `time_bans.ways_with_a_condition_for_cars` is not 0 |
| `lane_evidence_file` | optional: `lane-evidence.json` of `astra network lane-audit`, lanes seen on the road where the map has others; see `approach-lanes.md` |

```json
{"output_dir": "outputs/area-v1", "bbox": "<west>,<south>,<east>,<north>", "profile": "standard", "traffic_layers": "passenger"}
```

- `passenger` or `bus` imports every drivable class, including residential, unclassified and service roads. For a
  one-line request use `passenger` and say so. Add `bicycle` or `pedestrian` only when the study needs those
  networks; the vehicle network has the same roads, lanes and junctions with and without them.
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
  the vehicle layer keeps those programs. A build that writes only the `vehicle` layer merges the short pieces of its
  `net_file` into one edge per road and one junction per place, gives every light room for two waiting cars and lets the lanes lead
  where restrictions and painted arrows say (`car_network`, one report per step; edge ids change, `old_edges_file` has the table),
  plans the lights again for the roads it has (`car_signals`: `measured`, `no_effect` or `blocked`) and makes the lights of one
  junction one light (see "One junction, one light"); when it writes the `multimodal` layer
  too they stay, and a twin run plans them again for the network it runs (`supply.unserved_phases`).
- A primary, secondary or tertiary road without any speed tag gets 50 km/h where at least half of it lies in a built-up
  area, instead of netconvert's 100 or 80. `build.filter_stats.urban_speeds` counts and names the ways. 50 is the limit in
  built-up areas in most of Europe: where the country or the city has another one (30 in Paris), check the named ways. A
  road with any speed tag, a motorway, a trunk road and a road outside a built-up area are not touched.
- A city-wide bbox from `astra place resolve` is usually far larger than the study area. Narrow it first. When the
  study area really is the whole city, a multimodal master can reach about 1 GB and its SUMO load check can need
  about 7 GiB of memory: leave that much free and run nothing else heavy alongside. Keep `timeout_seconds` at a few
  times the longest expected call (minutes, not hours), because a call that hangs runs until the limit. Without
  `source_osm_path` it is also the Overpass query limit, so keep it above what the download needs. Redirect stdout
  to a file: the printed result runs to hundreds of MB.

## One junction, one light

OpenStreetMap has a signal at every stop line and every foot crossing. A signal with a foot crossing keeps a light of its own
beside the junction, because people walk in the master. In a network for cars alone such lights stop the cars twice within a
few metres, on two clocks. So a build that writes only the `vehicle` layer puts them together; roads, lanes and turns stay.

- Read `car_signals.one_light_per_junction`: `lights_before`, `lights_after`, and `lights_open_in_every_stage`. Those last ones
  stop nobody. Count them apart when you say how many signals of the map the network keeps.
- Junction lights go together only as pieces of one junction: cars drive only one way between them and they stand at most 25 m
  apart, or they stand at most 12 m apart. Crossings and stop lines go to the nearest junction light within 35 m.
- Look at `left_open` (each light with its reason) and at `wider_than_m` (joint controllers over 75 m across) on the review
  page. `maybe_two_junctions` are junction lights within 35 m that the map does not tell apart from two junctions: some are one.
  Which lights belong together is read from distances, directions, street names and crossings, not from the city's controllers,
  and the distances are fitted. Where the city publishes its controllers, compare.
- The greens stay those of netconvert's plan. `junction_lights_together` gives, for each two junction lights with a road between them, how much
  of its green is of use to the way over both that fares worst (the second stop line is open or has room before it), on two clocks and on
  one. Where one clock would take more than a fifth of that from any way, the lights keep two: `one_clock_does_not_help` in `left_open`.
- A twin run and `astra network lane-movements` may plan all programs again; the lights stay together.
- A build with the `multimodal` layer keeps its separate lights: people walk there.

## Lights with one car stage

At some lights all car streams have green together and red together. On a road without a crossing street the red is for
people who walk across. netconvert plans 68 to 82 s of green in 90 for such a light but writes an actuated stage of 5 to
50 s. SUMO ends it at the first gap of 3 s and serves the red each time: an empty road is stopped 277 times an hour.
With `one_stage_lights_keep_cycle` such a light runs its planned seconds as a fixed program.

- Planned cycle, as a rule 77 or 82 s green, 3 yellow, 10 or 5 red: 40 stops an hour. The recorded foot lights of
  Hamburg stop the cars 35 times an hour with 65 % green: the stops are near, the green is too long.
- It is not shown to let more cars arrive. In Hamburg 53 such lights with a fixed program (91 % green) let no more
  cars arrive that we can see from 8 to 9 h (+1.6 points, three seeds, mark 2) and fewer from 7 to 8 h, cause unknown.
- A light stays as built when its plan gives the cars less green than the built light can give them (longest green over
  that green and the shortest rest). Its other stages belonged to buses, bicycles or other streams that the network for
  cars no longer has; the built light ends them early, fixed seconds would not. In nine cities this holds for 167 of 640
  lights with one car stage.
- Each light alone, with more cars than fit: 20 of 24 lights in Hanover and Bad Hersfeld pass as many cars as built
  (within 1 %) or more, four pass 1 to 12 % fewer. The last road before those four is under 15 m long.
- In a network with crossings a light that rests in green until a walker comes stays as it is. A network for cars has
  nobody who walks, so such a light would never stop a car; it gets its planned cycle too.
- Only the programs in `net_file` change (`one_stage_lights/*_planned_cycles.net.xml`); layers and master stay.
  `one_stage_lights.status` is `measured` or `no_effect`; `one_stage_lights.lights` names each light and, where it
  stays as built, the `reason`.
- `astra twin build` plans every program again when a network holds stages for links it does not have
  (`supply.unserved_phases`, default `replan`). These lights stay fixed programs, with the seconds netconvert plans for
  the network of the run (as a rule 82 s green, 3 yellow, 5 red); set `keep` to run the seconds of `net_file`.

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
  movement. It reads ways with a fixed ban that netconvert misses (`vehicle`, `motor_vehicle` or `motorcar` is `no`, or
  one of these or `access` for one direction). `unevaluated_outside_gate` counts access tags on all other ways.
  `network_build: review_required` carries reason `osm_access_findings_open` (open
  `review` items, such as time windows, which `time_bans` reads for the modelled hours) or `newly_allowed_modes_require_connectivity_review`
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
