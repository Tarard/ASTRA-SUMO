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

`astra build` runs `run_osm_cleanup_workflow` in `core/osm_workflow/cleanup.py`: ten stage functions over one
run-state object, in this order. A stage that sets the result ends the run.

1. Plan: check the request, resolve the area, derive the network plan from the requested traffic layers.
2. Master build: read or download OSM, filter it, run netconvert, group signals, correct access permissions.
3. Signals: audit the traffic lights of the master and join each physical cluster under one controller.
4. Layers: cut the requested layers from the master; the passenger gates then run on the vehicle layer.
5. Connectivity: measure passenger connectivity; fall back to the largest connected core when it is not strict.
6. Signal plan: where only the vehicle layer was asked for, plan every signal program again for the links it has.
7. Audits: topology, routeability, Connection Mode, boundary completeness and the standard NEMA scan.
8. Gates: collect warnings, set every gate and decide the status.
9. Report: assemble the report of the run.
10. Review page and record: the review HTML, `workflow.manifest.json` and `network-handoff.json`.

A comparison with a reference network is a separate step after the build
(`astra network compare-reference`). It never changes what the build produced.

## Where code lives

- `core/osm_workflow/`: the build stages, their helpers and the project record.
- `core/` (flat modules and `network/`, `tls/`, `road/`, `reference/`, `junction/`): what the stages call:
  OSM import, access correction, signal handling, layers, audits, review rendering, command execution.
- `core/digital_twin*.py`, `core/detector_demand*.py`, `core/route_sampler.py`, `core/cached_detector_demand.py`:
  the observation model, detector mapping, demand fitting and replay of Calibrate and Twin.
- `core/osm_lanes.py`: lane counts for one-way main roads that OSM gives none, from the roads they continue, and the
  lane access tags fitted to the lanes, and the painted arrows of the car lanes.
- `core/osm_border.py`: the roads that go on beyond the box, and those an extract cuts off there.
- `core/twin_capacity.py`: counted peak flow against the green capacity of the next signal, reported before the fit.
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
  A junction without a signal that lies inside a signalised intersection is joined to it: every car road into it comes from
  the stop lines of that signal within 10 m, and a way on returns to the signal within 16 m. A neighbour that would make
  the joined junction too wide is then left out.
- The signals around a junction belong to it: stop lines, foot crossings and the nodes between are joined to it when no car
  passes them without coming from or going to the junction, over at most 15 m of road, up to 85 m across. A signalised junction
  with more than three arms and traffic of its own stays a junction. A crossing area without a signal is such a junction when
  every car road into it comes from a signal within that distance. `split_junction_joins` in the build report lists the joins.
- netconvert crashes on some joins. A join round it cannot build loses only the joins that fail, found by halving the round;
  the build names them in a warning and in `split_junction_joins.netconvert_failed_joins`. After a timeout the whole round goes.
- A joined junction may hold two crossing car streams that get full green together without SUMO registering the conflict. The
  build names these junctions in a warning and keeps the join.
- No actuated cycle of a network for cars alone is longer than 120 s, a usual upper limit for city signals: the maximum greens
  share the time in proportion to the planned ones. netconvert allows every green 50 s, whatever its plan.
- Signals of foot crossings and stop lines away from a junction stay in a network for cars alone, although nobody walks in it: they
  stop cars in reality. On a Hamburg network of December 2026 that is 74 of 231 car controllers, red for cars 9 % of the cycle.
  The build does not pass `--tls.discard-simple`: it would also drop the stop lines that give a joined junction its signal.
- Layers cut from one master share its signal timeline. A network for cars alone gets programs planned for its own links
  (`signal_plan` in the build report), and its joined junctions are held to the cycle limit of 90 s with those programs.
- A junction join stays when a turn restriction through its nodes cannot be stated on the joined junction or when
  its controller stands in series with a neighbouring signal; both are listed in the build report. Taken apart,
  the nodes stay unsignalised between the stop lines.
- A road that leaves the box goes on beyond it for the next way, and further until 100 m of it lie outside, so that it leaves
  the network there. Without that piece all its lanes would turn into a side street that comes back into the box. The download asks for these ways; an
  extract given by the user may lack them, and the build then names the roads (`filter_stats.roads_cut_at_the_box`).
  The node where such a road ends takes part in no junction join, however near a junction is.
- Cars can enter and leave every main road. A turn that only a lane closed to cars leads into goes to the car lane beside
  it where cars could else not leave or enter a road, or where OSM shows that it is for cars: a painted arrow names it, or
  it goes straight on along the same street. Other such turns stay shut and are named in the build report. A road left
  with nothing but its turn back (netconvert drops the ways on beside some restrictions with an exception) gets its ways
  on from the build of the vehicle roads alone. No turn that OSM forbids is opened.
  `plain_finish.drivable.roads_without_a_way_through` names every road of class tertiary and above that cars still
  cannot leave or enter although a road goes on there, and the build warns. The check needs no other network.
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
  an approach fit its ways on clearly, the lanes follow the paint, also when every lane leads somewhere: a way takes the
  painted side nearest to its direction. Where one carriageway goes on with fewer or more car lanes, the ending lane merges into its neighbour's lane by turns (a
  `zipper` node) and the new lane gets a feeder; a node where a carriageway splits or merges over 20 m or more becomes a
  band 2 m deep, so the two edges keep their length. No turn between two edges is opened that was not there, and a
  change that would put a path out of reach is undone. `plain_finish.lane_joins` in the build report lists each.
- A network with traffic lights cannot reach `pass`: the signal reality gate stays `review_required` until a
  person has looked at the signals.
- `astra twin build` carries any network from two tables (detectors and counts) to a run compared with the counts.
  It uses the network's own signal programs unless `supply` says otherwise. Observed signal states enter through
  `astra twin replay`, or as a `supply.signal_program_file` written by `astra network observed-signals`.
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
