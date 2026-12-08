from __future__ import annotations

from pathlib import Path

from astra_sumo.evidence.config_preflight import preflight_pair
from astra_sumo.evidence.output_inspection import inspect_output_pair


def sumo_config_pair_preflight(baseline_config: str, variant_config: str) -> dict[str, object]:
    return preflight_pair(Path(baseline_config), Path(variant_config)).to_dict()


def sumo_compare_outputs(
    *,
    baseline_summary: str | None = None,
    baseline_tripinfo: str | None = None,
    variant_summary: str | None = None,
    variant_tripinfo: str | None = None,
) -> dict[str, object]:
    return inspect_output_pair(
        baseline_summary=Path(baseline_summary) if baseline_summary else None,
        baseline_tripinfo=Path(baseline_tripinfo) if baseline_tripinfo else None,
        variant_summary=Path(variant_summary) if variant_summary else None,
        variant_tripinfo=Path(variant_tripinfo) if variant_tripinfo else None,
    ).to_dict()
