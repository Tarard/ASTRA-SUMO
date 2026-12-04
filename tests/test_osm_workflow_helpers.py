"""Contract tests for the ``osm_workflow_helpers`` compatibility extraction."""

from __future__ import annotations

import inspect
from pathlib import Path

from astra_sumo.core import osm_workflow as facade
from astra_sumo.core.osm_workflow import helpers as helpers_module

SCRATCH = Path(Path.cwd().anchor) / "scratch"  # absolute on every platform


def _defined_functions(module: object) -> list[str]:
    """Function names whose definitions live in ``module`` (not re-imports)."""
    return [
        name
        for name, value in inspect.getmembers(module, inspect.isfunction)
        if getattr(value, "__module__", None) == module.__name__
    ]


def test_facade_reexports_every_helper_function() -> None:
    helper_functions = _defined_functions(helpers_module)
    missing = [name for name in helper_functions if not hasattr(facade, name)]
    assert missing == [], missing

    mismatched = [
        name
        for name in helper_functions
        if getattr(facade, name) is not getattr(helpers_module, name)
    ]
    assert mismatched == [], mismatched

