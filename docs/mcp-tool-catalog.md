# Command and MCP Tool Catalog

ASTRA has one product path: build a SUMO network of an area from OpenStreetMap, calibrate demand on it from
detector counts, and replay the result as a digital twin, with review at each stage. Every capability is an
`astra` command; a small part is also served as MCP tools. Each command prints one JSON object with `--json`.
Exit code 0 means `pass`, `measured` or `no_effect`; 1 means review is needed; 3 means `blocked`, `fail` or `error`.

## Build

| Command | What it does |
|---|---|
| `astra preflight` | Check Python, SUMO and the ASTRA environment |
| `astra place resolve "<place>"` | Resolve a place name to a candidate OSM area and bbox |
| `astra build <request.json>` | Build a reviewable SUMO network of an area from OpenStreetMap |
| `astra network import-matsim <network.xml> <new-dir>` | Import a MATSim network without losing a value, with a round-trip check |
| `astra network audit <net.xml> <new-dir>` | Topology, Connection Mode and overlap audits of one network |
| `astra network compare <source> <candidate> <new-dir>` | Differential audit of a source and a candidate network |
| `astra network compare-reference <built> <reference> <new-dir>` | Compare a built network with a reference network of the same area |
| `astra network routeability <net.xml> <new-dir>` | Long completion-aware routeability audit |
| `astra network boundary-completeness <net.xml> <new-dir>` | Classify every entry and exit and load every boundary endpoint |
| `astra network select-roads <net.xml> <new-dir>` | Keep main roads with the approaches and traffic boundaries they need, by tier (`--keep-tier`) or by what the model is for (`--scope town` or `corridor`: what hand-made networks of that kind keep) |
| `astra source hamburg-lanes <request.json>` | Fetch `movements.csv`, the lane movements of Hamburg's signalised intersections (which car lane at a stop line leads where; dl-de/by-2-0) for a bbox; needs network access |
| `astra network lane-movements <request.json>` | Write a candidate network whose approaches with the observed number of car lanes have the lane-to-road connections of a movement table, and report every other connection that changed |
| `astra network aerial-edits <request.json>` | Optional: apply edits read off the junction views (each with its image and a confidence) one after the other through `verify-edit`; writes a new candidate and a report per edit |
| `astra source hamburg-signals <request.json>` | Fetch `signal-states.csv`, every switch of Hamburg's car signal groups (dl-de/by-2-0) for a bbox and a time window of about the last week; needs network access |
| `astra network observed-signals <request.json>` | Write the recorded signal program of every junction whose car links all find their signal group in a movement table and a state table, for `supply.signal_program_file` of a twin run |
| `astra network lane-audit <request.json>` | Hold two blind readings of the lanes on photos against each other and against the network, with a third reading, an attempt to refute each correction and a person's word; writes `lane-evidence.json` for the build and `open.json` for a person |
| `astra network verify-edit <ledger.json> <new-dir>` | Build and check one typed road edit in explore or release mode |
| `astra network check-change <before.net.xml> <after.net.xml> <new-dir>` | After any edit: list the ways, greens and crossings it broke and what else changed outside the declared list, with what is not compared (`--declared <list.csv>`); `--signal-states <before> <after>` also compares the greens of two drives |
| `astra network calibrate <net.xml> <facts.json> <out.json>` | Measure a network against dated road facts |

The request of `astra build` has eleven fields: `output_dir`, `bbox`, `profile`, `source_osm_path`, `traffic_layers`,
`network_layers`, `timeout_seconds`, `traffic_side`, `one_stage_lights_keep_cycle`, `scenario_window` and `lane_evidence_file`.
`standard` is the only profile.
`traffic_side` is `auto` by default: bundled country boundaries give left- or right-hand traffic without a network
request; `right` or `left` sets it. Next to a border between a left-hand and a right-hand country the build asks
Overpass for the country, and a failed lookup builds right-hand and opens the `traffic_side` review gate. Every build
makes one `multimodal` master, because the junction and signal rules work on it, and cuts the `vehicle` layer from it
by removing edges only when a vehicle mode is requested. `bicycle` or `pedestrian` in `traffic_layers` chooses the
modes of the master and writes it as a layer; without them the master holds both and only the `vehicle` layer is
written, so `passenger` and `passenger,bicycle,pedestrian` give the same roads, lanes and junctions for vehicles. `network_layers` narrows the
layers written. The result names the returned `net_file`, the `master_net_file`, the `network_layers`, every gate in
`gate_status`, the open gates with their reasons in `review_required_gates`, the review page and the one-screen record
(`workflow.manifest.json`, `network-handoff.json`). A map signal tagged `traffic_signals=emergency` gets no light
unless other signals belong to its junction; `build.filter_stats.emergency_signals` names each one and why.

