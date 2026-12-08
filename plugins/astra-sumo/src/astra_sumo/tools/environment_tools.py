from __future__ import annotations

from astra_sumo.core.environment import collect_environment_report


def sumo_preflight() -> dict[str, object]:
    report = collect_environment_report()
    return report.to_dict()
