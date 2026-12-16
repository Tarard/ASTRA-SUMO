# Task: a SUMO simulation of one day in Hamburg that reproduces the traffic counts

Area: bounding box lon/lat 9.951371,53.542665,10.011227,53.569989 (Hamburg, Germany). Day: 2026-12-01, 00:00-24:00 local.
Data given: `data/detectors.csv` (27 counting stations: id, lon, lat, driving direction heading_deg) and
`data/counts.csv` (15-minute motor-vehicle counts of that day for the 22 stations that have counts; begin/end in
seconds from midnight). Source: Freie und Hansestadt Hamburg, dl-de/by-2-0.
Tools: Eclipse SUMO 1.27.1 with all its tools, in `/root/exp/control/venv` (bin/sumo, bin/netconvert, bin/duarouter, ...;
tools under lib/python3.12/site-packages/sumo/tools; python with sumolib and traci). OpenStreetMap may be downloaded
(Overpass, or tools/osmGet.py). The SUMO documentation (https://sumo.dlr.de/docs/) and the web may be read.

Goal: build the road network of the area from OpenStreetMap and a simulation of the whole day in which virtual
detectors at the 22 counted stations read the same 15-minute counts as the real ones. Any method SUMO offers is
allowed (netconvert options, randomTrips, duarouter, routeSampler, flowrouter, calibrators, manual patches by
script, signal-program changes, ...). Use your own judgement; work the way a competent modeller would.

Deliver in your working directory:
- `final/run.sumocfg`: runs with `/root/exp/control/venv/bin/sumo -c final/run.sumocfg --seed N` from the working
  directory, simulates 0 to at least 86400 s, microscopic, and writes induction-loop output.
- `final/detectors.add.xml` (loaded by the config): `<inductionLoop>` elements, one per lane of the edge that
  carries each counted station, id `<detector_id>__<laneIndex>` (two underscores), `period="900"`, all writing to
  `final/loops.xml`. A station's simulated count is the sum of `nVehContrib` over its lanes. Each loop must lie on
  the road and direction the station measures (within about 30 m of the station's coordinates, heading within
  about 45 degrees).
- `final/NOTES.md`: what you did step by step with the commands, what you tried that did not work, total wall time,
  and your own measured result.
Scoring (done afterwards by someone else, by running your config with seeds 1, 2, 3): mean absolute error per
station and 15-minute interval against counts.csv, share of intervals with GEH < 5, whether the day completes,
teleports and collisions (`--collision.check-junctions true` will be switched on, time-to-teleport 300 s), and the
number of vehicles removed by calibrators if you use them. The loop placement is checked against the station
coordinates.
