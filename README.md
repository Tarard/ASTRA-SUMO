<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/theme/astra-banner-dark.png">
    <img src="docs/assets/theme/astra-banner-light.png" alt="ASTRA for SUMO" width="100%">
  </picture>
</p>

<p align="center">
  ASTRA turns real-world traffic data and natural-language tasks into SUMO simulations.
</p>

<p align="center">
  <a href="https://github.com/Tarard/ASTRA-SUMO/actions/workflows/full-suite.yml"><img src="https://github.com/Tarard/ASTRA-SUMO/actions/workflows/full-suite.yml/badge.svg?branch=main" alt="Full Python Suite"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT License"></a>
  <a href="https://doi.org/10.5281/zenodo.22899011"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.22899011.svg" alt="DOI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/CI-SUMO%201.27.1-blue.svg" alt="CI uses SUMO 1.27.1">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#hamburg-digital-twin">Hamburg digital twin</a> ·
  <a href="docs/codex-plugin-install.md">Installation</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="examples/01_signal_control_audit/task.md">Examples</a>
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="docs/readme/README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/city-1600.webp" alt="The network ASTRA built of central Hamburg, drawn in white over the darkened aerial photo" width="100%"></a>
</p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/junction-1-1600.webp" alt="One junction group with lanes, vehicles and calibrators of the sumo-gui view over the aerial photo" width="100%"></a>
</p>

<p align="center"><sub>Central Hamburg, 4.4 km across, and one junction group, 320 m across: sumo-gui screenshots of the network ASTRA built from OpenStreetMap, half transparent over the official aerial photo. In the first picture the photo is darkened and the screenshot shown inverted, so its black roads read as white; the second has sumo-gui's own colours. Vehicles: one instant (08:30, one seed) of a run on the counts of 1 December 2026; a likeness, not a measure of accuracy. <a href="https://tarard.github.io/ASTRA-SUMO/">More pictures and the numbers</a> beside a plain OSM import and a hand-built network.<br>Aerial photo: Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, Datenlizenz Deutschland Namensnennung 2.0. Network: © OpenStreetMap contributors. Counts: Freie und Hansestadt Hamburg, dl-de/by-2-0.</sub></p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/build-1-before-1600.webp" alt="Junction 1 as netconvert imports it from OpenStreetMap, NetEdit with connections shown over the aerial photo" width="49%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/build-1-after-1600.webp" alt="Junction 1 as ASTRA builds it, NetEdit with connections shown over the aerial photo" width="49%"></a>
</p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/build-2-before-1600.webp" alt="Junction 2 as netconvert imports it from OpenStreetMap, NetEdit with connections shown over the aerial photo" width="49%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/build-2-after-1600.webp" alt="Junction 2 as ASTRA builds it, NetEdit with connections shown over the aerial photo" width="49%"></a>
</p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/build-3-before-1600.webp" alt="Junction 3 as netconvert imports it from OpenStreetMap, NetEdit with connections shown over the aerial photo" width="49%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/build-3-after-1600.webp" alt="Junction 3 as ASTRA builds it and after edits with the city's open data, NetEdit with connections shown over the aerial photo" width="49%"></a>
</p>

<p align="center"><sub>Before and after: three junctions in NetEdit's inspect mode with the connections shown, laid half transparent over the aerial photo of the same extent (134 m across, north up). Left, the roads ASTRA selects from OpenStreetMap as netconvert imports them with the options SUMO's documentation recommends (grey: footpaths). Right, ASTRA's build of the same roads, its vehicle layer; in the first two rows as the build gives it. Signalised nodes within 40 m of each place: 7 and 1, 5 and 1, 7 and 4. The three places were picked for a clear difference. The third place is one signalised intersection of the city, built in pieces on both sides of a railway; its picture on the right shows the build after edits made with ASTRA's own commands and the city's open data: the short stubs west of the railway joined and that junction area shaped after the kerbs on the aerial photo, three lanes on the east approach and two car lanes on the north one, and the lane connections of the city's lane table. In the simulation its signal nodes run the program the city recorded on 8 December 2026, 90 seconds, from a separate file; the picture still shows several signal nodes, and three movements inside the intersection are still netconvert's guess. The pair shows lanes and turns, not better traffic: in the twin, the edits and the recorded program together left the passed share unchanged and came with more collisions, and neither can be put down to the edits alone (<a href="docs/experiment-log.md#2026-12-21-intersection-937-edited-and-on-its-recorded-program">figures</a>). Unretouched screenshots of NetEdit 1.27.1 on copies of the networks, cropped and laid over the photo; the junctions were computed in memory so that NetEdit draws the connections, and nothing was saved.<br>Aerial photo, lane table and signal states: Freie und Hansestadt Hamburg (aerial photo: Landesbetrieb Geoinformation und Vermessung), Datenlizenz Deutschland Namensnennung 2.0. Network: © OpenStreetMap contributors.</sub></p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/ne-conn-r1-1200.webp" alt="NetEdit connection mode with the middle lane of the approach of counting station 0296911 selected, in the network from OpenStreetMap alone: no lane is lit green" width="49%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/ne-conn-r3-1200.webp" alt="The same in the network ASTRA made with the city's lane table: the lane ahead is lit green" width="49%"></a>
</p>