When only the `vehicle` layer is written, the returned `net_file` is cleaned for cars first (`car_network` in the result), in steps
that each mend one kind of fault, place by place: lanes that begin too late before a light are lengthened, the pieces that foot
crossings, cycle lanes and map tags leave of a road become one edge, roads end where their line on the map ends, the parts of one
junction become one junction, two roads never lie on the same ground, two cars have room in front of every light, lanes lead where
turn restrictions and painted arrows say, an exit begins with as many lanes as one approach leads into it, every way can be driven
without a lane change on a road too short for it, and of two ways that cross inside a junction one gives way (`prohibition` in the net
file) and waits where it stands in nobody's way (`contPos`). Each step has its own report there, with the places it left as they were;
`steps_blocked` names a step that could not be used as a whole. `old_edges_file` says where every edge of the layer went (`shift_m`: new
position = `shift_m` + old position; `also`: further rows where the road was cut, as behind a widened exit; `inside`: it lies in a junction
now, and `edge` and `at_m` name the road that stops there). Then its lights are planned again for the roads it has (`car_signals`), and the places where cars wait inside a junction, which netconvert sets anew with the lights, are looked at once more (`car_signals.waiting_places`). The layer file itself and a build that writes the `multimodal` layer stay as they are.
The lights of one junction then become one light (`car_signals.one_light_per_junction`). Foot crossings and stop lines up to
35 m from a junction light go into it and are open in every stage; the pieces into which a street with two carriageways cuts a
junction run on one clock. The report names the joint controllers, those wider than 75 m, and with its reason every light that
was left alone (`left_open`), also junction lights within 35 m of each other that may or may not be one junction.
Primary, secondary and tertiary roads without any speed tag get 50 km/h inside a built-up area instead of netconvert's 80
or 100 (`build.filter_stats.urban_speeds`); a tagged road keeps its limit, also one given by a word such as `CH:urban`.
Cars stop at bollards and closed gates and stay out of roads that are `private`, for `delivery`, `agricultural`, `forestry` or
`military` traffic only; roads for `destination`, `customers`, `residents` or `permit` holders stay open, also beside `access=no`.
Streets that cars can then no longer reach or leave are closed as well, unless a road of class tertiary or above lies among them
(`build.filter_stats.dead_ends`).

`one_stage_lights_keep_cycle` (`false` by default) lets the lights of the returned `net_file` that have one green
stage for cars run the seconds of their own plan as a fixed program. As built, SUMO ends such a green at the first gap
and serves a red that nobody asked for. A light whose plan gives the cars less green than the built light can stays as
built. `one_stage_lights` in the result names each light, with the reason where it stays. It is not shown to let more
cars arrive.

`scenario_window` (none by default) is the modelled day and hours in local time, `2026-12-01T06:00/2026-12-01T10:00`. The
build then reads the bans that OSM gives for some hours or dates (`motorcar:conditional` and the keys above it) and writes
the roads they close to cars in `time_bans.file`, a SUMO additional file with times in seconds from the start of the window;
the network keeps these roads. Conditions it cannot read, such as public holidays, are named and close nothing. Without a
window the result says how many ways have such a condition, and a warning names the roads that are closed but for some hours:
they stay open all day.

`lane_evidence_file` (none by default) holds lanes that were seen on the road where the map has others, as `astra network lane-audit`
writes them. They go into ASTRA's own copy of the map before every other rule, with each lane where it begins, and
`build.filter_stats.lane_evidence` names every approach: stated, already right on the map, or without a way.

`astra network compare-reference` compares after the build: road hierarchy, road scope, junction joins, topology
and road connectivity. `--bbox=<west,south,east,north>` clips a copy of the reference to the built area first
(write `--bbox=` with the equals sign: a negative longitude otherwise reads as an option). It writes
`reference-comparison.json` and changes neither network. A difference is `review_required`; `blocked` means an
audit could not run.

