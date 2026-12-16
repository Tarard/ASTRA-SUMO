# Hamburg 2026-12-01, count-reproducing SUMO run (run-a)

SUMO 1.27.1 from `/root/exp/control/venv` only. Start 2026-12-15 23:26:43 CET, end 2026-12-16 01:44 CET:
about 2 h 18 min wall time. Roughly 60 SUMO runs (about 14 full days, about 47 windows of 2.5-3.5 h) and
16 routeSampler runs.

## Result I measured (delivered `final/run.sumocfg`, run from the working directory)

| seed | MAE (veh / station / 15 min) | share GEH<5 | teleports | collisions | emergency braking |
|---|---|---|---|---|---|
| 1 | 2.104 | 0.9995 (2111 of 2112) | 0 | 0 | 0 |
| 2 | 2.122 | 1.0000 | 0 | 0 | 0 |
| 3 | 2.117 | 0.9995 | 0 | 0 | 0 |

22 stations x 96 intervals = 2112 values, against `data/counts.csv`. The day completes (end 86400 s), 273055
vehicles loaded and inserted, 42 still running at the end. No calibrators are used: 0 vehicles removed.
Seed 1 was run twice (scratch copy and the delivered files in `final/`), same numbers. Evaluation script:
`evalloops.py final/loops.xml v`.
Loop placement check (my own script, own UTM projection because pyproj is not in the venv): 54 loops, 22 stations,
every lane of each station edge has a loop, largest distance loop-station 12.2 m, largest heading difference 23 deg.

## What the model is, and what it is not

Read this before using the result. The counts are reproduced by **short synthetic trips around each station**
(mean route length 525 m, mean trip 60 s, only 164 distinct routes). It is a microscopic SUMO run on the OSM network of
the whole box, but it is not a demand model of Hamburg: there is no OD information in the data, vehicles appear
100-500 m upstream of a station and leave a few hundred metres after it, and streets without a station carry no
traffic. A city-wide version (routes from fringe to fringe, mean 3.1 km) matched the counts on paper
(routeSampler 100 %) but gridlocked in the simulation on the netconvert-guessed network; see "What did not work".
Mean depart delay is 21 s: some start edges are near their insertion capacity in the peaks.

## Steps and commands

`V=/root/exp/control/venv`, `T=$V/lib/python3.12/site-packages/sumo/tools`.

1. OSM: `python $T/osmGet.py --bbox 9.951371,53.542665,10.011227,53.569989 --prefix hh` -> `osm/hh_bbox.osm.xml`.
2. Network (`net2/`, copied to `final/hh.net.xml`):
   `netconvert --osm-files osm/hh_bbox.osm.xml -o net2/hh.net.xml --type-files osmNetconvert.typ.xml,osmNetconvertUrbanDe.typ.xml
   --geometry.remove --roundabouts.guess --ramps.guess --junctions.join --junctions.join-dist 25 --tls.guess-signals
   --tls.guess-signals.dist 40 --tls.discard-simple --tls.join --tls.default-type actuated --junctions.corner-detail 5
   --output.street-names --output.original-names --keep-edges.by-vclass passenger --remove-edges.isolated
   --no-turnarounds.except-deadend true --osm.lane-access false --osm.turn-lanes true`
   The first network (`net/`, join distance 10 m default, plus `--tls.ignore-internal-junction-jam`) left the large
   intersections (Rödingsmarkt, Neuer Jungfernstieg, Neuer Pferdemarkt) as groups of unsignalised priority nodes with
   hundreds of junction collisions; join distance 25 m merged them into signalised clusters.
3. Stations -> edges (`mkdet.py net2`): nearest passenger edge within 40 m whose heading at the projection point is
   within 45 deg of `heading_deg`; one `inductionLoop` per lane at the projected position, `period=900`,
   `file="loops.xml"`. Also writes the counts as edgeData (`net2/counts.edgedata.xml`) for routeSampler.
