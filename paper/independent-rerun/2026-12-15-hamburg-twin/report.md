# Independent reproduction of the Hamburg big-box claim (PR #35), 2026-12-15

Code: commit `5d34b112` (`claude/twin-replan`), detached worktree `/root/ASTRA-repro35`.
Python and SUMO 1.27.1 from `/root/ASTRA-build/.venv`, `PYTHONPATH=/root/ASTRA-repro35/plugins/astra-sumo/src`
(`astra_sumo.__file__` resolved into that worktree). Outputs: `/root/exp/repro/`. Nothing under `/root/exp/next` was read.
No repository was modified.

## Verdict

The claim reproduces, but only with two inputs the README, skills and tool catalog do not give:

1. the build must request `traffic_layers: "passenger,bicycle,pedestrian"` (the skill recommends `passenger` for a
   one-line request; that network passes 78.6 %), and
2. the 22 stations are a subset of what `astra source hamburg` returns for the bbox (39 stations with counts);
   no command produces that subset. I took it from `/root/exp/cal/like-tables`.

With both, three seeds give 96.5 %, 96.5 % and 96.7 % against the claimed 96.7 % (96.5 to 96.9).
With the fully documented chain (all 39 counted stations), one seed gives 92.6 %.

## Numbers

Day 2026-12-01, 15-minute counts, `fit_method: calibrators`, all defaults otherwise. Every run below reached
88,200 s ("Simulation ended at time: 88200.00" in `run/sumo.log`) unless stated.

| run | network | stations (counted edges) | seed | passed share | MAE / 15 min | GEH < 5 (intervals) | teleports | collisions | not inserted | cleared | edges < 90 % | wall |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| claim (PR, 5 seeds) | ASTRA, OSM 15 Dec 2026, replanned | 22 | 5 | 96.7 % (96.5-96.9) | 5.2 | 96 % | 1,140 | 17 | - | - | "2 to 3" | - |
| twin-M-like22-s1 | multimodal build, vehicle cut | 27 mapped, 22 | 1 | 96.46 % | 5.60 | 95.8 % | 1,335 | 57 | 10,501 | 0 | 2 | 1,693 s |
| twin-M-like22-s2 | same | 22 | 2 | 96.47 % | 5.54 | 96.0 % | 1,083 | 35 | 10,460 | 0 | 2 | 1,637 s |
| twin-M-like22-s3 | same | 22 | 3 | 96.69 % | 5.22 | 96.0 % | 1,057 | 4 | 9,803 | 0 | 2 | 1,638 s |
| mean of my 3 seeds | | | | 96.54 % | 5.45 | 95.9 % | 1,158 | 32 | | | | |
| twin-M-all-s1 | same | 50 mapped, 39 | 1 | 92.64 % | 9.72 | 91.6 % | 2,383 | 145 | 32,587 | 0 | 8 | 1,457 s |
| twin-P-like22-s1 | passenger-only build | 27 mapped, 22 | 1 | 78.57 % | 30.75 | 75.7 % | 19,830 | 3,348 | 63,530 | 0 | 12 | 3,126 s |
| twin-P-all-s1 | passenger-only build | 50 mapped, 39 | 1 | blocked: `simulation_failed` / `sumo_failed`, SUMO log ends at 66,609 s after 3,995 s wall | | | | | | | | |

- Counted vehicles (22 stations): 296,445 in every like22 run; passed 285,944 / 285,985 / 286,642.
- Lowest station in all three M seeds: edge `861022765`, 59 %, 53 %, 56 % of its count (the PR says "the lowest 52 to 59 %").
- Seed-to-seed: passed share within 0.25 points; collisions 4 to 57. My collision mean (32) is above the claimed 17;
  three seeds do not settle whether that differs. Teleport mean 1,158 against 1,140.
- I did not run seeds 4 and 5, and the documents do not say which seed numbers the claim used.

## Signal programs