<p align="center"><sub>One counting station, before and after the city's open data. The approach of station 0296911 in NetEdit's connection mode with its middle lane clicked (cyan: the lane; bright green: the lane it leads to). Left, from OpenStreetMap alone: OpenStreetMap does not record where each lane leads, the import let the middle lane lead nowhere, and the simulated sensor agrees with the real count to 46.5 %, 15 minutes by 15 minutes (mean error 80.9 vehicles at a mean count of 151). Right, ASTRA with Hamburg's open lane table (which lane at a stop line leads to which road) and one connection its diagnosis found downstream: all three lanes go straight on, as on the street, and the agreement is 89.5 % (mean error 15.9 vehicles). 1 December 2026, all 39 stations of the area in the run, mean of five seeds; every station is enforced by a calibrator, so a high agreement shows that the network can carry the counted flow here, not that the model predicts it. <a href="https://tarard.github.io/ASTRA-SUMO/">The day curves and more pictures</a>.<br>Counts and lane table: Freie und Hansestadt Hamburg, dl-de/by-2-0. Network: © OpenStreetMap contributors. Unretouched screenshots of NetEdit 1.27.1.</sub></p>

## What ASTRA Does

<table>
<tr>
<td width="33%" valign="top">
<img src="docs/assets/theme/icon-build.svg" alt="" width="56">
<h3>Build</h3>
Build a SUMO network of any area from OpenStreetMap, with audits and a page to review it.
</td>
<td width="33%" valign="top">
<img src="docs/assets/theme/icon-calibrate.svg" alt="" width="56">
<h3>Calibrate</h3>
Reconstruct traffic demand and calibrate simulations using real sensor measurements.
</td>
<td width="33%" valign="top">
<img src="docs/assets/theme/icon-simulate.svg" alt="" width="56">
<h3>Simulate</h3>
Run further SUMO experiments from natural-language instructions.
</td>
</tr>
</table>

## What You Get

- Four skills that tell the agent the order of the work: `astra-build`, `astra-calibrate`, `astra-simulate` and `astra-report`.
- The `astra` command line and the local MCP server `astra-sumo`; the [command and MCP tool catalog](docs/mcp-tool-catalog.md) describes every command and tool.
- A build that writes the network together with its audits, a review page and a project record; see [Architecture](docs/architecture.md) for the path and its known limits.
- 64-bit Windows and Linux (tested on Ubuntu); NetEdit control runs on Windows only.

## Quick Start

**1. Install the plugin in Codex**

```powershell
codex plugin marketplace add Tarard/ASTRA-SUMO --ref main
codex plugin add astra-sumo@astra-sumo
```

**2. Ask Codex, for example**

```text
Use ASTRA to build a SUMO network from this OSM area.
Check connectivity, traffic signals, and routeability.
```

ASTRA requires Python 3.11+ and Eclipse SUMO.

Details and other hosts: [Codex plugin installation](docs/codex-plugin-install.md) · [MCP host configuration](docs/mcp-host-config.md) · [Ingolstadt example](examples/02_one_prompt_osm_network/README.md)

## How ASTRA Works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/theme/astra-framework-dark.png">
    <img src="docs/assets/theme/astra-framework-light.png" alt="ASTRA agent-driven traffic scenario construction workflow" width="100%">
  </picture>
</p>

## Hamburg Digital Twin

A whole day on a network ASTRA built from OpenStreetMap, against the city's open counting stations (1 December 2026, 15-minute counts, 15 counted road sections, 207,845 counted vehicles):

<p align="center">
  <img src="docs/assets/hamburg-digital-twin/astra-day-counts-2026-12-01.png" alt="Observed and simulated flow over 24 hours at 15 counted road sections in central Hamburg" width="100%">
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

**How close is it where it was not told?** On the larger area around this one the city counts 39 sections, and it also counts single lanes at signals. Those lanes were kept out of the fit; 56 whole road sections among them share nothing with a station. Hourly traffic there, 1 December 2026, five seeds:

| | hourly error (WAPE) | total |
|---|---|---|
| Twin for traffic volumes, `fit_method: whole_trips` | 39.0 % (37.9 to 40.2 %) | -4.2 % |
| Twin with calibrators, `fit_method: calibrators` | 63.0 % (62.3 to 64.0 %) | -57.6 % |
| A guess without a simulation: the stations' mean per lane, by road class | 55.6 % | +32.6 % |
| The same sections one week later | 9.7 % | +2.5 % |

