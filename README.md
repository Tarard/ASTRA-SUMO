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

<p align="center"><sub>Central Hamburg (4.4 km across, not the whole city) and one junction group (320 m across): the network ASTRA built from OpenStreetMap, drawn by sumo-gui over the city's aerial photo; in the first picture the photo is darkened and the network shown in white. Vehicles: one instant, 08:30, one seed, counts of 1 December 2026; a likeness, not a measure of accuracy. <a href="https://tarard.github.io/ASTRA-SUMO/">More pictures</a>, and the network beside a plain OSM import and a hand-built one.<br>Aerial photo: Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, Datenlizenz Deutschland Namensnennung 2.0. Network: © OpenStreetMap contributors. Counts: Freie und Hansestadt Hamburg, dl-de/by-2-0.</sub></p>

## Four Contributions, and What You Can Check Today

**1. City models from real data, by fixed commands.** An agent runs four steps, Build, Review, Calibrate and Twin, as `astra` commands: a network of any area from OpenStreetMap, the city's own traffic counts, a simulated day and a report on how close it is. [Commands read the open counts](docs/mcp-tool-catalog.md) of Hamburg, Paris and Zurich, and Hamburg's road volumes, lane table and recorded signals. For any other city there is a [guide](plugins/astra-sumo/skills/astra-calibrate/references/find-open-data.md): given only that page, an agent found and listed the open data of Basel. [Reproduce the Hamburg day](docs/hamburg-twin.md#reproduce-these-numbers). The work saved is not measured yet.

**2. Local first.** Raw data and computation stay on your machine; a language model sees only what the commands print, and optional output masking reduces that further ([it is not anonymisation](docs/hamburg-twin.md#output-masking)). For aerial photos, ASTRA draws a junction over the photo, a model proposes edits, a person decides, and `astra network verify-edit` checks each edit ([test and its limits](docs/hamburg-twin.md#photo-readings)). Small local models are planned, not shown.

**3. Evidence tiers.** Each kind of data allows certain checks and no others:

| Tier | Data | What it can check | What Hamburg shows |
|---|---|---|---|
| 0 | OpenStreetMap | whether the network builds, connects and runs | 183 km of car road built and running; open questions are listed for a person |
| 1 | + counting stations | whether the network can carry the counted traffic | 97.2 % of the counted vehicles came onto their section |
| 2 | + the city's lane table; counts of single lanes, kept out of the fit | which lane leads where; how close the twin is between the stations | 99.7 % came onto their section; no clear gain between the stations yet. More counted sections improve the road volume table, not the simulated volumes between the counters |
| 3 | + recorded signals | whether the traffic runs under the real signal times | runs as an option; no gain shown (92.0 % against 96.0 % with built programs), and the record covers 33 of 281 signal controllers |

**4. Repeatable tests in several cities.**
- *Exam on hand-made networks:* ASTRA rebuilt 16 published networks from OpenStreetMap and drove the same trips on them, ten seeds each. In 12 of them at least 99.9 % of the trips arrive; the weakest are Brunswick (87 %) and Luxembourg (84 %). [All cases and limits](docs/hamburg-twin.md#the-exam-on-hand-made-networks).
- *Hamburg:* measured below.
- *Paris:* poor so far. At counting stations left out in turn the volume twin is off by 80.2 %, a guess without a simulation by 39.8 %, and the simulated runs jam. Note: this was measured with a software fault that dropped 10,281 good routes of the 28,148 drawn for Paris (100 of 29,561 for Hamburg). The fault is fixed in [PR #92](https://github.com/Tarard/ASTRA-SUMO/pull/92). These runs have not been repeated with the fix yet. In one pair of runs with calibrators the fix did not help: the jam came earlier (07:00 instead of 08:00). Paris will be run again with the final version. Counts: Ville de Paris, Direction de la Voirie et des Déplacements, ODbL.
- *Zurich:* ASTRA reads the counts; there is no result yet.

## Hamburg Digital Twin

Central Hamburg, about 4.0 x 3.0 km, not the whole city: 183 km of car road, counted per direction, and 281 signal controllers, pedestrian crossings among them. One day, 1 December 2026, with 39 counting stations as input. The table compares hourly traffic at 56 road sections the twin was **not** told about; mean of five seeds:

| | Twin for volumes (`whole_trips`) | Twin with calibrators (`calibrators`) | Guess without a simulation | 12 other real Tuesdays |
|---|---|---|---|---|
| Hourly error (WAPE) | 39.0 % | 63.0 % | 55.6 % | 16.2 % (single days 8.7 to 25.3 %; one week later 9.7 %) |
| Total traffic | -4.2 % | -57.6 % | +32.6 % | -0.5 % |
| Hours inside the band of real days | 48.9 % | 32.8 % | not computed | 94.5 % (lowest day 89.8 %) |
| Hours with GEH below 5 | 50.3 % | 28.3 % | 35.5 % | 84.7 % |
| Vehicles that drove to a station themselves | unknown: no calibrators, nothing to compare | 50.7 % | - | - |
| Gridlock | none in 5 runs | none in 5 runs | - | - |

**More counters do not help this twin yet.** With 76 or 77 counted sections as input instead of 39, the guess by road class improves from 55.6 to 38.3 %, while the volume twin shows no gain: 39.0 % before, 44.0 % after, worse in two of three splits and better in one. 7 of its 15 runs jam ([log](docs/experiment-log.md)). Where a city counts many roads, use the road volume table (`road-volumes.csv`): for each road it takes a count, a volume from a table you give it, or that guess, not the simulation.

- **Hourly error:** the differences between twin and count, hour by hour, as a share of the counted traffic. **Total traffic:** too much or too little overall.
- **Band:** where one more real day would lie in 95 % of the hours. It is wide, 39.7 % of the mean to either side, so it is easy to hit; read it with the total. **GEH below 5:** the usual engineering limit for an hourly count.
- **Drove there themselves:** the rest was put there or taken out by a calibrator. **Gridlock:** an hour in which most vehicles stand.

**The volume twin beats the guess here, not everywhere, and it is still far from a real day.** It gives volumes, not queues or travel times. At Hamburg stations left out in turn it has no lead (45.7 % against 46.9 %), and in Paris it is far worse than the guess (see the note on Paris above). So check it in every new city: `holdout_rotation` does that. The twin with calibrators is further off than the guess, also with the city's lane table: 61.0 % against 51.9 %, on a slightly different set of 56 sections.

### At the Stations: Met by Construction

A calibrator holds the count at every station: it puts vehicles in and takes them out. These numbers are therefore no prediction. They show what the network can carry.

| 1 December 2026, five seeds | Counted vehicles that came onto their section | Mean absolute error per 15 minutes |
|---|---|---|
| 39 stations, OpenStreetMap alone | 97.2 % (96.7 to 97.6 %) | 4.2 vehicles (mean count 118) |
| 39 stations, with the city's lane table | 99.7 % (99.6 to 99.7 %) | 1.3 vehicles |
| 15 stations, a smaller area, OpenStreetMap alone | 98.5 % (98.0 to 99.0 %) | 3.4 vehicles (mean count 144) |

About 47 % of the vehicles at the 39 stations are put there by the calibrators. The networks were built on 21 December 2026; today's version would build slightly different ones. [Details, limits and the commands to reproduce this](docs/hamburg-twin.md).

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/ne-conn-r1-1200.webp" alt="NetEdit connection mode with the middle lane of the approach of counting station 0296911 selected, in the network from OpenStreetMap alone: no lane is lit green" width="49%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="docs/site/img/ne-conn-r3-1200.webp" alt="The same in the network ASTRA made with the city's lane table: the lane ahead is lit green" width="49%"></a>
</p>

<p align="center"><sub>Why the lane table matters: the approach of station 0296911 in NetEdit, its middle lane clicked (cyan; bright green: the lane it leads to). Left, OpenStreetMap alone does not say where each lane leads, and the middle lane leads nowhere: the simulated sensor agrees with the count to 46.5 %. Right, with Hamburg's lane table and one connection ASTRA's diagnosis found downstream: 89.5 %. Measured on 16 December 2026 with the build of that time. The build of 21 December reaches 67.8 % (64.7 to 70.9 %) alone and 94.9 % (94.5 to 95.3 %) with the lane table, without a hand-made connection. Agreement: 100 % minus the 15-minute errors as a share of the count. <a href="https://tarard.github.io/ASTRA-SUMO/">Day curves and more pictures</a>.<br>Counts and lane table: Freie und Hansestadt Hamburg, dl-de/by-2-0. Network: © OpenStreetMap contributors. Unretouched screenshots of NetEdit 1.27.1.</sub></p>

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

<p align="center"><sub>Three junctions in NetEdit over the aerial photo, connections shown, picked for a clear difference. Left, a plain netconvert import; right, ASTRA's build of the same roads. The third one is shown after edits with the city's open data; they give closer lanes and turns, not better traffic. <a href="docs/hamburg-twin.md#the-three-junctions">What was done, and what is still a guess</a>.<br>Aerial photo: Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, Datenlizenz Deutschland Namensnennung 2.0. Network: © OpenStreetMap contributors. Lane table: Freie und Hansestadt Hamburg, dl-de/by-2-0. Unretouched screenshots of NetEdit 1.27.1.</sub></p>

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

**Without Codex, from a checkout** (Linux; on Windows the program is `.venv/Scripts/astra.exe`)

```bash
git clone https://github.com/Tarard/ASTRA-SUMO && cd ASTRA-SUMO
uv sync --frozen --extra native
.venv/bin/astra preflight --json
```

ASTRA requires [uv](https://docs.astral.sh/uv/), Python 3.11+ and Eclipse SUMO. `--extra native` installs the tested SUMO into `.venv`; with the plugin, SUMO has to be installed on the machine.

Details and other hosts: [Codex plugin installation](docs/codex-plugin-install.md) · [MCP host configuration](docs/mcp-host-config.md) · [Ingolstadt example](examples/02_one_prompt_osm_network/README.md)

## How ASTRA Works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/theme/astra-framework-dark.png">
    <img src="docs/assets/theme/astra-framework-light.png" alt="ASTRA agent-driven traffic scenario construction workflow" width="100%">
  </picture>
</p>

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
