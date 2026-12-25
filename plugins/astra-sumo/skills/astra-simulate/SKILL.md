---
name: astra-simulate
description: Use when a user wants to check the SUMO/TraCI environment, run a SUMO configuration, compare a baseline with a variant, debug a failing, hanging or puzzling run, audit or build a traffic-signal controller, plan a paired or perturbation experiment, or learn how SUMO behaves. Names the ASTRA commands to run, in order, and the outputs to read.
---

# ASTRA Simulate

Run and diagnose SUMO experiments with the `astra` commands and the ASTRA MCP tools. Find the request in the table, run its steps in order, and read the named outputs. Open a reference only when the table names it. Network construction and edits belong to `$astra-build`, detector counts and demand fitting to `$astra-calibrate`, and writing up finished results to `$astra-report`.

## Calling ASTRA

- Repository checkout: `.venv/Scripts/astra.exe <command> ... --json` (Linux: `.venv/bin/astra`). Installed plugin: `uv run --isolated --no-project --python ">=3.11" --with-requirements <plugin-dir>/scripts/run_astra_sumo.requirements.txt python <plugin-dir>/scripts/run_astra_sumo.py --cli <command> ... --json`. Below, `astra` stands for either.
- The commands that mirror the default MCP tools print `status`, `summary`, `claim_status`, `findings`, `artifacts`, `next_actions` and `payload`; warnings sit inside `payload`. Commands that take `<req.json>` print the stage's own result at the top level.
- A request file is a JSON object whose keys are the stage's arguments. A request of `{}` returns an error that names the required arguments.
- MCP: the default profile serves `astra.preflight`, `astra.config.inspect` and `astra.run.compare` with the same argument names.

## Choose the path

| Request | Steps | Read |
|---|---|---|
| Is SUMO usable here? A run will not start. | 1. `astra preflight --json`. 2. On failure, `references/debug-sumo-traci.md`. | `payload.sumo_binary` and the other program paths, `payload.python_module_origins` |
| Run one `.sumocfg` | 1. `astra run config <req.json> --json` with `{"config_path": "<scenario.sumocfg>", "timeout_seconds": 600}`. 2. `astra run compare --baseline-summary <summary.xml> --baseline-tripinfo <tripinfo.xml> --json`, with the `summary-output` and `tripinfo-output` paths from the `.sumocfg` (relative to its folder; add either option if it is missing). | 1: `status`, `returncode`, `stderr`. 2: `payload.baseline.status`, `warnings`, `summary` (`loaded`, `inserted`, `arrived`, `running`, `waiting`, `teleports`, `collisions`, `completion_ratio`) and `tripinfo`. Without a variant the top level is at best `warn` with `construction-invalid`; judge the run by `payload.baseline`. |
| Compare a baseline and a variant | 1. `astra config inspect <baseline.sumocfg> <variant.sumocfg> --json`. 2. Run each config as above. 3. `astra run compare` with `--baseline-summary`, `--baseline-tripinfo`, `--variant-summary` and `--variant-tripinfo`. 4. For the write-up, `$astra-report`. | 1: `payload.paired_warnings` (shared output paths, checked only for the `.sumocfg` summary, tripinfo, fcd, emission and queue outputs; check detector and `edgeData` `file=` in the additional files yourself), and each role's `missing_inputs` and `missing_output_parents`. Step 3 takes the `resolved_path` of each role's `summary-output` and `tripinfo-output` entry in `payload.<role>.references`. 3: both roles' `summary` and `tripinfo`, then `paired_warnings` (completion or loaded counts differ). |
| Compare two or more networks of one area under the same demand | 1. `astra network boundary-completeness <reference.net.xml> <new-dir> --vehicles-per-entry 15 --seed 42 --json` writes the trips once. 2. `astra network load-replay <trips.xml> <new-dir> --net plain=<a.net.xml> --net astra=<b.net.xml> --seed 42 --json`; the first network is the reference. 3. Repeat with other seeds and report every seed. 4. To show a queue, a collision or both networks side by side: `astra review replay-motion <load-replay.json> <new-dir> --bbox W,S,E,N --begin <s> --end <s> --json`. | `networks[]`: `arrived_share`, `arrived_share_minus_reference`, `collision_count`, `collision_junctions`, `unfinished_last_edges`, `standing_vehicles`, `skipped_trip_count`. More arrivals do not prove the network or the demand correct. |
| Show how one run moves, or two runs side by side | 1. Run each config with SUMO's FCD output (attributes id, x, y, angle, type, speed; period 1 s), its summary output and, for signals, one SaveTLSStates event per signal; paired runs share trips, seed and options. 2. `astra review motion <request.json> <new-dir> --json`; the request lists each panel's net, FCD and optional signal-state and summary files with their SHA-256, the view `bbox` in network coordinates and `begin_s`/`end_s`. | `motion.gif`, `motion-review.json`: `panels[].objects_in_view`, `stopped_cars_in_view`; the frames show the runs, not field traffic |
| A run fails, hangs, or gives a result nobody can explain | `references/debug-sumo-traci.md` | its symptom tables |
| Audit, apply or build a signal controller | `references/audit-sumo-controllers.md` | |
| Plan an experiment, or compare perturbation mechanisms | `references/plan-experiment.md` | |
| How does SUMO or TraCI behave? | `references/learn-sumo-knowledge.md`; answer without claiming a run | |

`astra run config` runs `sumo -c <config>` in the config's folder (default timeout 120 s). Outputs land where the config declares them and are not parsed; read them with `astra run compare`.

## Facts that prevent mistakes

- Completion comes first. Report loaded, inserted, arrived, running, waiting and teleported vehicles before any travel-time, delay or waiting average. Arrived-only averages are biased when completion differs, and a better average with worse completion is not an improvement.
- SUMO loading the files, exiting with code 0 or passing a smoke test proves that it ran. It does not prove that the network, demand, controller or result is correct.
- Paired runs share the network, routes or demand, seed, begin and end times, output intervals and metric formulas, and change only the studied variable. Each run writes its own output files; a shared path overwrites the other run.
- `sumo --ignore-route-errors`, `duarouter --ignore-errors`, disabled teleporting (`--time-to-teleport -1`) and changed demand can help locate a fault. A run that uses them is diagnostic, not evidence.
- TraCI reads simulator ground truth. A controller that reads it does not use deployable sensors unless an observation model is implemented.
- A controller file does not prove that the controller ran. A command log or a TLS state output must show its actions.
- End a TraCI loop when `traci.simulation.getMinExpectedNumber() == 0`, or at a declared end time with the unfinished vehicles reported.
