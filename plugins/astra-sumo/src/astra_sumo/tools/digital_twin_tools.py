from __future__ import annotations

from pathlib import Path
from typing import Any

from astra_sumo.core.route_sampler import run_route_sampler
from astra_sumo.core.tls.tls_replay import run_tls_detector_replay



def sumo_detector_route_sampler_calibrate(
    candidate_manifest_csv: str,
    edge_data_file: str,
    output_dir: str,
    prefix: str = "detector_demand",
    begin: int = 0,
    end: int = 7200,
    interval: int = 900,
    seed: int = 42,
    optimize: str | None = None,
    route_sampler_script: str | None = None,
    timeout_seconds: float = 300.0,
) -> dict[str, Any]:
    try:
        return run_route_sampler(
            candidate_manifest_csv=_existing_file(candidate_manifest_csv, "candidate_manifest_csv"),
            edge_data_file=_existing_file(edge_data_file, "edge_data_file"),
            output_dir=_output_dir(output_dir),
            prefix=prefix,
            begin=begin,
            end=end,
            interval=interval,
            seed=seed,
            optimize=optimize,
            route_sampler_script=Path(route_sampler_script) if route_sampler_script else None,
            timeout_seconds=timeout_seconds,
        )
    except (OSError, ValueError) as exc:
        return {
            "status": "fail",
            "claim_status": "construction-invalid",
            "error": str(exc),
        }


def sumo_digital_twin_replay_validate(
    net_file: str,
    route_file: str,
    e1_additional_file: str,
    e2_additional_file: str,
    tls_events_csv: str,
    expected_counts_csv: str,
    output_dir: str,
    prefix: str = "digital_twin_replay",
    replay_end: float = 7200.0,
    completion_end: float = 10800.0,
    step_length: float = 1.0,
    sumo_binary: str = "sumo",
    comparison_begin: float = 0.0,
    comparison_end: float | None = None,
) -> dict[str, Any]:
    try:
        return run_tls_detector_replay(
            net_file=_existing_file(net_file, "net_file"),
            route_file=_existing_file(route_file, "route_file"),
            e1_additional_file=_existing_file(e1_additional_file, "e1_additional_file"),
            e2_additional_file=_existing_file(e2_additional_file, "e2_additional_file"),
            tls_events_csv=_existing_file(tls_events_csv, "tls_events_csv"),
            expected_counts_csv=_existing_file(expected_counts_csv, "expected_counts_csv"),
            output_dir=_output_dir(output_dir),
            prefix=prefix,
            replay_end=replay_end,
            completion_end=completion_end,
            step_length=step_length,
            sumo_binary=sumo_binary,
            comparison_begin=comparison_begin,
            comparison_end=comparison_end,
        )
    except (OSError, ValueError) as exc:
        return {
            "status": "fail",
            "claim_status": "construction-invalid",
            "error": str(exc),
        }


def _existing_file(value: str, field_name: str) -> Path:
    path = Path(value)
    if not value or not path.is_file():
        raise ValueError(f"{field_name} must point to an existing file: {value}")
    return path


def _output_dir(value: str) -> Path:
    if not value.strip():
        raise ValueError("output_dir is required")
    path = Path(value)
    path.mkdir(parents=True, exist_ok=True)
    return path
