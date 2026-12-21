# Independent rerun of the Hamburg detector twin, 2026-12-15

An agent with no access to the working files of the session that produced the result rebuilt the Hamburg case
from the repository's README, docs, skills and the `astra` command line only: `astra source hamburg`,
`astra build`, `astra twin build`, each with a JSON request of documented keys. No helper script touched data,
no file was edited by hand, no default was overridden. Code: commit `6ced0a65` (merged into `main` as
`89407300`, pull request #35). SUMO 1.27.1. OpenStreetMap through Overpass, `osm_base 2026-12-15T21:04:08Z`.

Case: bounding box 9.951371,53.542665,10.011227,53.569989; day 2026-12-01; 15-minute counts of Hamburg's
infra-red counting stations; `fit_method: calibrators`.

## Result

| run | stations with counts | seed | calibrators' passed share | MAE per 15 min | GEH < 5 | teleports | collisions |
|---|---|---|---|---|---|---|---|
| reported by the developing session (5 seeds) | 22 | not recorded | 96.7 % (96.5 to 96.9) | 5.2 | 96 % | 1,140 | 17 |
| rerun, `twin-M-like22-s1` | 22 | 1 | 96.46 % | 5.60 | 95.8 % | 1,335 | 57 |
| rerun, `twin-M-like22-s2` | 22 | 2 | 96.47 % | 5.54 | 96.0 % | 1,083 | 35 |
| rerun, `twin-M-like22-s3` | 22 | 3 | 96.69 % | 5.22 | 96.0 % | 1,057 | 4 |
| rerun, `twin-M-all-s1`: every station the source command returns | 39 | 1 | 92.64 % | 9.72 | 91.6 % | 2,383 | 145 |
| rerun, `twin-P-like22-s1`: build with `traffic_layers: passenger` | 22 | 1 | 78.57 % | 30.75 | 75.7 % | 19,830 | 3,348 |
| rerun, `twin-P-all-s1` | 39 | 1 | blocked (`sumo_failed`) | | | | |

All measured runs reached the simulated end of 88,200 s.

## What this shows and what it does not

- The reported result is reached with the released commands and code on a network built on another day by
  another agent. No station, edge or junction identifier and no coordinate of this case is in the product code
  path.
- Two inputs were not documented and had to be inferred: the build layers
  (`traffic_layers: passenger,bicycle,pedestrian`; the skill's one-line recommendation `passenger` gives the
  78.6 % row) and the station subset (the 22 stations that the hand-built reference network of this area holds;
  the documented download returns 39). The 39-station row is what the documented chain gives as written.
- Every station is driven by a SUMO calibrator, so the passed share and the MAE say how much of the counted flow
  the network carries. They are not a held-out validation.
- Three seeds, not five. The seed numbers of the reported runs were not recorded.
- This rerun does not compare ASTRA with an agent that models the same area without ASTRA.

`report.md` is the rerun agent's full report: commands, per-run table, the list of documentation gaps, the code
inspection and what it could not verify. Paths in it refer to the machine the rerun was made on.

## Files

- `requests/`: the JSON requests given to `astra source hamburg`, `astra build` and `astra twin build`.
- `run.sh`, `summarize.py`: the command sequence and the script that read the manifests into the table.
- `source/`: the count tables the source command wrote (`detectors.csv`, `counts.csv`) and its output.
- `runs/<name>/`: `twin.manifest.json`, `detector-mapping.csv`, `field-comparison.csv` (observed and simulated
  count per station and interval), `statistics.xml`, `twin.sumocfg` and the command's output for each run.
- `network-sha256.txt`: SHA-256 of the two networks built. The networks, route files and SUMO raw outputs are
  not stored here (3.1 GB); they are rebuilt by the requests.
- `SHA256SUMS`: hash of every file of this package.

Counts: Freie und Hansestadt Hamburg, Verkehrsdaten Kfz Infrarotdetektoren, Datenlizenz Deutschland
Namensnennung 2.0 (dl-de/by-2-0). Network data: © OpenStreetMap contributors, ODbL.

Note of 2026-12-21: the commit hashes above are those after the repository's commit messages were rewritten on that day (file contents unchanged); at the time of the rerun the same commits were 5d34b112 and 31c81499.
