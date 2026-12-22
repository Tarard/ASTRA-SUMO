# ASTRA Documentation

Product behaviour and claims are defined by the top-level [`README.md`](../README.md) and
[Architecture](architecture.md). Contributor rules are in [`AGENTS.md`](../AGENTS.md).

| Goal | Start here |
|---|---|
| Install ASTRA | [Codex plugin installation](codex-plugin-install.md), [MCP host configuration](mcp-host-config.md) |
| Understand the system and its claim boundary | [Architecture](architecture.md) |
| See the Hamburg results in detail and reproduce them | [The Hamburg twin](hamburg-twin.md) |
| Find a command or an MCP tool | [Command and MCP tool catalog](mcp-tool-catalog.md), [Skill integration](skill-integration.md) |
| Build a network from OSM | [OSM source patterns](osm-source-patterns.md), [Road hierarchy and selection](road-hierarchy.md), [OSM way fragments and road axes](osm-way-fragmentation.md), [Ingolstadt example](../examples/02_one_prompt_osm_network/README.md) |
| Edit a network | [Scoped road-network edits](network-edit-operations.md), [Local edit applicability](edit-specific-applicability.md) |
| Measure and review a network | [Road-network calibration](network-calibration.md), [Network review over aerial imagery](network-aerial-review.md), [Motion review from SUMO runs](motion-review.md), [Load replay on several networks](load-replay.md) |
| Diagnose signal control | [Common SUMO signal-control failures](common-sumo-signal-control-failures.md) |
| See the archived Hamburg V1 figures | [Hamburg README case](hamburg-readme-case.md) |
| Read what earlier research found | [Research archive](research-archive.md) |
| See which problems were met and what settled them | [Experiment log](experiment-log.md) |
| See how a change is tested before it is kept | [How a change is tested](testing-method.md) |
| Read the course of the project | [Project history](project-history.md) |

Runnable examples live under [`examples/`](../examples/), command-line entry points under
[`plugins/astra-sumo/scripts/`](../plugins/astra-sumo/scripts/), and draft release material under
[`release/`](release/). Research lines, the Hamburg reconstruction workflow and the benchmark packages were
removed from the main branch; they are kept in the git tag `research-archive-2026-12`.
