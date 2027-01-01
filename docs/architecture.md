# ASTRA Architecture

## Main Claim

ASTRA turns the OpenStreetMap data of any area into a SUMO network that a person can review, fits traffic demand
to detector counts on that network, and replays the result as a digital twin. It does not certify that an imported
network is correct, and it does not claim hand-cleaned quality from one prompt.

```text
ASTRA builds auditable SUMO network artifacts from OSM, records construction and review evidence, compares
against a reference network when one is supplied, and keeps every open question visible as a review gate.
```

## One path, four parts

| Part | Input | Output | Commands |
|---|---|---|---|
| Build | a place, a bbox or an OSM file (or a MATSim network) | master network, per-mode layers, audits, review page, project record | `astra build`, `astra network ...` |
| Review | a built network | review page, rendered views, a NetEdit diagnostic session on a copy | `astra review ...`, `astra netedit ...` |
| Calibrate | a frozen network and observations (detector counts, optionally signal states) | detector-to-lane mapping, fitted demand, fit report | `astra calibrate ...`, `astra demand audit` |
| Twin | network, demand, control, detectors | runnable scenario, replay and comparison reports | `astra twin build`, `astra twin report`, `astra run ...`, `astra twin replay`, `astra network load-replay` |

The [command and MCP tool catalog](mcp-tool-catalog.md) lists every command.

## The build is a list of stages

`astra build` runs `run_osm_cleanup_workflow` in `core/osm_workflow/cleanup.py`: twelve stage functions over one
run-state object, in this order. A stage that sets the result ends the run.

1. Plan: check the request, resolve the area, derive the network plan from the requested traffic layers.
2. Master build: read or download OSM, filter it, run netconvert, group signals, correct access permissions.
3. Signals: audit the traffic lights of the master and join each physical cluster under one controller.
4. Layers: cut the requested layers from the master; the passenger gates then run on the vehicle layer.
5. Connectivity: measure passenger connectivity; fall back to the largest connected core when it is not strict.
6. Lights for cars: when only the `vehicle` layer was asked for, netconvert plans its programs again for the roads it has,
   and the lights of one junction become one light.
7. Lights, only when `one_stage_lights_keep_cycle` is set: lights with one car stage run their planned cycle.
8. Bans by time: the roads OSM closes to cars in the modelled hours (`scenario_window`) go into a closing file beside the network.
9. Audits: topology, routeability, Connection Mode, boundary completeness and the standard NEMA scan.
10. Gates: collect warnings, set every gate and decide the status.
11. Report: assemble the report of the run.
12. Review page and record: the review HTML, `workflow.manifest.json` and `network-handoff.json`.

A comparison with a reference network is a separate step after the build
(`astra network compare-reference`). It never changes what the build produced.

## Where code lives

- `core/osm_workflow/`: the build stages, their helpers and the project record.
- `core/` (flat modules and `network/`, `tls/`, `road/`, `reference/`, `junction/`): what the stages call:
  OSM import, access correction, signal handling, layers, audits, review rendering, command execution.
- `core/digital_twin*.py`, `core/detector_demand*.py`, `core/route_sampler.py`, `core/cached_detector_demand.py`:
  the observation model, detector mapping, demand fitting and replay of Calibrate and Twin.
- `core/osm_lanes.py`: lane counts for main roads that OSM gives none, the lane access tags and the counted bus lanes fitted
  to the lanes, and the painted arrows of the car lanes.
- `core/osm_speeds.py`: the urban speed limit for main roads without any speed tag inside a built-up area, and the number
  of a limit that the map gives by a word (`CH:urban`).
- `core/emergency_signals.py`: map signals that only an emergency vehicle switches on, which get no light.
- `core/one_stage_lights.py`: lights with one green stage for cars run their planned cycle (option of the build, off).
- `core/junction_lights.py`: one junction, one light, in a network for cars alone; and planning all programs again without
  losing that.
