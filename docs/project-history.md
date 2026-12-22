# Project History

What the project worked on, when, and what it kept. One line per step; the reasons and numbers are in the
[experiment log](experiment-log.md) (December 2026) and the [research archive](research-archive.md) (before). Dates are those of
the commits, runs or notes.

## Before December 2026: research on single corridors

| Time | Work | Kept |
|---|---|---|
| June 2026 | First publication as Torii: audits for SUMO networks | The audits |
| July 2026 | Hamburg Am Sandtorkai: one corridor rebuilt by hand and script, with official signal data | Nothing in the product; [archive, section 7](research-archive.md) |
| September 2026 | Renamed ASTRA; releases 1.3.0 and 1.3.1 | |
| October 2026 | Ring 1 at the Binnenalster: five signalised junctions, 98 experiment packages for an exact fit to counts | The exact fit was not reached; [archive, section 8](research-archive.md) |
| November 2026 | First comparison with published hand-made networks | It became the exam |

**Turn:** early in December the research lines moved to the tag `research-archive-2026-12`, and the project became one product path:
Build, Calibrate, Twin, with a review at each step.

## December 2026: one product path

| Date | Step | What decided it |
|---|---|---|
| 2 to 4 Dec | Junction joins become the default; netconvert's crashes and unequal repeats are found and guarded | Exam; repeated builds |
| 10 to 12 Dec | First detector twin. Fitted vehicles jam, so calibrators hold the counts | 6 to 17 % of the fitted vehicles arrived in the morning peak |
| 13 to 15 Dec | Same stations on ASTRA's and on a hand-made Hamburg network; Paris as second city; signal programs planned again for the car network | 83.6 to 96.7 % of the count passed at 22 stations with the map of the day and new programs |
| 14 Dec | An independent review: the calibrated numbers measure the network, not the traffic | The one held-out test was worse than a constant |
| 16 Dec | City data as commands: lane table, recorded signals, single-lane counts; edits read from aerial photos | 92.6 to 97.1 % at 39 stations with the lane table |
| 16 Dec | A lane that leads nowhere, 600 m downstream, explains three weak stations | Following the queue to its head |
| 21 Dec | Three general lane rules in the build | 92.6 to 96.1 % from OpenStreetMap alone |
| 21 to 22 Dec | Code audit and new measures: independent sections, a guess and real days as yardsticks | The twin was no closer than a guess between the stations |
| 22 Dec | Lost routes restored; whole trips as a volume model | 65.4 to 63.0 %, and 39.0 % with whole trips, at 56 independent sections |
| 22 Dec | The volume model fails in Paris; from here every claim names all tests | 80.2 % against 39.8 % for the guess, measured with the route fault fixed in [PR #92](https://github.com/Tarard/ASTRA-SUMO/pull/92); Paris will be run again |
| 22 Dec | Lanes and turns measured against the city's data; the city's table found to have errors too | 30 to 38 % of 318 approaches have a fault in the build before the bus-lane rule; the lower figure counts only wrong lane numbers a photo confirms |
| 22 Dec | Open data for demand: road volumes, junction counts, trip ends; a guide to a new city's data | An agent listed Basel's data from the guide alone |
| 22 Dec | First end-to-end walk in a new city, Madrid, by an agent that knew the project but kept to the documentation | 15 commands, none invalid; no full day finished |

## Tried and not kept

So that nobody starts them again without a new reason. Numbers and conditions are in the log.

- Webster timing from fitted routes, longer greens for all, approaches that share a green.
- Rerouting and ignoring junction blockers against the morning jam of whole trips.
- Replaying recorded signals as a gain: it works, but the record has gaps, and no gain was shown.
- netconvert's `--osm.turn-lanes`, and correcting lane counts from photos without a person.
- Vehicles started on the station's edge by schedule: a smaller station error, no closer traffic.
- Trip ends from residents and jobs alone, and a modelled volume map as prior: no gain shown.

## Open at the end of 22 December 2026

- Traffic on roads without a counter: volumes per road first, routes that carry them after.
- Whole trips in the microscopic model lock in the morning peak; dense city centres (Paris, Madrid) jam in every form. The runs of Paris had the route fault fixed in [PR #92](https://github.com/Tarard/ASTRA-SUMO/pull/92); in one pair of runs with calibrators the fix did not help.
- Basel is kept unread as the clean city.