`stages.signal_replan` in every manifest: `status: measured`, the run uses `<output_dir>/network.net.xml`.
Multimodal-cut network: 281 controllers, `programs_with_unserved_phases: 135`. After the replan,
`stages.supply` still reports one program shortened (`cluster_1499089036_2132959391_249451913_299772972_#10more`,
cycle 90 s to 89 s). Passenger-only network: 869 controllers, 4 programs with unserved phases, so it was replanned too.
`time_to_teleport_s: 300`, `calibrator_jam_threshold: 0.0`, `signal_timing: network`.

## Networks built

| build | request | exit / status | wall | network passed on (`network-handoff.json` passenger) | SHA-256 |
|---|---|---|---|---|---|
| build-passenger | `traffic_layers: passenger` | 3 / `fail` (`routeability_audit: fail`, 198 of 200 arrived, collisions) | 143 s | `connected_core/sumo_osm_cleanup_connected_core.net.xml` | `9f28d999e7716bf623cfa75df0821bc8533aff4b7f4130d020436af24af360ab` |
| build-multimodal | `traffic_layers: passenger,bicycle,pedestrian` | 1 / `review_required` (`routeability_audit: pass`, `tls_aggregation: fail`) | 470 s | `connected_core/sumo_osm_cleanup_connected_core.net.xml` | `1d962456a62d6ca305433931ef6cafbabef05c0b26d0c9d45f43a3cb3a98343a` |

OSM: downloaded by `astra build` from Overpass, `osm_base="2026-12-15T21:04:08Z"` (multimodal build); bbox file SHA-256
`d441b98f...179e7` (multimodal), `7510c8f0...afc6` (passenger). Not blocked.
The replanned copies `network.net.xml` differ between runs only in the netconvert header (timestamp, output path).

Total wall time from the first build start to the last run end: 4,434 s (runs overlapped on 8 cores).
Minimal chain for one seed: source 4 s + build 470 s + twin about 1,650 s.

## Commands (all through `/root/exp/repro/run.sh`, a wrapper that only records time and exit code)

```
astra source hamburg requests/source.json --json
astra build requests/build.json --json            # traffic_layers passenger
astra build requests/build-multi.json --json      # traffic_layers passenger,bicycle,pedestrian
astra twin build requests/twin-M-like22-s{1,2,3}.json --json
astra twin build requests/twin-M-all-s1.json --json
astra twin build requests/twin-P-like22-s1.json --json
astra twin build requests/twin-P-all-s1.json --json
```

Twin request (the whole spec): `{"net_file": <connected core>, "output_dir": ..., "counts_csv": ..., "detectors_csv": ..., "fit_method": "calibrators", "seed": N}`.
Request files are in `/root/exp/repro/requests/`.

## Count data

- `astra source hamburg` with `window_begin 2026-12-01T00:00`, `window_end 2026-12-02T00:00` still worked today
  (`status: measured`, 50 detectors, 3,744 count rows, 39 detectors with counts, 1,056 unknown intervals,
  25 stations without direction left out).
- `/root/exp/cal/like-tables` is an exact row subset of my download: 27 of the 50 detector rows identical,
  all 2,112 count rows identical. So the counts themselves are reproduced; the station selection is not.
- The 17 counted detectors the claim leaves out lie inside the bbox (for example `hh_0264911/12/21/22`,
  `hh_0276921/22`, `hh_0408*`, `hh_0331931/32`, `hh_0330942`, `hh_6694941/42`). `docs/experiment-log.md`
  calls the set "the 27 stations the human corridor network holds".

## Gaps: where the documented commands were not enough

1. **Station selection (largest gap).** README, PR and log say "22 stations" for the big box; the documented
   download for that bbox gives 39. The subset comes from a hand-cleaned 2020 reference network that is not in
   the product path. No command, bbox or request key yields it. On the stations the documented chain selects,
   one seed passes 92.6 %, not 96.7 %.