- `core/osm_access.py`: fixed bans that netconvert does not read, for cars alone and for one direction too, and the words
  that close a road to the cars of the public (`private`, `delivery`, `agricultural`, `forestry`, `military`).
- `core/osm_dead_ends.py`: bollards and closed gates in a street, and streets that only closed ones lead to.
- `core/osm_time_bans.py`: bans by day and hour, as a closing file for the modelled hours.
- `core/car_turns.py`: whether a car may make a turn: both lanes and the turn itself must allow it.
- `core/osm_border.py`: the roads that go on beyond the box, and those an extract cuts off there.
- `core/twin_capacity.py`: counted peak flow against the green capacity of the next signal, reported before the fit, and
  the places near capacity that are worth a look before the run.
- `core/detector_twin.py`: the detector-count twin of any network, as one list of stages behind `astra twin build`;
  `core/twin_calibration.py` fits vehicles and departures to the counts at simulated travel times,
  `core/twin_calibrators.py` holds the counted flow on counted edges with SUMO calibrators (`fit_method: calibrators`),
  optionally with a car fitted to cited evidence (`core/twin_vehicle_type.py`),
  `core/twin_metrics.py` scores simulated against observed counts, `core/twin_report.py` says how close finished runs
  are at sections they were not given (`astra twin report`), `core/twin_supply.py` writes run-time signal programs.
- `core/output_mask.py`: with `ASTRA_MASK_DIR` set, masks what `cli.py` and `server.py` print and turns tokens in
  requests back into real values. It reduces what is sent and is not anonymisation; the
  [catalog](mcp-tool-catalog.md#output-masking) states the limits and what was measured.
- `sources/`: city data adapters that write the twin's detector and count tables (`hamburg.py`, `paris.py`,
  `paris_cameras.py`, `zurich.py`),
  road-volume tables (`hamburg_volumes.py`), trip-end tables for any city or country (`osm_trip_ends.py`, `population.py`),
  lane-movement tables (`hamburg_lanes.py`), which `core/lane_movements.py` puts on a network of any city, and
  signal-state tables (`hamburg_signals.py`), which `core/observed_signals.py` turns into programs.
  City-specific code lives only here; `core` never imports an adapter.
- `corridor/netxml.py` and its neighbours: network XML reading and exact comparison used by the audits.
- `road_network/`: the MATSim import.
- `tools/`: thin adapters behind the commands. `server.py` registers the MCP tools; `cli.py` is the `astra` command.

Domain packages never import `tools` or `server`. Commands that take a JSON request file are one table in `cli.py`.

## Rules the code enforces

1. An input file is never modified or overwritten. Candidates and reports go to a new path.
2. A network edit reports every change outside its declared scope.
3. `astra network calibrate` and `astra network verify-edit` measure and warn in `--mode explore` (the default);
   `--mode release` fails on missing evidence and checks the source and candidate SHA-256.
4. Review overlays contain only display elements.
5. Status words are `measured`, `no_effect` and `blocked` (explore) and `pass`, `review_required`, `blocked` and
   `not_applicable` (release and audits). Detail goes in reason fields.
6. SUMO load, route completion or a better KPI does not prove topology, demand, control or field correctness.
   Detector counts are not OD. A missing detector interval is unknown, not zero.
7. A bare SUMO program name runs the program of the installed `eclipse-sumo` package.

## Known limits

- The signal join of the build uses netconvert's `--tls.join`, whose result depends on memory addresses in
  netconvert 1.27.1: two runs of the same inputs can differ by a few joined signal programs.
- netconvert crashes now and then on inputs that build at other times; the build repeats a crashed run and records it.
- `traffic_side: auto` reads left- or right-hand traffic from country boundaries shipped with the package (Natural
  Earth 1:10m, public domain), without a network request. Only an area within about 5 km of a border between a
  left-hand and a right-hand country asks Overpass for its country; when that lookup fails the build is right-hand
  and the `traffic_side` gate asks for review.