Bare SUMO program names (`netconvert`, `sumo`, ...) run the programs of the installed `eclipse-sumo` package, not
whichever version is first on `PATH`.

## Review

| Command | What it does |
|---|---|
| `astra review create <new-dir> --net-file <net.xml>` | Network review HTML page |
| `astra review render <request.json> <new-dir>` | Fixed before/after views over bounded imagery or a registered screenshot |
| `astra review junctions <request.json>` | Optional: for each junction the aerial photo and the built network at the same extent, with labels and a table of lanes and connections; imagery from a WMS or an image file |
| `astra review queue-strips <request.json>` | Optional: the last metres of signal approaches cut out of aerial imagery (`imagery` as for `review junctions`, `times` for several photo epochs), turned to the driving direction with a line every metre, so that the spacing of queued vehicles can be read off; writes `strips/` and `strips.json`. The reading goes into the evidence of `astra twin vehicle-type` |
| `astra review approaches <request.json>` | Optional: every approach to a light cut out of aerial imagery (one source or several side by side), turned to the driving direction, for a blind count of its lanes; what the network has goes into a file of its own, `network.json` |
| `astra review lane-page <request.json>` | Optional: a page that works from a folder, on which a person counts the lanes of the approaches that photo, official table and network do not agree on, first without seeing a number, and decides; its answers are the `person_file` of `astra network lane-audit` |
| `astra review motion ...` | One or two SUMO runs side by side from their FCD output, as a GIF |
| `astra review replay-motion ...` | A window of one or two networks of a load replay, side by side |
| `astra netedit review|open|observe|act|close` | A hash-bound NetEdit diagnostic session on a copy; the source is never modified |

## Calibrate

| Command | What it does |
|---|---|
| `astra source hamburg <request.json>` | Fetch `detectors.csv` and `counts.csv` of Hamburg's 15-minute counting stations (dl-de/by-2-0) for a bbox and time window; needs network access |
| `astra source hamburg-lane-counts <request.json>` | Fetch `detectors.csv` and `counts.csv` of Hamburg's count fields (one lane each, 5-minute counts, dl-de/by-2-0, kept about eight weeks) for a bbox and time window; needs network access |
| `astra source hamburg-volumes <request.json>` | Fetch daily road volumes of Hamburg (dl-de/by-2-0) for a bbox: `prior-volumes.csv`, the 2019 volumes of the city's traffic model per road segment (a prior, not measured), `gauge-volumes.csv`, the latest yearly means of the gauges, and `junction-volumes.csv`, the latest counts at junction arms, both with the counting stations they come from; needs network access |
| `astra source osm-trip-ends <request.json>` | From an OpenStreetMap extract (`osm_file`, `bbox`, `output_dir`; any city): `trip-ends.csv`, the floor area of homes and of places people go to per 100 m cell, as relative weights for where trips begin and end; no command reads the table yet |
| `astra source population <request.json>` | Residents per census cell in a bbox as `trip-ends.csv`: `country` `germany` (Zensus 2022, 100 m) or `france` (Filosofi 2021, 200 m); fetched online, or read from a downloaded `grid_file` |
| `astra source paris <request.json>` | Fetch `detectors.csv` and `counts.csv` of Paris's hourly permanent counting loops (ODbL) for a bbox and time window; needs network access |
| `astra source paris-cameras <request.json>` | Fetch `detectors.csv`, `counts.csv`, `motorcycles.csv` and `screened.csv` (what was left out and why) of Paris's thermal cameras, hourly motor vehicles per direction (ODbL), for a bbox and time window; needs network access |
| `astra source zurich <request.json>` | Write `detectors.csv`, `counts.csv` and `source.json` from a Stadt Zürich hourly count file (CC0) for a time window and bbox |
| `astra calibrate map-detectors <request.json>` | Bind detectors (`detectors.csv`: `detector_id` and `edge_id` or `lon`/`lat`, optional `heading_deg`, `toward_name`, `lane_index`, `pos`) to edges and write `detector-mapping.csv` for review |
| `astra calibrate lane-detectors <request.json>` | Bind detectors that count one lane each (`detectors.csv` with `detector_id`, `lon`, `lat` and, when the source names it, `intersection` or `signal`) to lanes of a network through a movement table (`movements_csv`): each takes the observed lane within 2 m of it and that lane's place across its approach edge. Writes `detectors.csv` with `edge_id`, `lane_index` and `pos` for `astra twin build`, `lane-detectors.csv` with the state of every detector and, with `counts_csv` and `interval_s`, the counts of the bound detectors summed to whole blocks |
| `astra calibrate route-support <request.json>` | Check that every active detector lies on a candidate route |
| `astra calibrate count-constraints <request.json>` | Turn observed counts of complete cross-sections into edge constraints |
| `astra calibrate fit <request.json>` | Fit demand to the count constraints with SUMO's routeSampler |
| `astra demand audit <expected.csv> <e1.xml> <new-dir>` | Compare expected and observed detector counts |