2. **`traffic_layers` is not stated for the claim.** The skill says "for a one-line request use `passenger`".
   That build ends `fail` and its twin passes 78.6 % with 19,830 teleports. Only the PR text ("cut from the
   multimodal master") hints that bicycle or pedestrian was requested. I chose `passenger,bicycle,pedestrian`
   by inference; the exact list the claim used is not written anywhere I was allowed to read.
3. **Which network file to pass on.** The skill says to read `net_file`; `network-handoff.json` lists
   `passenger` (connected core) and `vehicle_layer`. I used the connected core. Whether the claim used the core or
   the vehicle layer is not documented.
4. **Build status.** Neither build ends `pass`: `fail` (exit 3) for passenger, `review_required` (exit 1) for
   multimodal. The docs do not say whether a twin may be built on a `review_required` or `fail` network; I went on.
5. **Bbox, day and window are not in the README.** The bbox string came from the task text; the README gives
   only the date. The window format ("local time on a quarter hour") worked as `YYYY-MM-DDTHH:MM` on the first try.
6. **Seeds.** The claim is "five seeds"; no document names them. The manifest does not record the seed
   (it is only in `run/twin.sumocfg`).
7. **`timeout_seconds` for `astra twin build` is not in the skill.** The passenger-only run with 39 stations
   ended `blocked` after 3,995 s wall with SUMO at 66,609 s; the code default is 3,600 s
   (`core/detector_twin.py:1034`). I did not confirm the timeout as the cause.
8. **README and PR disagree in scope.** The README table (97.0 %, MAE 5.4, 79 teleports) is the 15-station small
   box; MAE 5.2, GEH 96 %, 1,140 teleports and 17 collisions for the big box appear only in the PR text and
   `docs/experiment-log.md`. The README states only the 96.7 % for the big box.
9. **Setup.** `/root/ASTRA-repro` already existed as a worktree of another branch, so I used `/root/ASTRA-repro35`.
   The MCP server `astra-sumo` did not start in this session (`uv` not found); the CLI was enough.

No helper script touched data. No file was hand-edited. No default was overridden. The only hand-written files
are the JSON requests with documented keys.

## Hamburg-specific code in the product path

Diff `origin/main...5d34b112` (10 files; source: `core/detector_twin.py`, `core/twin_calibrators.py`,
`core/twin_supply.py`, new `sources/hamburg_lanes.py`).

- No edge id, junction id, station id or coordinate of this network is used in code. A grep of the whole
  package for `hh_0`, Hamburg coordinates and long `cluster_` ids outside `core/hamburg/` found nothing.
- `core/twin_supply.py:163-190` `replanned_network`: a general rule (`netconvert --sumo-net-file ... --tls.rebuild`
  when a program holds a phase that serves no link). Hamburg appears only in the docstring (line 169).
- `core/twin_calibrators.py:32-47`: `JAM_THRESHOLD = 0.0`, `LONG_INTERVAL_S = 900`, `FLOW_PIECE_S = 300` are
  global defaults, justified in comments by SUMO's calibrator behaviour.
- `sources/hamburg_lanes.py` is Hamburg-specific by purpose (service URL `tld.iot.hamburg.de`, line 25) but
  nothing imports it; `grep` finds no caller, as the PR says.
- Outside the diff: `core/osm_network.py:989-998` and `core/split_junctions.py:43-50` set build switches and
  thresholds (`_MERGE_LATER_JOINS`, `_KEEP_SERIES_TRAPPED_JOINS`, `WIDE_GROUP_LINK_STEPS_M`,
  `ABSORB_APPROACH_SPLITS`) whose comments cite this Hamburg network (junction 266197514, Dammtor) as the
  reason. The ids are in comments only; the rules are general, but they were chosen on the network the claim
  is measured on.

## Not verified

- Seeds 4 and 5, and the claimed range over five seeds.
- That my network equals the claimed one: I have no hash of it. The controller count matches the docstring
  (281).
- Whether `traffic_layers` and the network file I chose are those of the claim.
- The human-network and 2020-OSM rows of the PR table.
- The cause of the blocked passenger-only 39-station run.

Counts: Freie und Hansestadt Hamburg, dl-de/by-2-0. Map: OpenStreetMap contributors, ODbL.
