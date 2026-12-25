# Local MCP Host Configuration

ASTRA is a local stdio MCP server. Install `uv`, then configure the host with an
absolute path to the plugin's PEP 723 runner. The adjacent script lock supplies
the Python dependencies. The host does not need a separate Python interpreter or
`PYTHONPATH` setting.

Example host configuration:

```json
{
  "mcpServers": {
    "astra-sumo": {
      "command": "uv",
      "args": [
        "run",
        "--isolated",
        "--no-project",
        "--python",
        ">=3.11",
        "--with-requirements",
        "C:\\path\\to\\astra-sumo\\scripts\\run_astra_sumo.requirements.txt",
        "python",
        "C:\\path\\to\\astra-sumo\\scripts\\run_astra_sumo.py"
      ],
      "env": {
        "SUMO_HOME": "C:\\Program Files\\Eclipse\\sumo"
      }
    }
  }
}
```

On Linux, use a path such as `/home/you/astra-sumo/scripts/run_astra_sumo.py`, and `/usr/share/sumo` as `SUMO_HOME`
when SUMO comes from the Ubuntu package.

If the package is installed in the host's Python environment, the installed
`astra-sumo` console script is also available.

To mask names, paths, coordinates and count rows in what the tools return, add `ASTRA_MASK_DIR` with a local folder
to `env`; see [Output masking](mcp-tool-catalog.md#output-masking). It reduces what is sent; it is not anonymisation.

The server communicates with the MCP host through stdio. SUMO subprocess stdout and stderr are captured by the tool code and returned to the host as structured fields.
