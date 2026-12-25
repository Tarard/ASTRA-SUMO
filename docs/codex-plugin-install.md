# Codex Plugin Installation

`ASTRA` is distributed as a Codex plugin. Installing it provides both:

- four topic skills: `astra-build`, `astra-calibrate`, `astra-simulate`, and `astra-report`;
- the `astra-sumo` local stdio MCP server.

ASTRA supports 64-bit Windows and Linux (tested on Ubuntu). NetEdit control (`astra-netedit`, the
`astra.netedit.*` tools and `netedit_background_review.py`) drives a desktop window and runs on Windows only.
macOS is not a supported target.

The skill is the reasoning layer. The MCP server is the execution layer.

The bundled `.mcp.json` starts `scripts/run_astra_sumo.py` with
`uv run --isolated --no-project --with-requirements`. The adjacent `run_astra_sumo.requirements.txt`
holds the locked version and hash of every package. uv keeps one environment for that
list, not one for each folder, so a plugin update that keeps the list adds none. It can run
from an installed plugin cache without the repository root or a `python` command
on `PATH`. The retained `scripts/bootstrap_mcp.py` entry point checks the same
plugin-local runner and requirements file. Plugin-launched MCP sessions default to the
`default` profile. Set `ASTRA_MCP_PROFILE=netedit` for only the NetEdit loop.

Versions of the plugin up to 1.3.1 were started in another way, and uv kept an environment of about 5,000 files for
each of their folders. `uv cache prune` removes them. Close the sessions that use ASTRA first, because it waits for
running uv processes. It also removes the environment in use now; the next start builds that again from uv's cache.

After a change of the dependencies in `run_astra_sumo.py`, renew both files in `plugins/astra-sumo/scripts`:
`uv lock --script run_astra_sumo.py`, then
`uv export --script run_astra_sumo.py --frozen --no-header --no-annotate -o run_astra_sumo.requirements.txt`.

## CLI from an installed plugin

The plugin runner also provides the CLI. From the installed plugin root, use:

```powershell
uv run --isolated --no-project --python ">=3.11" --with-requirements ./scripts/run_astra_sumo.requirements.txt python ./scripts/run_astra_sumo.py --cli --help
uv run --isolated --no-project --python ">=3.11" --with-requirements ./scripts/run_astra_sumo.requirements.txt python ./scripts/run_astra_sumo.py --cli preflight --json
```

Use an absolute runner path when another directory is current. Commands written
as `astra ...` in this guide and the bundled skill are shorthand for this runner
with `--cli`. A separate global `astra` installation is not required.

For a Windows NetEdit capture, `netedit review <source.net.xml> <new-output-dir>
<source-sha256>` opens a diagnostic copy, observes it, and closes it in one process.
The copied network and review artifacts remain in the output directory. Use the
persistent NetEdit MCP profile for multi-step edits. Separate CLI `open`, `observe`,
`act`, and `close` calls do not preserve a session and are rejected before action.

The Windows runtime explicitly includes pywin32 for the target-window session.
The plugin does not bring SUMO: install Eclipse SUMO so that its programs are on `PATH`.
In a checkout, `uv sync --frozen --extra native` installs the tested SUMO 1.27.1 into
`.venv` (add `--extra dev` for the tests), and ASTRA uses it before any SUMO on `PATH`:

```bash
uv sync --frozen --extra native
.venv/bin/astra preflight --json    # Windows: .venv/Scripts/astra.exe
```

CI uses the same version on Windows and Ubuntu.

Environment reports include `python_executable` and `python_module_origins` for
`sumolib` and `traci`. Check these paths when a local run differs from CI.
A global `PYTHONPATH` can select system SUMO modules before the project environment.
For a dedicated test process, remove that variable before starting Python:

```powershell
Remove-Item -LiteralPath Env:PYTHONPATH -ErrorAction SilentlyContinue
```

This changes the current process environment. It does not change Windows user or
system settings. The recorded paths do not add a new acceptance check.

## Repository Layout

The installable plugin root is:

```text
plugins/astra-sumo
```

The plugin manifest is:

```text
plugins/astra-sumo/.codex-plugin/plugin.json
```

The repo marketplace entry is:

```text
.agents/plugins/marketplace.json
```

## Native command completion

The shared runner captures UTF-8 output through temporary files. This avoids
waiting for captured-pipe EOF during Windows error shutdown. Reports retain
stdout, stderr, return codes, and timeout status in the existing format.

For known SUMO executables, `Quitting (on error)` starts a one-second exit grace
period. A process that remains active is stopped with its owned process tree.
The result is `fail` with the native error text. A silent deadline expiry remains
`timeout`. Text from unrelated commands does not trigger this SUMO rule.
After a forced stop, the return code describes termination, not a normal SUMO
exit. Output files from failed runs can be incomplete. Keep their failure status
when inspecting those files.
Other nonzero exits include the observed return code in `error`, even when the
process writes no output. This retains crash evidence without guessing its cause.

The runner handles finite foreground commands. Detached service launchers need
their own lifecycle handling. Native observation helpers also own and reap
their SUMO process when a TraCI connection fails.
Teacher replay and intersection load and compilation checks use the same runner.

The underlying native shutdown fault remains unexplained. The current local
native and launcher baselines exited normally; a controlled hanging process
tests the error path. Windows CI also exercises twenty native rejection runs.

## Local Development Install

From a local checkout, add the repository as a local marketplace:

```powershell
codex plugin marketplace add <path-to-this-repo>
codex plugin add astra-sumo@astra-sumo
```

Start a new Codex thread after installing or reinstalling so the skill and MCP tools are discovered in the new session.

## GitHub Install Shape

For a GitHub source, the expected marketplace command is:

```powershell
codex plugin marketplace add Tarard/ASTRA-SUMO --ref main
codex plugin add astra-sumo@astra-sumo
```

If the Codex CLI reports a marketplace-source mismatch, verify that `.agents/plugins/marketplace.json` points to `./plugins/astra-sumo`.

## What it can do

`astra --help` lists the commands. The [command and tool catalog](mcp-tool-catalog.md) describes each command and
every MCP tool, and the four skills say in which order to call them for a request.