Detector counts constrain routes; they are not an origin-destination matrix. A missing detector interval is
unknown, not zero.

## Twin

| Command | What it does |
|---|---|
| `astra run config <request.json>` | Run one `.sumocfg` with captured output |
| `astra config inspect <baseline.sumocfg> <variant.sumocfg>` | Check a baseline/variant pair for missing inputs and shared outputs |
| `astra run compare ...` | Compare the summary and tripinfo outputs of two runs |
| `astra twin build <request.json>` | From `net_file`, `detectors_csv` (or a reviewed `detector_mapping_csv`) and `counts_csv` (`detector_id`, `begin`, `end`, `count`; a list of tables is averaged per detector and interval): map detectors, fit vehicles and departures to the counts at simulated travel times (`fit_method`), run SUMO with a loop on every counted lane, retime and compare (or, with `fit_method: calibrators`, hold the counted flow on every counted edge with SUMO calibrators and report what they could not insert; or, with `fit_method: whole_trips`, drive the fitted routes from start to end in the mesoscopic model: volumes, not queues or travel times); a run over one whole day also writes `road-volumes.csv` and `road-volumes-hourly.csv`: for every road the best known volume, its source (counted on the day, measured in an earlier year, model, road class), the range that held 80 % of true values for that source, and whether the simulated volume lies in it; optional `prior_volumes_csv` (one road volume table or a list, the first that knows a road is used) and `counts_year` feed this table, not the fit; optional `second_zero` (`HH:MM`, the time of day of second 0 of the counts when no `source.json` beside them says it); optional `holdout_detectors` or `holdout_rotation` (`{"folds": 5, "fold": 1}`, whole corridors left out in turn), `repeat_counts_csv` (another comparable day, or several as a list of lists), `validation_counts_csv`, `route_prior`, `zero_counts` (`check`: an hour of zeros where traffic was expected is unknown; `trust`; or a list of the detectors whose zeros are true) and `supply` (signal timing, teleporting, `stop_at_gridlock`; with calibrators `vehicle_type_file` for a car fitted to evidence); writes `twin.manifest.json` with the scorecards and, in `stages.report`, the twin report of the run. Progress and an early gridlock verdict go to stderr while SUMO drives; a run that hits `timeout_seconds` or stops at gridlock is `blocked` and keeps its complete hours |
| `astra twin vehicle-type <request.json>` | From `evidence` (`queue_spacing_m`, `vehicle_length_m`, `discharge_headway_s`, each `{"value", "source"}`; optional `speed_limit_kmh`) and `output_dir`: the passenger-car type whose queue has that spacing and whose discharge headway at a saturated one-lane signal approach is the cited one (`length`, `minGap`, and `sigma` found by simulation); writes `vehicle-type.json` with the type, what it reaches and the sources, for `supply.vehicle_type_file` of `astra twin build`; `blocked` when no `sigma` reaches the headway |
| `astra twin report <request.json>` | From `run_dirs` (output folders of `astra twin build`: seeds, or the folds of a rotation), `output_dir` and optionally `repeat_counts_csv` and `baseline_run_dirs`: how close the twin is. The hourly flow error and the total bias at independent held-out sections beside other real days and a guess without simulation; from four comparable days on (`repeat_counts_csv` as a list of lists, one per day) how often the twin lies in the band of real days, beside how often a real day does, the width of the band and GEH below 5 of real days; the share of vehicles that drove to interior counted sections themselves, `headline.vehicle_km` on main and secondary passenger roads (fitted, drivable, driven, and driven against the volume table on the road km it covers), gridlock and its onset; with a baseline, the difference on identical sections and hours. Writes `twin-report.json` and `twin-report.md`; what the data cannot give is `unknown` with a reason |
| `astra twin replay <request.json>` | Replay demand against observed signal states and compare the detector counts |
| `astra network load-replay <trips.xml> <new-dir> --net ...` | Replay one frozen trip file on several networks |

