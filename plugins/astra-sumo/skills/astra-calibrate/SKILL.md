---
name: astra-calibrate
description: Use when traffic demand must be fitted to, or checked against, detector or count observations on a fixed SUMO network - detector count audits, detector-to-lane mapping, route support, routeSampler demand fitting, and signal and detector replay.
---

# ASTRA Calibrate

Fit or check traffic demand on a frozen SUMO network from detector or count observations. This skill names the ASTRA command for each kind of request, the order to run them in, the key inputs and the result fields to read. If the road network must change, stop and use `$astra-build`, then redo every binding that depends on the network.

## Calling ASTRA

- In a checkout: `.venv/Scripts/astra.exe <command> ... --json` (Linux: `.venv/bin/astra`). In an installed plugin:
  `uv run --isolated --frozen --script <plugin-dir>/scripts/run_astra_sumo.py --cli <command> ... --json`.
- Each command prints one JSON object. Exit code 0 means `pass`, `measured` or `no_effect`; 1 means review is
  needed (`review_required` and similar); 3 means `blocked`, `fail` or `error`. Read `status`, `warnings`,
  `findings` and the file paths in the result.
- Commands that take `<request.json>` read a JSON object whose keys are the stage's arguments. A request of `{}`
  returns an error that names the required arguments.
- Give every run a new output directory outside the input folders. Several commands reject an existing one.
- MCP: the default profile has `astra.demand.audit`.

## Choose the path

| Request | Run, in order | Read |
|---|---|---|
| Compare a finished run's E1 output with observed counts | `astra demand audit <expected_counts.csv> <e1-output.xml> <new-dir> --json` | under `payload`: `matched_rows`, `missing_measurement_rows`, `metric_scope`, `MAE`, `RMSE`, `GEH_lt5_percent`, `signed_bias` |
| A detector-count twin of any network, from a detector table and a count table | `astra twin build <request.json> --json` (below) | `status`, `reason`, each entry of `stages`, `artifacts` |
| Fit demand to detector counts step by step, with your own mapping and edge counts | the five steps below | each step's fields |
| Replay demand against observed signal states | `astra twin replay <request.json> --json` (below) | `count_metrics`, `missing_measurement_rows`, `summary`, `tripinfo` |

## Detector-count twin (any network)

`astra twin build <request.json>`: `net_file`, `output_dir` (new or empty), `counts_csv`, and `detectors_csv` or a reviewed `detector_mapping_csv`. Optional `begin`, `end` (seconds; default: the span of the counts), `max_snap_distance_m` (20), `completion_seconds` (1800, time after `end` for vehicles to arrive), `seed` (42; the manifest records it in `settings`), `step_length`, `timing_rounds` (2), `timeout_seconds` (3600 for each tool the stage runs; a whole day on a few thousand edges needs more, give 7000).

For a network `astra build` made, `net_file` is the passenger network of `network-handoff.json` (`networks.passenger.path`, the connected core), from a build with `traffic_layers` `passenger,bicycle,pedestrian`: that is the build the published Hamburg numbers were measured on. A build that ends `review_required` can carry a twin; say so with the result. A build with `traffic_layers` `passenger` alone has not carried a day (one run: 78.6 % of the counts passed, 19,830 teleports); do not use it for a twin until that is understood. Run a result you report with several seeds (`seed` 1 to 5 in separate output directories) and give the range.