4. Candidate routes (`genstraight.py`, `BRANCH=1 ... net2 cand2/S4.rou.xml 150 300 s`): for every station edge, chains
   that follow the straight-on connection about 150 m upstream (once for every approach that enters the station
   edge) and about 300 m downstream; every start/end combination is a candidate (531 routes).
5. Demand: `routeSampler.py -r <candidates> --edgedata-files net2/counts.edgedata.xml --edgedata-attribute count
   --geh-scale 4 --seed 1 --optimize 30 --attributes 'departLane="best" departSpeed="max"'` (`sample.sh`).
   Plain sampling left station hh_0296952 short (4968 veh/day); `--optimize 30` closed it but concentrates the demand
   on few routes.
6. Pruning loop (`loop.sh`, `badstart.py`, 5 rounds B1-B5): simulate 06:00-09:30 and 15:00-18:30 with tripinfo, find
   combinations (start edge, approach edge, station edge) where vehicles were not inserted or waited >45 s on average
   to be inserted, remove candidate routes with these combinations (`B5/bad.json`, 11 combinations), sample again.
   One edge with yield teleports (`-895334736`) is banned in `ban.json`.
   Window results: B1 MAE 13.8/16.9 (am/pm) -> B5 3.5/4.9, teleports 3 -> 0.
7. Departure shift (`lagshift.py`): one full-day run with `--vehroute-output.exit-times`; mean time from scheduled
   departure to entering the station edge per route and hour (mean 32 s) is subtracted from the departures.
   Full-day MAE 2.71 -> 2.10 (seed 1).
8. `final/run.sumocfg`: net, `routes.rou.xml`, `detectors.add.xml`, 0-86400 s, step 1 s, time-to-teleport 300,
   collision.check-junctions true, writes `final/loops.xml`, `final/stats.xml`, `final/sumo.log`.

## What did not work

- routeSampler on 80000 randomTrips routes (fringe to fringe, mean 3.1 km), first network: sampler 100 % GEH<5,
  simulation gridlocked from about 07:00 (1466 teleports by 07:50, 342 junction collisions); stopped.
- `--optimize full` in routeSampler: puts all vehicles on 23 routes; not used.
- Same with routes limited to 1.5 km (randomTrips `--max-distance 1500`): over 7000 teleports in each peak window.
- Second network with fringe routes: still over 10000 teleports in each peak window.
- Random walks around the stations (`genlocal.py`): 5508 teleports in the morning window (left turns that yield,
  lane-change failures on short edges).
- Preferring the approach with most lanes instead of straight-on (S2), and 600 m chains without pruning (S1): stations
  starved by actuated signals on very short edges (hh_0264961 got 1299 of 3820 vehicles in the pm window).
- Variant C, longer routes (candidates up to 500 m upstream / 800 m downstream, mean route 1023 m, 240356 vehicles,
  depart delay 1.2 s, files in `variantC/`): 2 collisions per day at the Millerntor left turn into
  Simon-von-Utrecht-Straße. With a protected-left signal program for that junction (`variantC/tls_patch.add.xml`) and
  the departure shift: MAE 2.18 / 2.28 / 2.31, GEH<5 1.0000 for seeds 1/2/3, but 5-11 emergency brakings per day and
  1 collision with seed 3. Not delivered because it is not collision-free; the delivered version uses the shorter routes
  and the unmodified netconvert signal programs.

## Not done / limits

- No calibration of signal programs to reality; all programs are netconvert guesses (actuated).
- No vehicle types other than the default passenger car; counts are "motor vehicles".
- Only seeds 1-3 were run.
- The 5 stations without counts have no loops.
- Because of a full-disk error on the shared machine (btrfs "No space left on device" around 00:05-00:40) the
  iterations were run in the session scratch directory and the scripts and results copied here afterwards; the
  delivered `final/` was re-run in place afterwards (seed 1, numbers above).
- Data: Freie und Hansestadt Hamburg, dl-de/by-2-0; network: OpenStreetMap contributors (ODbL).