- Every signal program of a build is actuated (a green ends early when no car comes and lasts longer while cars
  come), as in ten of the fifteen signalised human reference networks ASTRA is compared with. The times are
  netconvert's defaults, not observed ones.
- One real intersection is one junction: nodes linked by an edge too short to hold a car (under 7.5 m) are joined,
  and so are two signals that close to each other, up to 75 m across. A signal next to an unsignalised junction
  stays apart. The human reference networks have almost no such short edge between two signalised junctions.
  Where one light in the middle takes over the signals at the stop lines around it, those that netconvert has under one
  controller with it stay part of the junction and are joined with it.
- A build for cars alone cleans its network once more, rule by rule (`core/car_network`, one file per rule): a road is one edge, a
  place is one junction, two roads never lie on the same ground, two cars have room in front of every light, lanes lead where turn
  restrictions and painted arrows say, stop lines stand where the map has them, of two ways that cross one gives way, and who waits
  inside a junction stands in nobody's way. Every place is accepted or left as it was by itself, and every step compares the ways of
  all lanes before and after. Without it the roads stay in the pieces that foot crossings, cycle lanes and map tags leave, because
  the vehicle layer is cut from the multimodal master.
- A junction join stays when a turn restriction through its nodes cannot be stated on the joined junction or when
  its controller stands in series with a neighbouring signal; both are listed in the build report. Taken apart,
  the nodes stay unsignalised between the stop lines.
- A join takes no way from cars. netconvert guesses the lanes of a joined junction anew and can leave out a way that
  nobody forbids. The import compares every joined junction with its nodes before the join and states the missing links in
  its last compile. Car lanes on one side of a bus or cycle lane get a link of their own only where cars cannot choose their
  side on a road before. A way back counts where the map has a link road that serves nothing else, or a painted arrow, for
  it; every other one is an accident of short pieces. `split_junction_joins.lost_way_joins` in the build report names the
  ways that joins took, `plain_finish.remaining_lost_ways` those that are still missing.
- A joined junction begins at its stop lines. The place where a road parts, or gets more car lanes, before the lights of the
  map stays outside the join when there is room for two cars between it and every light behind it (for one where the road
  does not part), no other road comes in there, and the rest stays one junction. It goes back into the join where the lights
  would need more than 90 s for the branches. `split_junction_joins.forks_left_out` and `forks_kept_in` name these places,
  with the reason.
- A slip road beside the lights of a junction stays a road: one that leaves a road with no light in the 40 m before the place, has
  none itself, and where the junction's light stands within 80 m on the other way. Both its ends stay outside the join, unless a road
  round the corner would be too short (10 m, a one-way exit 15 m) or less than 2 m of ground lie beside it: then it is a lane that the
  map draws as a way of its own. `split_junction_joins.slip_roads_left_out` and `slip_roads_kept_in` name them, with the reason. In the
  network for cars it gives way where it comes in (`right_of_way.slip_roads_that_give_way`).
- A road that leaves the box goes on for one more way beyond it, so that it leaves the network there. Without that
  piece all its lanes would turn into a side street that comes back into the box. The download asks for these ways; an
  extract given by the user may lack them, and the build then names the roads (`filter_stats.roads_cut_at_the_box`).
  The node where such a road ends takes part in no junction join, however near a junction is.
- Cars can enter and leave every main road. A turn that only a lane closed to cars leads into goes to the car lane beside
  it where cars could else not leave or enter a road, or where OSM shows that it is for cars: a painted arrow names it, or
  it goes straight on along the same street. Other such turns stay shut and are named in the build report. A road left
  with nothing but its turn back (netconvert drops the ways on beside some restrictions with an exception) gets its ways
  on from the build of the vehicle roads alone. No turn that OSM forbids is opened.
  `plain_finish.drivable.roads_without_a_way_through` names every road of class tertiary and above that cars still
  cannot leave or enter although a road goes on there, and the build warns. The check needs no other network.