**The volume twin beats the guess at these sections, not everywhere, and it is still far from a real day.** With Hamburg's 39 stations left out in turn, its route volumes are off by 45.7 % and the two guesses by 46.9 % (by road class) and 44.5 % (all roads together): no lead. In Paris, with the same settings, they are off by 80.2 % and the guess by 39.8 %, and the simulated runs stood in gridlock from the morning (one seed; the percentages are the volumes of the fitted routes, before any simulation). So do not trust it in a new city without this check: `holdout_rotation` leaves stations out in turn, and the report compares with the guess. At the 56 sections, on 8 December, with nothing changed, its error is 38.9 %. It drives every vehicle from the start of its trip to its end in SUMO's mesoscopic model and gives volumes, not queues or travel times: junctions hold almost nobody back there. The error is mostly traffic on the wrong roads, the same ones on every seed and on both days: if each section's daily total were right, 12.9 % would be left. The twin with calibrators meets its stations (97.2 % of the counted vehicles, no gridlock in five seeds) because a calibrator holds the count on each of them, and loses the traffic between them. A microscopic run that drives the whole trips locks in the morning peak, so queues and travel times of the whole area are not available yet. Counts: Freie und Hansestadt Hamburg, dl-de/by-2-0; Paris: Ville de Paris, Direction de la Voirie et des Déplacements, ODbL.

<details>
<summary>Reproduce these numbers</summary>

Three commands, each with a JSON request file; `astra --help` and the [command catalog](docs/mcp-tool-catalog.md) describe them.

```text
astra source hamburg source.json --json   # {"output_dir": "outputs/hh/counts", "bbox": "9.975,53.545,10.015,53.565",
                                          #  "window_begin": "2026-12-01T00:00", "window_end": "2026-12-02T00:00"}
astra build build.json --json             # {"output_dir": "outputs/hh/net", "bbox": "9.975,53.545,10.015,53.565",
                                          #  "profile": "standard", "traffic_layers": "passenger", "timeout_seconds": 1800}
astra twin build twin.json --json         # {"net_file": "<networks.passenger.path in outputs/hh/net/network-handoff.json>",
                                          #  "detectors_csv": "outputs/hh/counts/detectors.csv", "counts_csv": "outputs/hh/counts/counts.csv",
                                          #  "output_dir": "outputs/hh/twin-s1", "fit_method": "calibrators", "seed": 1, "timeout_seconds": 7000}
```

- The table is the mean of `seed` 1 to 5, every station the source command returns for the box (15 with counts), all defaults otherwise. `twin.manifest.json` records the seed and the settings of each run.
- The sections between the stations: `astra source hamburg-lane-counts` and `astra source hamburg-lanes` for the larger area and the same day, `astra calibrate lane-detectors` with `interval_s: 900` on the built network, then one detector table with the station rows and the bound lane rows, both count files in `counts_csv`, and the bound lane ids in `holdout_detectors`. The volume twin is the same `astra twin build` request with `fit_method: whole_trips`. `astra twin report` with the five output folders as `run_dirs` and the lane counts of 8 December as `repeat_counts_csv` prints the table above; it leaves out lanes that share a road or a measurement with a station and says how many. These figures were made before long runs of zeros were read as unknown, which drops one of the 56 sections and the evening of another.
- In `twin.manifest.json` the passed share is `stages.run.calibrators.passed_share`, the detector error `stages.comparison.scorecards.fit.per_interval.MAE` and the GEH figure `stages.comparison.scorecards.fit.per_hour.GEH_lt5_percent`; teleports and collisions are in `stages.run`.
- `astra build --json` prints its whole report, tens of megabytes: send it to a file. It ends with exit code 1 and `status: review_required`, because the signals wait for a person's review; the network to use is named in `network-handoff.json`.
- The larger area is the box `9.951371,53.542665,10.011227,53.569989` (39 stations with counts): put it in place of the `bbox` of the first two requests.
- The map is OpenStreetMap as downloaded in December 2026, and the build ends `review_required`; a build from a later map differs. The city's count service serves about the last two weeks, so for a later day change the window: the numbers of another day differ.

</details>

Earlier work, the reconstruction of one Hamburg corridor from the city's MAP data and aerial images (ASTRA V1), is not part of the current product path; it is kept in the git tag `research-archive-2026-12`, and [the research archive](docs/research-archive.md) records what it found.

## Documentation

| Goal | Start here |
|---|---|
| Install ASTRA | [Codex plugin installation](docs/codex-plugin-install.md), [MCP host configuration](docs/mcp-host-config.md) |
| Understand the system and its claim boundary | [Architecture](docs/architecture.md) |
| Find a command or an MCP tool | [Command and MCP tool catalog](docs/mcp-tool-catalog.md) |
| Try an example | [Signal control audit](examples/01_signal_control_audit/task.md), [Ingolstadt network from one prompt](examples/02_one_prompt_osm_network/README.md) |
| Read what earlier research found | [Research archive](docs/research-archive.md), [the archived Hamburg V1 figures](docs/hamburg-readme-case.md) |
| Everything else | [Documentation index](docs/README.md) |

## Citation

To cite ASTRA, use the metadata in [`CITATION.cff`](CITATION.cff).

ASTRA 1.3.1 is archived on [Zenodo](https://doi.org/10.5281/zenodo.22899012).
The [project DOI](https://doi.org/10.5281/zenodo.22899011) covers all ASTRA versions.

Earlier Torii releases remain in their [original Zenodo archive](https://doi.org/10.5281/zenodo.20627975).

ASTRA continues the Torii project in this repository.

## License

ASTRA-SUMO is licensed under the [MIT License](LICENSE).
