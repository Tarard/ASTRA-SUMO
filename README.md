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
| Counted vehicles that drove on from their section (the calibrators' own count) | 89.7 % |
| Mean absolute error at the detectors | 13.0 vehicles (mean count 144) |
| Inserted vehicles the calibrators took out of jams again | 15 % |
| Sections that pass under 90 % of their count | 5 of 15 (the lowest 61 %) |

`astra twin build` with `fit_method: calibrators` puts a SUMO calibrator on every counted section: it inserts the counted flow there and removes what is too much. Every vehicle of this run comes from a calibrator and drives about a kilometre. The figure therefore shows where the network can take the counted flow and where it cannot; it is not a prediction and not a validation. Stations left out of the calibration are not reproduced, and there is no out-of-sample result yet. A network a person cleaned by hand passes 96.6 % of the same kind of count on the larger area around this one; the gap is mostly lanes at junctions. Counts: Freie und Hansestadt Hamburg, dl-de/by-2-0.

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
