<p align="center">
  <img src="docs/assets/banner.png" alt="ASTRA for SUMO" width="100%">
</p>

# ASTRA

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.22899011.svg)](https://doi.org/10.5281/zenodo.22899011)

<p align="center">
  <strong>Automated Simulation of TRAnsportation networks for SUMO</strong>
</p>

<p align="center">
  ASTRA turns real-world traffic data and natural-language tasks into SUMO simulations.
</p>

<p align="center">
  <a href="docs/codex-plugin-install.md">Installation</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="examples/01_signal_control_audit/task.md">Examples</a> ·
  <a href="LICENSE">MIT License</a>
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="docs/readme/README.zh-CN.md">简体中文</a> ·
  <a href="docs/readme/README.de.md">Deutsch</a>
</p>

<p align="center">
  <img src="docs/assets/astra-framework.png" alt="ASTRA agent-driven traffic scenario construction workflow" width="100%">
</p>

## What ASTRA Does

<table>
<tr>
<td width="33%" valign="top">
<h3>Build</h3>
Build SUMO networks from OpenStreetMap, vehicle trajectory data, and road construction maps.
</td>
<td width="33%" valign="top">
<h3>Calibrate</h3>
Reconstruct traffic demand and calibrate simulations using real sensor measurements.
</td>
<td width="33%" valign="top">
<h3>Simulate</h3>
Run further SUMO experiments from natural-language instructions.
</td>
</tr>
</table>

## How ASTRA Works in Codex

<p align="center">
  <img src="docs/assets/astra-codex-workflow.png" alt="Illustrated example of ASTRA building and reviewing a SUMO simulation in Codex" width="100%">
</p>

## Quick Start

```powershell
codex plugin marketplace add Tarard/ASTRA-SUMO --ref main
codex plugin add astra-sumo@astra-sumo
```

Then ask Codex, for example:

```text
Use ASTRA to build a SUMO network from this OSM area.
Check connectivity, traffic signals, and routeability.
```

ASTRA requires Python 3.11+ and Eclipse SUMO.

ASTRA continues the Torii project in this repository.

## Hamburg Digital Twin

A whole day on a network ASTRA built from OpenStreetMap, against the city's open counting stations (1 December 2026, 15-minute counts, 15 counted road sections, 207,845 counted vehicles):

<p align="center">
  <img src="docs/assets/hamburg-digital-twin/astra-day-counts-2026-12-01.png" alt="Observed and simulated flow over 24 hours at 15 counted road sections in central Hamburg" width="100%">
</p>

| | 15-minute intervals |
|---|---|
| Counted vehicles that came onto their section (the calibrators' own count) | 97.0 % (96.5 to 97.8 % over five seeds) |
| Mean absolute error at the detectors | 5.4 vehicles (mean count 144) |
| Intervals with GEH below 5 at the detectors | 95 % |
| Counted vehicles that could not be put on their section | 3.0 % |
| Sections that pass under 90 % of their count | 1 or 2 of 15 (the lowest 68 to 78 %) |
| Teleports and collisions in the day | 79 (10 to 193) and 4 (0 to 9) |

`astra twin build` with `fit_method: calibrators` puts a SUMO calibrator on every counted section: it inserts the counted flow there and removes what is too much. Every vehicle of this run comes from a calibrator and drives about a kilometre; no vehicle is deleted out of a queue. The figure (one of the five seeds) therefore shows where the network can take the counted flow and where it cannot; the stations are enforced, so it is not a prediction and not a validation. Stations left out of the calibration are not reproduced, and there is no out-of-sample result yet. The signal programs are netconvert's, planned for this passenger network by the twin, not observed ones. On the larger area around this one the city counts 39 sections. With all of them, the network ASTRA builds from the map of December 2026 passes 92.6 % (86.1 to 94.9 % over five seeds; detector error 9.8 vehicles at a mean count of 118, GEH below 5 in 92 % of the intervals, 4 to 15 sections under 90 %). On the 22 of them that also lie on a network a person cleaned by hand in 2020, ASTRA's network passes 96.7 % (96.5 to 96.9 %) and the hand-cleaned one 96.0 % (94.9 to 98.0 %), five seeds each; built from the map of 2020 and with the signal programs of its multimodal master, ASTRA's network passed 83.6 % there. Counts: Freie und Hansestadt Hamburg, dl-de/by-2-0.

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
- The larger area is the box `9.951371,53.542665,10.011227,53.569989` (39 stations with counts). The 22 stations of the comparison with the hand-cleaned network are those that lie on that network; keep their rows of both tables: `hh_0259921`, `hh_0264961`, `hh_0272981`, `hh_0273981`, `hh_0274921`, `hh_0285941`, `hh_0296911`, `hh_0296951`, `hh_0296981`, `hh_0297981`, `hh_0300981`, and the same ids ending in `2` (the other direction).
- The map is OpenStreetMap as downloaded in December 2026, and the build ends `review_required`; a build from a later map differs. The city's count service serves about the last two weeks, so for a later day change the window: the numbers of another day differ.

</details>

ASTRA V1 reconstructed a real traffic corridor in central Hamburg from official traffic data and aerial imagery.

<p align="center">
  <img src="docs/assets/hamburg-digital-twin/torii-v1-corridor-aerial-sensors.png" alt="ASTRA V1 reconstructed Hamburg corridor over aerial imagery, with lane connections and virtual sensors" width="100%">
</p>

<p align="center"><sub>ASTRA V1 corridor over aerial imagery, with lane connections and virtual sensors.</sub></p>

ASTRA combines official traffic data, aerial imagery, and SUMO network reconstruction in one workflow.

<p align="center">
  <img src="docs/assets/hamburg-digital-twin/torii-v1-four-stage-comparison.png" alt="LSA118 reconstruction in four stages: official MAP endpoints and headings, reconstructed curves, and SUMO lane connections before and after cleaning" width="100%">
</p>

<p align="center"><sub>LSA118 reconstruction: official MAP endpoints and headings, reconstructed curves, and lane connections before and after cleaning.</sub></p>

These figures show the Binnenalster / Ring1 case around LSA118. They come from the V1 reconstruction workflow, which is kept in the git tag `research-archive-2026-12` and is not part of the current product path. Its count-calibration results were being revalidated when it was archived; no verified error value is published here. See [where the figures come from](docs/hamburg-readme-case.md) and [what the research found](docs/research-archive.md).

## Documentation

[Architecture](docs/architecture.md) ·
[Installation](docs/codex-plugin-install.md) ·
[Documentation](docs/README.md) ·
[Examples](examples/01_signal_control_audit/task.md)

## License

ASTRA-SUMO is licensed under the [MIT License](LICENSE).

ASTRA 1.3.1 is archived on [Zenodo](https://doi.org/10.5281/zenodo.22899012).
The [project DOI](https://doi.org/10.5281/zenodo.22899011) covers all ASTRA versions.

Earlier Torii releases remain in their [original Zenodo archive](https://doi.org/10.5281/zenodo.20627975).
