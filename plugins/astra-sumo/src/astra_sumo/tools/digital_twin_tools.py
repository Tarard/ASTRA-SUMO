from __future__ import annotations

from pathlib import Path
from typing import Any

from astra_sumo.core.artifact_io import write_json_atomic
from astra_sumo.core.detector_twin import run_detector_twin
from astra_sumo.core.digests import file_sha256
from astra_sumo.core.route_sampler import run_route_sampler
from astra_sumo.core.tls.tls_replay import run_tls_detector_replay
from astra_sumo.core.twin_report import comparable_days, load_run, report_text, twin_report
from astra_sumo.core.twin_vehicle_type import fit_vehicle_type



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


def sumo_twin_vehicle_type(
    evidence: dict[str, Any],
    output_dir: str,
    sumo_binary: str = "sumo",
    netconvert_binary: str = "netconvert",
    timeout_seconds: float = 600.0,
) -> dict[str, Any]:
    """Fit a car type to cited evidence on queue spacing, vehicle length and discharge headway."""
    try:
        return fit_vehicle_type(evidence=evidence, output_dir=_output_dir(output_dir), sumo_binary=sumo_binary,
                                netconvert_binary=netconvert_binary, timeout_seconds=timeout_seconds)
    except (OSError, ValueError, TypeError) as exc:
        return {"status": "blocked", "reason": f"invalid_request: {type(exc).__name__}: {exc}"}


def sumo_detector_twin(
    net_file: str,
    output_dir: str,
    counts_csv: str | list[str] | None = None,
    detectors_csv: str | None = None,
    detector_mapping_csv: str | None = None,
    begin: int | None = None,
    end: int | None = None,
    max_snap_distance_m: float = 20.0,
    completion_seconds: int = 1800,
    seed: int = 42,
    step_length: float = 1.0,
    max_routes: int = 5000,
    timeout_seconds: float = 3600.0,
    map_only: bool = False,
    osm_file: str | None = None,
    route_sampler_optimize: str | None = None,
    timing_rounds: int = 2,
    fit_method: str = "dynamic",
    holdout_detectors: list[str] | None = None,
    validation_counts_csv: str | None = None,
    route_prior: dict[str, float] | None = None,
    supply: dict[str, Any] | None = None,
    holdout_rotation: dict[str, int] | None = None,
    repeat_counts_csv: str | list[str] | list[list[str]] | None = None,
    zero_counts: str | list[str] = "check",
    prior_volumes_csv: str | list[str] | None = None,
    counts_year: int | None = None,
    second_zero: str | None = None,
) -> dict[str, Any]:
    """Map detectors onto a network, fit demand to their counts, run SUMO with the detectors and compare.

    Hold out detectors (``holdout_detectors``) or score another day's counts (``validation_counts_csv``) to
    measure out-of-sample error; ``supply`` sets signal timing and teleporting of the run."""
    try:
        return run_detector_twin(
            net_file=_existing_file(net_file, "net_file"),
            detectors_csv=_existing_file(detectors_csv, "detectors_csv") if detectors_csv else None,
            detector_mapping_csv=(_existing_file(detector_mapping_csv, "detector_mapping_csv")
                                  if detector_mapping_csv else None),
            counts_csv=([_existing_file(path, "counts_csv") for path in counts_csv] if isinstance(counts_csv, list)
                        else _existing_file(counts_csv, "counts_csv") if counts_csv else None),
            output_dir=Path(output_dir),
            begin=begin,
            end=end,
            max_snap_distance_m=max_snap_distance_m,
            completion_seconds=completion_seconds,
            seed=seed,
            step_length=step_length,
            max_routes=max_routes,
            timeout_seconds=timeout_seconds,
            map_only=map_only,
            route_sampler_optimize=route_sampler_optimize,
            timing_rounds=timing_rounds,
            osm_file=_existing_file(osm_file, "osm_file") if osm_file else None,
            fit_method=fit_method,
            holdout_detectors=holdout_detectors or (),
            validation_counts_csv=(_existing_file(validation_counts_csv, "validation_counts_csv")
                                   if validation_counts_csv else None),
            route_prior=route_prior,
            supply=supply,
            holdout_rotation=holdout_rotation,
            repeat_counts_csv=_days(repeat_counts_csv),
            zero_counts=zero_counts,
            prior_volumes_csv=[_existing_file(path, "prior_volumes_csv") for path in (
                [prior_volumes_csv] if isinstance(prior_volumes_csv, str) else prior_volumes_csv or [])] or None,
            counts_year=counts_year,
            second_zero=second_zero,
        )
    except (OSError, ValueError) as exc:
        return {"status": "blocked", "reason": f"invalid_request: {exc}"}


def _days(value: str | list[str] | list[list[str]] | None) -> list[list[Path]]:
    return [[_existing_file(str(path), "repeat_counts_csv") for path in day] for day in comparable_days(value)]


def sumo_twin_report(
    run_dirs: list[str],
    output_dir: str,
    repeat_counts_csv: str | list[str] | list[list[str]] | None = None,
    baseline_run_dirs: list[str] | None = None,
) -> dict[str, Any]:
    """Report how close finished twin runs are: health, closeness at independent sections, what the calibrators did
    and how sure each number is.

    ``run_dirs`` are output folders of ``astra twin build`` with one setting (seeds, or the folds of a rotation),
    ``repeat_counts_csv`` the counts of another comparable day or, as a list of lists, of several,
    ``baseline_run_dirs`` the runs of a variant to compare with on identical sections and hours. Writes ``twin-report.json`` and ``twin-report.md``."""
    try:
        folder, nets = _output_dir(output_dir), {}
        if (folder / "twin-report.json").exists():
            raise ValueError("output_dir already holds a twin report")
        inputs = [Path(path) / "twin.manifest.json" for path in (*run_dirs, *(baseline_run_dirs or []))]
        report = twin_report([load_run(Path(path), nets=nets) for path in run_dirs],
                             repeat_counts=_days(repeat_counts_csv),
                             baseline=[load_run(Path(path), nets=nets) for path in baseline_run_dirs or []])
        report["inputs"] = {"manifests": [{"path": str(path.resolve()), "sha256": file_sha256(path)} for path in inputs],
                            "repeat_counts_csv": [{"path": str(path.resolve()), "sha256": file_sha256(path)}
                                                  for day in _days(repeat_counts_csv) for path in day]}
        report["artifacts"] = {"report": str(folder / "twin-report.json"), "text": str(folder / "twin-report.md")}
        (folder / "twin-report.md").write_text(report_text(report), encoding="utf-8")
        write_json_atomic(folder / "twin-report.json", report)
        return report
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request: {exc}"}


def sumo_detector_map(
    net_file: str,
    detectors_csv: str,
    output_dir: str,
    max_snap_distance_m: float = 20.0,
    osm_file: str | None = None,
) -> dict[str, Any]:
    """Bind detectors to edges of a network and write the mapping for review, without fitting or running."""
    return sumo_detector_twin(net_file=net_file, output_dir=output_dir, detectors_csv=detectors_csv,
                              max_snap_distance_m=max_snap_distance_m, map_only=True, osm_file=osm_file)
