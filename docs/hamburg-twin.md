# The Hamburg Twin: Details, Limits and How to Reproduce It

The [README](../README.md#hamburg-digital-twin) shows the results. This page holds what stands behind them.
Counts, lane table, signal states and aerial photos: Freie und Hansestadt Hamburg, dl-de/by-2-0. Network: © OpenStreetMap
contributors. Counts of Paris: Ville de Paris, Direction de la Voirie et des Déplacements, ODbL.

## Where the numbers come from

| Result | Runs | Network |
|---|---|---|
| Volume twin, 56 sections | 1 December 2026, 39 stations as input, seeds 1 to 5 | OpenStreetMap alone, built 21 December 2026, SHA-256 `916e2964…` |
| Twin with calibrators, OpenStreetMap alone | the same | the same |
| Twin with calibrators, city's lane table | the same; code of branch commit `7aa912a3` with product defaults | the network above after `astra network lane-movements` (79 of 371 approaches restated), SHA-256 `6dc451e4…` |
| Recorded signals, 92.0 % against 96.0 % | 8 December 2026, 39 stations, seeds 1 to 5 | an earlier build with the city's lane connections ([log](experiment-log.md)) |

All values at the 56 sections were read from finished runs with one version of `astra twin report` (commit `bdea3648`). The
other real days are the 12 Tuesdays 8, 15, 22, 29 September, 6, 13 October, 3, 10, 17, 24 November, 8 and 15 December
2026. Ranges over the five seeds:

| | Volume twin | Calibrators, OpenStreetMap alone | Calibrators, lane table |
|---|---|---|---|
| Hourly error (WAPE) | 37.9 to 40.2 % | 62.3 to 64.0 % | 61.0 % (59.9 to 61.6 %) |
| Total traffic | -5.2 to -3.0 % | -58.7 to -56.7 % | -55.9 % (-56.8 to -54.8 %) |
| Hours inside the band of real days | 47.1 to 51.1 % | 31.2 to 33.8 % | 32.2 % (31.1 to 33.5 %) |
| Hours with GEH below 5 | 49.0 to 53.5 % | 26.9 to 29.4 % | 28.0 % (26.9 to 29.0 %) |
| Vehicles that drove to a station themselves | unknown: no calibrators | 50.4 to 51.0 % | 52.9 % (52.6 to 53.1 %) |
| Guess by road class at the same sections | 55.6 % | 55.6 % | 51.9 % |

- The guess gives every lane the mean of the stations on roads of its class. With one mean for all roads it is worse here:
  75.9 %, and 70.7 % at the sections of the lane-table network. Those are 56 sections too, but not all the same ones.
- Single real days differ from 1 December by 8.7 to 25.3 %, and meet GEH below 5 in 77.1 to 96.3 % of the hours. A fixed
  target of 85 % would fail some of them.
- The choice of sections matters more than the seed: over junctions, the 95 % interval of the volume twin's error is 32.4 to 47.3 %. Each of these sections has its own counter.

## Where the volume twin fails

**The volume twin beats the guess at these sections, not everywhere, and it is still far from a real day.** With Hamburg's 39 stations left out in turn, its route volumes are off by 45.7 % and the two guesses by 46.9 % (by road class) and 44.5 % (all roads together): no lead. In Paris, with the same settings, they are off by 80.2 % and the guess by 39.8 %, and the simulated runs stood in gridlock from the morning (one seed; the percentages are the volumes of the fitted routes, before any simulation). Note on Paris: this was measured with a software fault that dropped 10,281 good routes of the 28,148 drawn for Paris (100 of 29,561 for Hamburg). The fault is fixed in [PR #92](https://github.com/Tarard/ASTRA-SUMO/pull/92). These runs have not been repeated with the fix yet. In one pair of runs with calibrators the fix did not help: the jam came earlier (07:00 instead of 08:00). Paris will be run again with the final version. So do not trust it in a new city without this check: `holdout_rotation` leaves stations out in turn, and the report compares with the guess. At the 56 sections, on 8 December, with nothing changed, its error is 38.9 %. It drives every vehicle from the start of its trip to its end in SUMO's mesoscopic model and gives volumes, not queues or travel times: junctions hold almost nobody back there. The error is mostly traffic on the wrong roads, the same ones on every seed and on both days: if each section's daily total were right, 12.9 % would be left. The twin with calibrators meets its stations (97.2 % of the counted vehicles, no gridlock in five seeds) because a calibrator holds the count on each of them, and loses the traffic between them. A microscopic run that drives the whole trips locks in the morning peak, so queues and travel times of the whole area are not available yet. Counts: Freie und Hansestadt Hamburg, dl-de/by-2-0; Paris: Ville de Paris, Direction de la Voirie et des Déplacements, ODbL.

## The smaller area, 15 stations

A whole day on a network ASTRA built from OpenStreetMap, against the city's open counting stations (1 December 2026, 15-minute counts, 15 counted road sections, 207,845 counted vehicles):

<p align="center">
  <img src="assets/hamburg-digital-twin/astra-day-counts-2026-12-01.png" alt="Observed and simulated flow over 24 hours at 15 counted road sections in central Hamburg" width="100%">
</p>

| | 15-minute intervals |
|---|---|
| Counted vehicles that came onto their section (the calibrators' own count) | 98.5 % (98.0 to 99.0 % over five seeds) |
| Mean absolute error at the detectors | 3.4 vehicles (mean count 144) |
| Hours with GEH below 5 at the detectors | 98 % (97 to 99 %) |
| Counted vehicles that could not be put on their section | 1.5 % |
| Counted vehicles that a calibrator put there itself, and that it took out | 60 % and 0.8 % |
| Sections that pass under 90 % of their count | 1 of 15 (72 to 88 %) |
| Teleports and collisions in the day | 18 (13 to 32) and 6 (3 to 11) |

`astra twin build` with `fit_method: calibrators` puts a SUMO calibrator on every counted section: it inserts the counted flow there and removes what is too much. Every vehicle of this run comes from a calibrator and drives about a kilometre; no vehicle is deleted out of a queue. The table therefore shows where the network can take the counted flow and where it cannot. The stations are enforced, so it is not a prediction and not a validation. The signal programs are netconvert's, planned for this passenger network by the twin, not observed ones. The figure is one seed of the build before December's three lane rules. The table was made with those rules, and before the calibrators got all their fitted routes and the build put crossed lanes in order.

## The three junctions

Three junctions in NetEdit's inspect mode with the connections shown, laid half transparent over the aerial photo of the same extent (134 m across, north up). Left, the roads ASTRA selects from OpenStreetMap as netconvert imports them with the options SUMO's documentation recommends (grey: footpaths). Right, ASTRA's build of the same roads, its vehicle layer; in the first two rows as the build gives it. Signalised nodes within 40 m of each place: 7 and 1, 5 and 1, 7 and 4. The three places were picked for a clear difference. The third place is one signalised intersection of the city, built in pieces on both sides of a railway; its picture on the right shows the build after edits made with ASTRA's own commands and the city's open data: the short stubs west of the railway joined and that junction area shaped after the kerbs on the aerial photo, three lanes on the east approach and two car lanes on the north one, and the lane connections of the city's lane table. In the simulation its signal nodes run the program the city recorded on 8 December 2026, 90 seconds, from a separate file; the picture still shows several signal nodes, and three movements inside the intersection are still netconvert's guess. The pair shows lanes and turns, not better traffic: in the twin, the edits and the recorded program together left the passed share unchanged and came with more collisions, and neither can be put down to the edits alone ([figures](experiment-log.md#2026-12-21-intersection-937-edited-and-on-its-recorded-program)). Unretouched screenshots of NetEdit 1.27.1 on copies of the networks, cropped and laid over the photo; the junctions were computed in memory so that NetEdit draws the connections, and nothing was saved.

## The exam on hand-made networks

ASTRA rebuilt 16 networks that people had cleaned by hand, each from the OpenStreetMap extract of its date (Turin is left out;
the extract of Ingolstadt (TUM) was lost and downloaded again).
Random trips of the hand-made network were moved by position onto ASTRA's network and driven with ten seeds: departures over 30
minutes, 90 minutes simulated. Build with December's three lane rules, finished on 22 December 2026:

| Network | Trips that arrived, mean and range | Teleports, mean | Trips that could be moved |
|---|---|---|---|
| Berlin Dörpfeldstraße (DLR) | 100.0 % | 0 | 91 % |
| Berlin Dörpfeldstraße (edited) | 100.0 % | 0 | 100 % |
| Bologna Acosta | 100.0 % | 3 | 93 % |
| Bologna Pasubio | 100.0 % | 1 | 96 % |
| Bologna joined | 100.0 % | 5 | 94 % |
| Dublin M50 | 100.0 % | 7 | 92 % |
| Dublin N7 | 100.0 % | 0 | 99 % |
| Hamburg (TAVF) | 100.0 % | 20 | 86 % |
| Ingolstadt (TUM) | 99.9 % (99.9 to 99.9 %) | 63 | 26 % |
| Monaco (MoST) | 99.9 % (99.9 to 99.9 %) | 107 | 50 % |
| Hanover (HATS) | 99.9 % (99.9 to 99.9 %) | 23 | 99 % |
| Bad Hersfeld | 99.9 % (99.6 to 100.0 %) | 300 | 99 % |
| Dublin DCC | 99.5 % (97.4 to 100.0 %) | 311 | 97 % |
| Ingolstadt (InTAS) | 96.3 % (90.4 to 99.9 %) | 470 | 83 % |
| Brunswick | 86.6 % (82.9 to 90.1 %) | 1,987 | 99 % |
| Luxembourg (LuST) | 83.9 % (75.7 to 91.2 %) | 2,369 | 86 % |

- Shares are of the trips that could be moved. Where few could, the two networks cover different areas or roads, and the
  result says less: Ingolstadt (TUM) and Monaco.
- A vehicle that SUMO teleported out of a jam and that then arrives counts as arrived; read the teleports beside it.
- Random trips are not the traffic of these cities. The exam shows whether a network runs, not whether it is right, and
  congested cases move by one to three points between seeds.

## Output masking

With `ASTRA_MASK_DIR` set, ASTRA replaces names, ids, paths and coordinates in what it prints. This reduces what a model
sees. It is not anonymisation: readers without tools still named the city first in 12 of 32 readings of masked output (Paris 9
of 16, Hamburg 3 of 16), from the structure of the data. The [catalog](mcp-tool-catalog.md#output-masking) has the measurement and all limits.

## Photo readings

A model read lane counts from aerial photos (0.2 m per pixel) at 238 approaches in Hamburg, with the question and the rules
fixed beforehand. Truth for the score is the city's lane table. Test of 22 December 2026:

| Rule | Changed | Repaired | Spoilt | Still wrong |
|---|---|---|---|---|
| two readings agree, both at least 0.8 sure | 15 | 8 | 6 | 1 |
| one reading, at least 0.9 sure | 13 | 8 | 5 | 0 |

That is not enough for automatic edits, so ASTRA makes none from photos: a reading is a proposal for a person. In some of the
spoilt cases the city's table itself may be wrong, for example where it counts a bus lane as a car lane.

## Reproduce these numbers

Three commands, each with a JSON request file; `astra --help` and the [command catalog](mcp-tool-catalog.md) describe them.

```text
astra source hamburg source.json --json   # {"output_dir": "outputs/hh/counts", "bbox": "9.975,53.545,10.015,53.565",
                                          #  "window_begin": "2026-12-01T00:00", "window_end": "2026-12-02T00:00"}
astra build build.json --json             # {"output_dir": "outputs/hh/net", "bbox": "9.975,53.545,10.015,53.565",
                                          #  "profile": "standard", "traffic_layers": "passenger", "timeout_seconds": 1800}
astra twin build twin.json --json         # {"net_file": "<networks.passenger.path in outputs/hh/net/network-handoff.json>",
                                          #  "detectors_csv": "outputs/hh/counts/detectors.csv", "counts_csv": "outputs/hh/counts/counts.csv",
                                          #  "output_dir": "outputs/hh/twin-s1", "fit_method": "calibrators", "seed": 1, "timeout_seconds": 7000}
```

- The 15-station table is the mean of `seed` 1 to 5, every station the source command returns for the box (15 with counts), all defaults otherwise. `twin.manifest.json` records the seed and the settings of each run.
- The sections between the stations: `astra source hamburg-lane-counts` and `astra source hamburg-lanes` for the larger area and the same day, `astra calibrate lane-detectors` with `interval_s: 900` on the built network, then one detector table with the station rows and the bound lane rows, both count files in `counts_csv`, and the bound lane ids in `holdout_detectors`. The volume twin is the same `astra twin build` request with `fit_method: whole_trips`. `astra twin report` with the five output folders as `run_dirs` and the lane counts of 8 December as `repeat_counts_csv` prints the single values; it leaves out lanes that share a road or a measurement with a station and says how many. These figures were made before long runs of zeros were read as unknown, which drops one of the 56 sections and the evening of another.
- In `twin.manifest.json` the passed share is `stages.run.calibrators.passed_share`, the detector error `stages.comparison.scorecards.fit.per_interval.MAE` and the GEH figure `stages.comparison.scorecards.fit.per_hour.GEH_lt5_percent`; teleports and collisions are in `stages.run`.
- `astra build --json` prints its whole report, tens of megabytes: send it to a file. It ends with exit code 1 and `status: review_required`, because the signals wait for a person's review; the network to use is named in `network-handoff.json`.
- The larger area is the box `9.951371,53.542665,10.011227,53.569989` (39 stations with counts): put it in place of the `bbox` of the first two requests.
- The row with the lane table: `astra source hamburg-lanes` for the box, `astra network lane-movements` on the built network, and its `candidate_net_file` as the `net_file` of the twin. No connection was made by hand.
- The map is OpenStreetMap as downloaded in December 2026, and the build ends `review_required`; a build from a later map differs. The city's count service serves about the last two weeks, so for a later day change the window: the numbers of another day differ.
