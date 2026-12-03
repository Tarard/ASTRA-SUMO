"""Core helpers for ASTRA."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys
from pathlib import Path

# The Hamburg, junction, reference, network, tls and road modules moved from this directory into the packages below under their
# own file names. Frozen benchmark scripts cannot be edited (their manifests record their hashes) and still
# import ``astra_sumo.core.<module>``, so that name resolves to the moved module: one module object, two names.
_MOVED_PACKAGES = ("hamburg", "junction", "reference", "network", "tls", "road")
_PREFIX = __name__ + "."


class _AliasLoader(importlib.abc.Loader):
    def __init__(self, module):
        self._module = module
        self._spec = module.__spec__

    def create_module(self, spec):
        return self._module

    def exec_module(self, module):
        module.__spec__ = self._spec


class _MovedModuleFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith(_PREFIX):
            return None
        rest = fullname[len(_PREFIX):]
        head = rest.split(".", 1)[0]
        here = Path(__file__).parent
        if head in _MOVED_PACKAGES or (here / f"{head}.py").exists() or (here / head).is_dir():
            return None
        for package in _MOVED_PACKAGES:
            if (here / package / f"{head}.py").is_file() or (here / package / head / "__init__.py").is_file():
                module = importlib.import_module(f"{_PREFIX}{package}.{rest}")
                return importlib.machinery.ModuleSpec(fullname, _AliasLoader(module))
        return None


if not any(isinstance(finder, _MovedModuleFinder) for finder in sys.meta_path):
    sys.meta_path.insert(0, _MovedModuleFinder())
