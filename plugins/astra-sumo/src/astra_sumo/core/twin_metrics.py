"""How close simulated detector counts are to observed ones, at several time scales, with the noise they cannot beat.

Every metric compares pairs ``(detector, interval begin, observed, simulated)``. A detector interval without an
observed count is unknown and is left out, never read as zero.

Per scale (each count interval, every hour, the whole window per detector):

``MAE``, ``RMSE``, ``max_abs_error``  vehicles per detector interval.
``WAPE``                              sum of absolute errors over sum of observed counts: the weighted error.
``bias``, ``bias_percent``            mean signed error, and total simulated minus total observed over observed.
``GEH``                               on flows scaled to vehicles per hour (the definition the guidance thresholds
                                      use): share below 5 and 10, median and 95th percentile.
``theil_U`` and its parts             Theil's inequality coefficient split into bias (``U_M``), variance
                                      (``U_S``) and covariance (``U_C``) shares, which sum to one: a fit whose
                                      error is mostly ``U_C`` has no systematic error left.
``noise_floor_MAE``                   the mean absolute error a perfect model of the expected count would still
                                      have against one day's counts if counts were Poisson: ``E|N - lambda|`` with
                                      ``lambda`` the observed count. Out-of-sample error (another day, another
                                      detector) cannot be expected below it; in-sample error can.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Iterable, Mapping

Pair = tuple[str, int, float, float]  # detector, interval begin (s), observed, simulated


def geh(observed_per_hour: float, simulated_per_hour: float) -> float:
    total = observed_per_hour + simulated_per_hour
    return 0.0 if total <= 0 else math.sqrt(2.0 * (simulated_per_hour - observed_per_hour) ** 2 / total)


def poisson_mean_absolute_deviation(mean: float) -> float:
    """``E|N - mean|`` for a Poisson count ``N`` of that mean."""
    if mean <= 0:
        return 0.0
    k = math.floor(mean)
    return 2.0 * math.exp(-mean + (k + 1) * math.log(mean) - math.lgamma(k + 1))


def _quantile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    position = share * (len(ordered) - 1)
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def count_metrics(pairs: Iterable[Pair], *, interval_s: int) -> dict[str, Any]:
    """Error metrics of the pairs, all at the interval length ``interval_s``."""
    if not (math.isfinite(interval_s) and interval_s > 0):
        raise ValueError("interval_s must be finite and positive")
    rows = list(pairs)
    if not rows:
        return {"bins": 0}
    observed = [float(row[2]) for row in rows]
    simulated = [float(row[3]) for row in rows]
    errors = [s - o for o, s in zip(observed, simulated)]
    count = len(rows)
    observed_total, simulated_total = sum(observed), sum(simulated)
    per_hour = 3600.0 / interval_s
    gehs = [geh(o * per_hour, s * per_hour) for o, s in zip(observed, simulated)]
    mse = sum(error * error for error in errors) / count
    rmse = math.sqrt(mse)
    mean_o, mean_s = observed_total / count, simulated_total / count
    sd_o = math.sqrt(sum((o - mean_o) ** 2 for o in observed) / count)
    sd_s = math.sqrt(sum((s - mean_s) ** 2 for s in simulated) / count)
    root_o = math.sqrt(sum(o * o for o in observed) / count)
    root_s = math.sqrt(sum(s * s for s in simulated) / count)
    theil: dict[str, float | None] = {"theil_U": None, "U_M": None, "U_S": None, "U_C": None}
    if root_o + root_s > 0:
        theil["theil_U"] = rmse / (root_o + root_s)
    if mse > 0:
        bias = sum(errors) / count
        correlation = (sum((o - mean_o) * (s - mean_s) for o, s in zip(observed, simulated)) / count / (sd_o * sd_s)
                       if sd_o > 0 and sd_s > 0 else 0.0)
        if math.isfinite(correlation):
            correlation = max(-1.0, min(1.0, correlation))
        theil.update(U_M=bias * bias / mse, U_S=(sd_s - sd_o) ** 2 / mse,
                     U_C=2.0 * (1.0 - correlation) * sd_o * sd_s / mse)
    return {
        "bins": count, "interval_s": interval_s,
        "observed_total": observed_total, "simulated_total": simulated_total,
        "observed_mean": mean_o,
        "MAE": sum(abs(error) for error in errors) / count, "RMSE": rmse,
        "max_abs_error": max(abs(error) for error in errors),
        "WAPE": sum(abs(error) for error in errors) / observed_total if observed_total > 0 else None,
        "bias": sum(errors) / count,
        "bias_percent": 100.0 * (simulated_total - observed_total) / observed_total if observed_total > 0 else None,
        "GEH_basis": "hourly_flow",
        "GEH_lt5_percent": 100.0 * sum(value < 5 for value in gehs) / count,
        "GEH_lt10_percent": 100.0 * sum(value < 10 for value in gehs) / count,
        "GEH_median": _quantile(gehs, 0.5), "GEH_p95": _quantile(gehs, 0.95),
        **theil,
        "noise_floor_MAE": sum(poisson_mean_absolute_deviation(o) for o in observed) / count,
    }


def aggregate(pairs: Iterable[Pair], *, begin: int, width_s: int, interval_s: int | None = None) -> list[Pair]:
    """Sum the pairs of each detector over consecutive blocks of ``width_s`` seconds starting at ``begin``.

    Only blocks whose every interval is known are kept, so an unknown interval never counts as zero: a block is
    complete when it holds the ``width_s / interval_s`` intervals that begin in it (rounded up). Without
    ``interval_s`` the largest block found stands for a complete one, which keeps incomplete blocks when every
    block has a gap.
    """
    if not (math.isfinite(width_s) and width_s > 0):
        raise ValueError("width_s must be finite and positive")
    if interval_s is not None and not (math.isfinite(interval_s) and interval_s > 0):
        raise ValueError("interval_s must be finite and positive")
    blocks: dict[tuple[str, int], list[Pair]] = defaultdict(list)
    for row in pairs:
        blocks[(row[0], begin + (row[1] - begin) // width_s * width_s)].append(row)
    sizes = [len(rows) for rows in blocks.values()]
    full = max(sizes, default=0) if interval_s is None else -(-width_s // interval_s)
    return [(detector, start, sum(row[2] for row in rows), sum(row[3] for row in rows))
            for (detector, start), rows in sorted(blocks.items()) if len(rows) == full]


def scorecard(pairs: Iterable[Pair], *, begin: int, end: int, interval_s: int) -> dict[str, Any]:
    """Metrics per count interval, per hour (when the interval divides an hour and the window spans more than one)
    and per detector over the whole window."""
    if not (math.isfinite(begin) and math.isfinite(end) and end > begin):
        raise ValueError("end must be finite and lie after begin")
    rows = list(pairs)
    card: dict[str, Any] = {"per_interval": count_metrics(rows, interval_s=interval_s)}
    if interval_s < 3600 and 3600 % interval_s == 0 and end - begin > 3600:
        card["per_hour"] = count_metrics(aggregate(rows, begin=begin, width_s=3600, interval_s=interval_s),
                                         interval_s=3600)
    window = aggregate(rows, begin=begin, width_s=end - begin, interval_s=interval_s)
    card["per_window"] = count_metrics(window, interval_s=end - begin)
    by_detector: dict[str, list[Pair]] = defaultdict(list)
    for row in rows:
        by_detector[row[0]].append(row)
    card["per_detector"] = {
        detector: {key: value for key, value in count_metrics(
            det_rows, interval_s=interval_s).items()
            if key in {"bins", "observed_total", "simulated_total", "MAE", "WAPE", "bias", "GEH_lt5_percent"}}
        for detector, det_rows in sorted(by_detector.items())}
    return card


def skill(model_mae: float | None, baseline_mae: float | None) -> float | None:
    """``1 - MAE(model) / MAE(baseline)``: above 0 the model beats the baseline, 1 is a perfect model."""
    if model_mae is None or not baseline_mae:
        return None
    return 1.0 - model_mae / baseline_mae


def pairs_from(observed: Mapping[tuple[str, int], float], simulated: Mapping[tuple[str, int], float],
               detectors: Iterable[str] | None = None) -> list[Pair]:
    """Pairs of every observed interval (of the given detectors) that has a simulated count."""
    wanted = None if detectors is None else set(detectors)
    return [(detector, begin, float(value), float(simulated[(detector, begin)]))
            for (detector, begin), value in sorted(observed.items())
            if (wanted is None or detector in wanted) and (detector, begin) in simulated]
