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
        "--frozen",
        "--script",
        "C:\\path\\to\\astra-sumo\\scripts\\run_astra_sumo.py"
      ],
      "env": {
        "SUMO_HOME": "C:\\Program Files\\Eclipse\\sumo"
      }
    }
  }
}
```

If the package is installed in the host's Python environment, the installed
`astra-sumo` console script is also available.

To mask names, paths, coordinates and count rows in what the tools return, add `ASTRA_PRIVACY_DIR` with a local folder
to `env`; see [Privacy filter](mcp-tool-catalog.md#privacy-filter) for what it does and does not cover.

The server communicates with the MCP host through stdio. SUMO subprocess stdout and stderr are captured by the tool code and returned to the host as structured fields.