- `counts_csv` may be a list of tables of the same detectors and clock on different days: the twin fits their rounded mean (`stages.typical_day`), which carries less day-to-day noise than one day. Use it when the twin should predict another day.
- `fit_method`: `dynamic` (default) draws vehicles and departure times so that every counted crossing of a route falls into its interval at the simulated travel time, then after each run moves every vehicle to its measured crossing times, drops what fits nowhere and refills (`stages.timing.rounds[].retime`). `route_sampler` uses routeSampler and moves each vehicle by its lag at the first counted edge.
- `fit_method: calibrators` puts a SUMO calibrator on every counted edge: it adds and removes vehicles so the edge carries the counted flow of each interval, and sends them on along routes that randomTrips and a two-step routeSampler fitted to the counts (`stages.fit`). One run from `begin`, teleporting after 300 s unless `supply.time_to_teleport_s` says otherwise; no `mesoscopic`, no `webster`. Use it when the twin must reproduce the counted flows of a day. The detectors on calibrated edges are enforced (`scorecards.fit.scope`), so report them as such and take the evidence from `holdout_detectors` (edges without a calibrator) and from `stages.run.calibrators`: `passed_share` is the calibrators' own count against the counts: the vehicles that came onto a counted edge, from upstream or inserted, and were not deleted there. It says how much of the counted flow could be put on the counted edges, nothing about the roads between them. `not_inserted` is the counted flow that found the start of its edge occupied. The calibrators delete no queued vehicle (`supply.calibrator_jam_threshold`, default 0): SUMO's own default 0.5 deletes the vehicles that enter an edge whose queue reaches back to its start and does not replace them, which an ordinary red-light queue causes on a counted edge shorter than about 200 m, so with it `passed_share` falls with the length of the counted edges; set it only to compare with such a run, and then quote `cleared_share_of_inserted` too, because a loop near the start of an edge counts a vehicle before it is cleared. `edges` lists per counted edge `counted`, `passed`, `inserted`, `removed`, `cleared`, `not_inserted` and `shortfall`. An edge that passed clearly less than counted could not take the flow; look at the junction downstream of it in the network before changing anything else. A calibrator inserts late in each count interval (it waits for vehicles from upstream), so the vehicles of a quiet edge come in a burst at the end of the interval; a count interval longer than 15 minutes is given to it in 5-minute pieces for that reason. Traffic exists only from a counted edge onward. `supply.reroute_period_s` (try 60) lets every vehicle look for the fastest path to its destination that often; use it when `stages.run.calibrators.edges` shows edges far under their count and the warnings name many jam teleports: the fitted routes can send most vehicles of a counted edge into one street.
- `route_prior` (dynamic only): `capacity_power`, `length_scale_m`, `minor_road_penalty_per_km` weight which candidate routes carry the vehicles. Counts do not decide this; the default is equal weights.
- Validation the fit did not see: `holdout_detectors` (ids left out of the fit and out of route generation, scored in `scorecards.holdout`) and `validation_counts_csv` (the same detectors on another day or window, scored in `scorecards.holdout_time` against the fit-day counts as a no-model baseline).
- `supply` changes the run, never the network file (`stages.supply`): `signal_timing` `network` (default), `actuated` (each fixed-time program run as a gap-actuated program, `min_green_s` 5, `max_green_s` 60), `arms` (approaches that face each other or arrive side by side share one green; netconvert gives a road that arrives as two edges a green of its own, `stages.supply.changed` lists the programs) or `webster` (fixed-time cycle and green splits by Webster's method for the fitted demand; `flow_ratio_above_capacity` names the signals the demand oversaturates), or your own `signal_program_file`; `time_to_teleport_s` (default -1: a deadlock stops the run); `ignore_junction_blocker_s`; `mesoscopic: true` (queue-based edges; counts come from the vehicles' crossing times, detectors on part of an edge get none). A network that `astra build` cut from its multimodal master keeps signal phases that serve only links it no longer has (the bus, tram or cycle approach). When the twin finds such phases it has netconvert plan every signal program again for the network of the run (`unserved_phases: replan`, the default; `stages.signal_replan`, the run uses the copy `network.net.xml` in its output directory and the input network is not touched). A network whose programs serve their links, such as one with programs of your own, is left alone, and with a `signal_program_file` the setting acts as `shorten`. `shorten` holds such a phase at 5 s (`stages.supply.programs_without_unserved_phases`), `skip` leaves it out and makes many signals green for cars all the time, `keep` runs the programs as built. Say which one a result used. These are assumptions to carry the demand, not observed signal timing: report them with the result, and the teleports they cause.

