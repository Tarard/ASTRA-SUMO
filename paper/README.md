# Reproduction package: ASTRA paper (Transportation Engineering, open-science special issue)

Every number, table and figure of the paper is made by a script in this directory from files the scripts write.
The manuscript is in a separate repository; this directory holds the code and the protocols. Run outputs go to
`outputs/paper/` (gitignored) and are archived with the release on Zenodo.

Status: draft. The study areas in `areas.json` are proposed and not yet confirmed. Results from the current
commit are a pilot; the reported runs are made on the tagged release.

## Environment

```bash
uv sync --frozen --extra dev --extra native --extra reports --python 3.12   # SUMO 1.27.1 from eclipse-sumo
.venv/bin/astra preflight --json
```

The scripts set `SUMO_HOME` to the installed `eclipse-sumo` package, so B0 and B1 run the same netconvert
(1.27.1) whatever SUMO is installed on the machine. `run_experiment_a.py` writes `environment.json` (platform,
Python, ASTRA commit, SUMO versions, SHA-256 of `uv.lock` and of the OSM manifest) next to the results.

## Experiments

| Exp. | Question | Scripts | Output |
|---|---|---|---|
| A | Does the same OSM file give the same network run after run? | `fetch_osm.py`, `run_experiment_a.py`, `summarize_experiment_a.py` | `table-a.*`, `fig-a.*`, `runs.csv` |
| B | What does a default import leave unreported? | same runs as A (gates, controllers, reachability); `astra network compare-reference` for areas with a reference network | `table-a.*` |
| C | Do agents with ASTRA complete and reproduce SUMO tasks more often than agents without it? | `agent-benchmark/tasks.json`, `agent-benchmark/score.py` | `score.json` per run |
| D | Can someone else rerun the archived package? | protocol below | rerun log |

### A and B: network construction

```bash
python paper/scripts/fetch_osm.py --areas paper/areas.json --out outputs/paper/osm
python paper/scripts/run_experiment_a.py --repeats 5 --simulate --out outputs/paper/exp-a
python paper/scripts/summarize_experiment_a.py --out outputs/paper/exp-a
```

- One dated OSM snapshot per area (Overpass `[date:...]`, `osm_snapshot_date` in `areas.json`), downloaded once,
  recorded with SHA-256 in `osm-manifest.json`. Both methods read that file.
- B0: SUMO's `osmBuild.py` with the options osmWebWizard uses for a car-only network (`DEFAULT_NETCONVERT_OPTS`,
  `--tls.default-type actuated`, `--lefthand` where traffic is left-hand, the `osmNetconvert` typemap,
  `--keep-edges.by-vclass passenger`).
- B1: `astra build` with `profile: standard`, `traffic_layers: passenger`, `source_osm_path` and the area's
  `traffic_side`.
- Measurements (`net_metrics.py`): passenger lane-km, junctions, signalised junctions, traffic-light controllers,
  share of passenger edge length in the largest strongly connected component, a canonical fingerprint per part
  (edges, connections, signal programs, junctions), and reachability of 1000 seeded OD point pairs that snap only
  to `highway.{trunk..residential}` edges.
- Simulation (`simulate.py`, sanity check only): the same OD pairs as trips, routed by `duarouter`, simulated for
  up to 7200 s with seed 42. Reported: routed share, arrived, teleports.
- Run-to-run: distinct file hashes, distinct canonical fingerprints, and controllers that differ from run 1.

None of these measurements shows that a network matches the field. A higher routed share can come from a wrong
network (for example a pedestrian zone opened to cars).

### C: agent benchmark

`agent-benchmark/tasks.json` defines eight tasks (build, connectivity, signals, comparison, edit, calibration,
run and report, reproduce from an earlier run's record) with prompts at two levels (L1 goal only; L3 names the
command) and two conditions (A: ASTRA installed; B: SUMO and Python only). Each run starts in a fresh workspace:

```bash
python paper/agent-benchmark/score.py --snapshot <workspace> --inputs <input files>   # before the agent
# ... the agent works in <workspace> and writes answer.json ...
python paper/agent-benchmark/score.py --task T1-build --run <workspace> --sumo <sumo binary>
```

Every check is deterministic (input hashes, SUMO load, network measurements, exact or toleranced answers); no
language model scores a run. Still to write: the fixture and ground-truth generator, the agent runner that records
model, version, time, tool calls and tokens, and the GEH check of T6.

### D: independent rerun

1. A person who did not write the scripts, on another machine (ideally the other OS), downloads the Zenodo record.
2. They follow only this README and record each step in `rerun-log.md`: commands, time, anything they had to fix.
3. They compare their `table-a.csv` with the archived one: identical canonical fingerprints per area and method,
   identical measured values.
4. The outcome is reported as the stage reached: package available / runs / runs after minor fixes / reproduces
   the results, with every fix listed.

## Figures

`scripts/screenshot_review.py` screenshots an ASTRA review page for the paper (needs `pip install playwright` and
`playwright install chromium`).

## Data licences

OpenStreetMap data © OpenStreetMap contributors, ODbL 1.0. Detector data, if used, keeps its own licence and
attribution (Hamburg open data: DL-DE-BY-2.0).