- No car drives into a street and stays there. What closes a road to cars is written into the filtered extract before
  netconvert reads it, so that it lets cars turn back in front. A bollard or a closed gate closes 20 m of its street, and a
  pocket of streets that cars can no longer reach or leave is closed with it. A road that runs out of the box leads on. A
  pocket with a road of class tertiary or above stays open, for there the map is more likely incomplete: the build warns,
  and `filter_stats.dead_ends` in its report names both kinds.
- A lane that OSM closes to cars (a bus lane: `vehicle:lanes`, `bus:lanes`, `access:lanes` and their like) is closed to
  cars. The tags count cycle lanes that the lane count leaves out; these are taken out first, and tags that still do
  not fit the lanes are not used. `filter_stats.lane_access` in the build report counts the closed lanes and names the
  ways left out.
- A car can follow every way through the network lane by lane. A bus lane that begins between the car lanes can put a
  turn out of reach although every single turn is there; the road before it then leads into the lanes on both sides.
  `plain_finish.drivable` in the build report names the paths that stay out of reach and the turns the final compile
  lost, and the build warns. In a network without grouped traffic lights the lane rules do not run: the build says so
  and names the paths.
- Lanes keep going where the road does, and in their order: where two lanes of an approach lead into one road
  crossed, the same lanes are connected in the order they lie in. A car lane that leads nowhere takes over one of the
  ways of the nearest lane that has several, or gets the free lane next to its neighbour's target, unless its painted
  arrow (`turn:lanes`) names another way; at a signal a lane that another road feeds counts as free. Where the arrows of
  an approach fit its ways on clearly, the lanes follow the paint, also when every lane leads somewhere already: a lane
  painted for two turns keeps both. Lanes painted for two turns that still lead into fewer, and painted approaches whose
  tag names another number of lanes, are counted and named (`painted_for_two_turns`, `arrows_not_read`). Where one
  carriageway goes on with fewer or more car lanes, the ending lane merges into its neighbour's lane by turns (a
  `zipper` node) and the new lane gets a feeder; a node where a carriageway splits or merges over 20 m or more becomes a
  band 2 m deep, so the two edges keep their length. No turn between two edges is opened that was not there, and a
  change that would put a path out of reach is undone. `plain_finish.lane_joins` in the build report lists each.
- A network with traffic lights cannot reach `pass`: the signal reality gate stays `review_required` until a
  person has looked at the signals.
- `astra twin build` carries any network from two tables (detectors and counts) to a run compared with the counts.
  It uses the network's own signal programs unless `supply` says otherwise. Observed signal states enter through
  `astra twin replay`, or as a `supply.signal_program_file` written by `astra network observed-signals`.
- A signal that OSM tags `traffic_signals=emergency` is dark until an ambulance or fire engine leaves its station. The
  build follows the map and gives it no light; the side roads give way. It keeps the light where the build puts it
  under one controller with other signals or counts it among the stop lines of one junction, where the tag has a second
  value, and where the node is a signalled crossing as well. `filter_stats.emergency_signals` in the build report names
  each such node with `no light` or `light kept` and the reason. What this does to traffic is not measured.
- A detector given by coordinates without a direction of travel is not bound when both directions of a road are
  near it; it waits in `detector-mapping.csv` as `needs_review`.

## Where the earlier work is

Research lines, the Hamburg MAP/KML and aerial reconstruction workflow, the legacy MCP profile and the benchmark
packages were removed from the main branch. They are unchanged in the git tag `research-archive-2026-12`;
[the research archive](research-archive.md) records what each line of work found.

## Non-Goals

- No claim of fully automatic, perfect network cleanup.
- No comparison of a connected-core network against a full-detail manual reference as if they had the same scope.
- No use of NetEdit screenshots, SUMO load or routeability alone as proof that a network is ready for an experiment.