## MCP tools

`astra mcp serve` starts the stdio server. The default profile serves nine tools that mirror the commands of the
same name:

- `astra.preflight`
- `astra.config.inspect`
- `astra.run.compare`
- `astra.place.resolve`
- `astra.network.audit`
- `astra.network.compare`
- `astra.network.import_matsim`
- `astra.demand.audit`
- `astra.review.create`

`ASTRA_MCP_PROFILE=netedit` serves the NetEdit session instead:

- `astra.netedit.open`
- `astra.netedit.observe`
- `astra.netedit.act`
- `astra.netedit.close`

A tool's executable arguments may only name the SUMO program they stand for.

## Output masking

Output masking reduces what a language model is sent when it runs ASTRA (data minimisation). **It is not
anonymisation:** a strong model may still recognise the city, and only a model that runs on your own machines keeps
the data in the house.

Off by default. When the environment variable `ASTRA_MASK_DIR` names a local folder, every command and every MCP tool
masks what it prints (for the MCP server, set it in the `env` of the host configuration):

- Names, ids and file paths become tokens: `DET_001`, `EDGE_042`, `LANE_`, `JUNCTION_`, `TLS_`, `NAME_`, `PATH_003`.
  Lane 1 of an edge is `EDGE_042_1`. A word is printed as it is only when ASTRA's own source uses it, it is not a
  place name there, and no file the command read has it as a name.
- Coordinates, lists of numbers and the numbers of a single time bin are withheld. The numbers of one detector are
  rounded to two digits. Lists and tables stop after 50 entries.
- A token in a request, an argument or a JSON file the command reads becomes the real value again before the command
  runs. `PATH_003/new-run` works. A token that was never given out is refused.
- What SUMO programs write to the terminal goes to a local file instead.

The folder holds `tokens.json` (the mapping, which a person can open to look a token up), `sent.jsonl` (everything
that was printed), `local.log` and `requests/`. Keep it out of the model's reach and out of any repository. The first
request names real files, so a person writes it.

What still gives the data away, measured on 22 December 2026 on open data:

- **The city.** Two current large models, one Claude and one GPT, read only the masked output of detector mapping, a finished twin, its report and a network
  audit (the audit cut to its first 150,000 characters), without tools. Eight readings each per city, over two versions of the masking:

  | City | Reader | Named first | Among three guesses | Probability given to it |
  |---|---|---|---|---|
  | Paris | Claude | 6 of 8 | 8 of 8 | 0.12 to 0.70 |
  | Paris | GPT | 3 of 8 | 4 of 8 | 0 to 0.42 |
  | Hamburg | Claude | 3 of 8 | 8 of 8 | 0.06 to 0.22 |
  | Hamburg | GPT | 0 of 8 | 1 of 8 | 0 to 0.05 |

  No name had leaked. The readers used the structure: the counting interval, the same counts on neighbouring road
  sections, the number of signals and junctions, the road classes. Removing place names and rounding the detectors
  made no clear difference. An agent that also sees the task, the files or this repository knows more than they did.
- **Single stations.** No reader could say where a station is. But whoever holds a table of the counts can look it up: by
  daily total and peak hour, 49 of the 52 Hamburg stations with printed figures were found without rounding and 44
  with it.

Further limits:

- It masks what ASTRA's commands print, nothing else. An agent with a shell can open the input files, the output files
  and the mapping itself, or unset the variable.
- It does not mask images: aerial photos, rendered views and screenshots show the real place.
- Rounded totals and peaks per detector are printed. The sum over a group that holds one detector is that detector's
  exact total.
- A name made only of words that ASTRA's source uses, from a file the command did not name, is printed as it is.
- The SHA-256 of an input file is printed; whoever has the same file can recognise it.

## What is no longer here

The legacy MCP profile, the `astra workflow` allowlist and scenario catalog, the intersection and signal-device
classifiers, the Hamburg reconstruction commands and the research tools were removed from the main branch. They
are in the git tag `research-archive-2026-12`; [the research archive](research-archive.md) says what each line of
work found.
