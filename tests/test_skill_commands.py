"""Skills are command maps: every ASTRA command, MCP tool and plugin script they name must exist."""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import anyio

from astra_sumo import cli
from astra_sumo.server import SUPPORTED_MCP_PROFILES, create_server

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "astra-sumo"
# Upstream MIT skill bodies bundled byte-for-byte in astra-report; they name no ASTRA code.
VENDORED = {"asd-ste100-skill.md", "humanizer-skill.md"}


def _commands(parser: argparse.ArgumentParser, prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    found: set[tuple[str, ...]] = set()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                found.add((*prefix, name))
                found |= _commands(child, (*prefix, name))
    return found


def _skill_files() -> list[Path]:
    return [path for path in sorted((PLUGIN / "skills").rglob("*.md")) if path.name not in VENDORED]


def named_commands(markdown: str) -> set[tuple[str, ...]]:
    """`astra <group> [<subcommand>]` as written in code spans; words after a placeholder or option are arguments."""
    found = set()
    for span in re.findall(r"`([^`\n]+)`", markdown):
        match = re.match(r"astra ((?:[a-z][a-z-]*)(?: [a-z][a-z-]*)?)(?= |$)", span)
        if match:
            found.add(tuple(match.group(1).split()))
    return found


def test_named_commands_reads_groups_and_subcommands() -> None:
    text = "Run `astra build <request.json> --json`, then `astra network audit <net.xml> <dir>` or `astra preflight`."

    assert named_commands(text) == {("build",), ("network", "audit"), ("preflight",)}


def test_skills_name_only_commands_that_exist() -> None:
    existing = _commands(cli._build_parser())
    missing = []
    for path in _skill_files():
        for command in sorted(named_commands(path.read_text(encoding="utf-8"))):
            # `astra network audit` names a subcommand; `astra build <file>` reads as ("build",).
            if command not in existing and command[:1] not in existing:
                missing.append(f"{path.relative_to(ROOT)}: astra {' '.join(command)}")
            elif len(command) == 2 and command not in existing and (command[0],) in existing:
                has_children = any(len(other) == 2 and other[0] == command[0] for other in existing)
                if has_children:
                    missing.append(f"{path.relative_to(ROOT)}: astra {' '.join(command)}")
    assert missing == []


def test_skills_name_only_mcp_tools_that_exist() -> None:
    tools = {tool.name for profile in SUPPORTED_MCP_PROFILES for tool in anyio.run(create_server(profile).list_tools)}
    missing = []
    for path in _skill_files():
        for name in sorted(set(re.findall(r"`(astra\.[a-z_.]+)`", path.read_text(encoding="utf-8")))):
            if name not in tools and not name.endswith(".") and "*" not in name:
                missing.append(f"{path.relative_to(ROOT)}: {name}")
    assert missing == []


def test_skills_name_only_plugin_scripts_that_exist() -> None:
    scripts = {path.name for path in (PLUGIN / "scripts").glob("*.py")}
    missing = []
    for path in _skill_files():
        for name in sorted(set(re.findall(r"`(?:[\w./-]*/)?([a-z_]+\.py)`", path.read_text(encoding="utf-8")))):
            if name.startswith(("run_", "netedit_", "bootstrap_", "build_")) and name not in scripts:
                missing.append(f"{path.relative_to(ROOT)}: {name}")
    assert missing == []
