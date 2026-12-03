"""One reading of what a command runner returned."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal


def command_result_dict(result: Any, *, unknown: Literal["fail", "raise", "attributes"] = "fail") -> dict[str, Any]:
    """The report of a command result as a new dict that always says whether the command passed.

    A result with ``to_dict`` (``CommandResult``), a mapping or a pydantic model is copied. A report that has a
    ``returncode`` but no ``status`` gets ``pass`` for 0 and ``fail`` otherwise. ``unknown`` says what any other
    object becomes: a ``fail`` report naming its type, a ``TypeError``, or a report read from its ``status``,
    ``returncode``, ``stdout``, ``stderr`` and ``error`` attributes.
    """
    if hasattr(result, "to_dict"):
        report = dict(result.to_dict())
    elif isinstance(result, Mapping):
        report = dict(result)
    elif hasattr(result, "model_dump"):
        report = dict(result.model_dump(mode="json"))
    elif unknown == "raise":
        raise TypeError(f"unsupported command result: {type(result).__name__}")
    elif unknown == "attributes":
        report = {"returncode": getattr(result, "returncode", None), "stdout": getattr(result, "stdout", ""),
                  "stderr": getattr(result, "stderr", ""), "error": getattr(result, "error", "")}
        if hasattr(result, "status"):
            report["status"] = result.status
    else:
        report = {"status": "fail", "returncode": None, "stdout": "", "stderr": "",
                  "error": f"unexpected command result type: {type(result).__name__}"}
    if "status" not in report and "returncode" in report:
        report["status"] = "pass" if report["returncode"] == 0 else "fail"
    return report
