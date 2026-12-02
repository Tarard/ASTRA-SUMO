# MATSim Network Import

Use this when the source is a MATSim `network_v2` file and the user wants a SUMO network that keeps every MATSim value.

## Route

- MCP: `astra.network.import_matsim`.
- CLI: `astra network import-matsim <network.xml[.gz]> <new-output-dir> --name <stem> --json`.
- To cut a region, pass a GeoJSON polygon with `--boundary` (and `--boundary-crs` when it is not EPSG:4326).
  Use `--rule touch` to keep links that touch or cross the area, `--rule inside` for links with both nodes inside.
- To leave out a mode, pass `--exclude-modes pt`. Only links whose modes are all excluded are dropped; mixed links stay whole.

Do not use netconvert's own `--matsim-files` import for a lossless result: it drops self-loop links and rounds values.

## Reading the Result

- `measured`: the MATSim file rebuilt from the SUMO net and the sidecar has the source values, and the SUMO connections equal the MATSim transitions that share a mode. The report also says whether the rebuild is byte-identical.
- `no_effect`: the extract kept no link. Check the boundary, its CRS, the rule, and the excluded modes.
- `blocked`: read `reasons`. The importer stops instead of editing values. Typical causes are tabs or line breaks in values, `disallowedNextLinks` turn restrictions, `z` on only some nodes, and modes without a vClass mapping (pass a mode-map JSON).

## What the SUMO Net Does Not Prove

- Signal timing, road priorities, lane-level connections, and junction shapes come from netconvert. Link shapes are straight lines with the MATSim length.
- SUMO does not use MATSim capacity or flow values; they stay in `matsim:*` params.
- A self-loop link becomes an edge to `<id>__loop` plus a 0.1 m `<id>__loop_return` edge; a MATSim route through it needs the return edge after it.
- A region cut can break strong connectivity near the boundary and can keep very long links that cross it. Say so when it matters for the task.
- Keep the `.matsim-meta.json` sidecar next to the net; the rebuild needs it.