- `detectors.csv`: `detector_id` and `edge_id`, or `lon` and `lat`; optional `heading_deg` (compass direction of travel, 0 north, 90 east), `toward_name` (a street the counted traffic drives toward), `lane_index` (blank: every passenger lane of the edge), `pos`. With `toward_name`, pass `osm_file` (the `osm/*_bbox.osm.xml.gz` of the build) so the edges have street names.
- `counts.csv`: `detector_id`, `begin`, `end` (seconds from the start of the simulation), `count`. One interval length. Leave out an interval that was not measured; never write zero for it.
- Hamburg 15-minute counting stations (dl-de/by-2-0, fetched online): `astra source hamburg <request.json>` with `output_dir`, `bbox`, `window_begin`, `window_end` (local time on a quarter hour). Stations without a direction are sums of both directions and are left out. Keep the attribution "Freie und Hansestadt Hamburg" with any result.
- Paris hourly permanent counting loops (ODbL, fetched online, about the last 13 months): `astra source paris <request.json>` with `output_dir`, `bbox`, `window_begin`, `window_end` (local time on a full hour). One detector per counted arc, with the heading of its geometry; an hour without a flow or marked invalid gets no row. Keep the attribution "Ville de Paris, Direction de la Voirie et des Déplacements" and the licence with any result.
- Stadt Zürich hourly counts (CC0): `astra source zurich <request.json>` with `counts_file` (a yearly CSV of the city's "Verkehrszählung MIV Stundenwerte"), `output_dir`, `window_begin`, `window_end` (local time, e.g. `2026-10-20T06:00`), optional `bbox` writes both tables. Only measured hours become counts.
- Run `astra calibrate map-detectors <request.json>` (`net_file`, `detectors_csv`, `output_dir`) first when the detectors come as coordinates. Read `stages.mapping` and open `detector-mapping.csv`: a `needs_review` row with `direction_unknown_candidates:<edges>` or `parallel_roads_candidates:<edges>` needs `heading_deg` in the detector table, or an `edge_id`, `lane_indices`, `pos`, `full_cross_section` and `mapping_status: active` in a copy of the mapping passed as `detector_mapping_csv`. Do not pick a direction for the user.
- `stages.capacity` compares each detector's highest counted hourly flow with what the next signal downstream can pass (lanes x 1800 x green share): `ratio_as_written` for the program as written, `ratio_at_most` for the longest green an actuated program allows. A ratio above 1 at most means no demand can meet that count on this network: report the approach and controller instead of tuning the fit.
- Stages in the result: `mapping`, `counts`, `route_support`, `fit`, `timing`, `run`, `comparison`. The simulation starts one count interval before the counts (`window.warmup_s`). `timing` repeats the run `timing_rounds` times (default 2), retiming the vehicles each time, and reports the round with the smallest error on the fitted detectors. `status` is `measured` when SUMO reached the end of the run and every detector bin has a record; `blocked` names the reason (`simulation_stopped_early`: every vehicle stood still, see `stages.run.standstill`). `measured` is not "good": always report `stages.run.arrived_share`, `completion` (collisions, teleports) and the `warnings` before `stages.comparison`.
- `stages.comparison.fit` covers detectors that count a whole edge and so constrained the demand; `compare_only` covers detectors on part of an edge, which did not; `holdout` the held-out detectors. `stages.fit.identifiability.nullity` above zero means the counts leave the routes open: say so.
- `stages.comparison.scorecards.<role>` has `per_interval`, `per_hour`, `per_window` and `per_detector` metrics: `MAE`, `RMSE`, `WAPE` (weighted error), `bias`, `bias_percent`, GEH on hourly flows (`GEH_lt5_percent`, median, p95), Theil's `U` with its bias, variance and covariance shares, and `noise_floor_MAE`: the error a perfect expected-count model would still have against one day's Poisson counts. Out-of-sample error cannot be expected below that floor; an in-sample error below it is fitting the day's noise. Each scorecard names its `scope`: never report the `fit` scorecard as validation.
- `stages.comparison.identifiability` states what the counts leave open, including how many candidate routes through each held-out detector also cross a fitted one. A road whose traffic crosses no counted edge has no vehicles in the twin.
- `stages.run.health` gives trip duration, time loss, waiting and departure delay: congestion that matching counts can hide.
- The run uses the network's own signal programs unless `supply` says otherwise (`stages.supply`). `artifacts.sumo_config` opens the run in `sumo-gui`.

## Fit demand to detector counts step by step

Steps 1 to 3 are `astra calibrate route-support`, `astra calibrate count-constraints` and `astra calibrate fit`, each with `<request.json> --json`. File formats and mapping rules are in `references/detector-constrained-demand-reconstruction.md`.

1. `astra calibrate route-support`: `net_file`, `detector_mapping_csv`, `output_dir`; for a pruned network add `boundary_zones_file` (the `boundaries.json` that `astra network select-roads` writes). It passes only when every `active` detector lies on a candidate route. Read `covered_detector_count`, `active_detector_count`, `route_candidate_manifest`, `route_detector_incidence`.
2. `astra calibrate count-constraints`: `expected_counts_csv` (rows with `edge_id`, `begin`, `end`, `expected_total`, only for completely observed edge cross-sections), `output_dir`, `begin`, `end`. It keeps each source bin and writes `edge_data_file` with one `<interval>` per bin and `<edge id=... count=...>`. Read `route_sampler_interval`: it is the `interval` for step 3, and `null` (with a warning) when the bins do not cover `begin` to `end` at one width without gaps.
3. `astra calibrate fit`: `candidate_manifest_csv` (step 1 `route_candidate_manifest`), `edge_data_file` (step 2), `output_dir`, `begin`, `end`, `interval`, `seed`, `optimize: "full"` (SciPy), optional `route_sampler_script` (otherwise `SUMO_HOME`, `PATH` or the installed `sumo` package's `tools` directory). `pass` means zero mismatch deficit; `partial` means unmatched counts; `blocked` means routeSampler was not found. Read `demand_route_file`, `mismatch`, `solution.active_route_count` and `identifiability` (`rank`, `nullity`, `equivalent_route_classes`, `unobserved_route_ids`).
4. Run SUMO on the frozen network with the demand file, E1 detectors whose `period` equals the bin width, and `--summary-output`, for example `astra run config <request.json>` with `config_path`. Take completion from the last summary step.
5. `astra demand audit` with the expected counts and the E1 output.

## Replay against observed signal states

`astra twin replay <request.json>`: `net_file`, `route_file`, `e1_additional_file`, `e2_additional_file`, `tls_events_csv`, `expected_counts_csv`, `output_dir`, `replay_end`, `completion_end`, `comparison_begin`, `comparison_end`. The events CSV has `simulation_time`, `sumo_tls_id`, `sumo_link_index`, `sumo_state`, `source_state`, and every passenger TLS link needs a state at time 0, otherwise the result is `blocked` at `tls_passenger_link_coverage`. It drives the signals through TraCI, compares E1 `nVehContrib` per bin and returns `pass` only when no bin is missing and all vehicles complete. Without observed signal states, use steps 4-5 above instead.

## Facts that prevent mistakes

- Detector counts constrain routes; they do not observe origins and destinations. Many route sets fit the same counts, so a routeSampler result is one plausible demand, not the true OD matrix. Vehicles spawned on detector edges only test detector placement.
- A missing detector interval is unknown, never zero. A measured zero is a valid value.
- Fit demand on a frozen network. Do not improve a fit by changing road geometry, vehicle permissions or the observations, and never hand-edit a generated `.net.xml`.
- A count on some lanes of a multi-lane edge is not the flow of that edge. Constrain complete cross-sections only.
- A SUMO load or a zero routeSampler mismatch is not proof of a correct replay. Report loaded, inserted, arrived, running, waiting, teleports and collisions before any fit metric; backlog or teleports invalidate a perfect count match.
- Never invent a signal state or a count to fill a gap; leave the stage `blocked`.
- Say so when calibration and validation use the same observations.
- Keep the data licence attribution (Hamburg: Datenlizenz Deutschland Namensnennung 2.0; Paris: Open Database License). Do not publish raw proprietary feeds, private station tables, unmasked sensor locations or individual travel behaviour. Tool outputs keep the caller's detector and edge ids, so anonymize the inputs before you publish outputs.

## Report

State the observations and time window, what was fitted, the detector attribute and metric, the completion counts, the routeSampler deficit and identifiability, any manual step, and the remaining coverage limits.

## Report

State the observations and time window, what was fitted, the detector attribute and metric, the completion counts, the routeSampler deficit and identifiability, any manual step, and the remaining coverage limits.

## References

- `references/detector-constrained-demand-reconstruction.md`: input file formats, detector-to-lane mapping rules, count semantics, time bins and diagnosis of a poor fit.
