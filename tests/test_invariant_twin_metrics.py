"""Invariants of the count metrics of the twin (``core/twin_metrics.py``).

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (the whole input domain is enumerated),
PROVED-SYMBOLIC (z3 over the reals, a model of the arithmetic and not the float code), TESTED (hypothesis, evidence
only) or REFUTED (a counterexample exists; the test pins it or the fix).
"""
from __future__ import annotations

import itertools
import math

import pytest
from hypothesis import assume, given, strategies as st

from astra_sumo.core.twin_metrics import (
    _quantile, aggregate, count_metrics, geh, pairs_from, poisson_mean_absolute_deviation, scorecard, skill,
)

COUNTS = st.integers(0, 100_000)
DETECTORS = st.sampled_from(["d1", "d2", "d#3", "-4", "é"])
INTERVALS = st.sampled_from([60, 300, 900, 1800, 3600])


@st.composite
def _gridded_pairs(draw, *, min_bins: int = 1):
    """Pairs on a count grid as ``read_counts`` guarantees it, with any subset of the intervals known."""
    interval = draw(INTERVALS)
    bins = draw(st.integers(min_bins, 12))
    begin = draw(st.integers(0, 5)) * interval
    cells = [(detector, begin + index * interval) for detector in ["d1", "d2", "d#3"] for index in range(bins)]
    known = draw(st.lists(st.sampled_from(cells), unique=True, min_size=1))
    pairs = [(detector, start, float(draw(COUNTS)), float(draw(COUNTS))) for detector, start in known]
    return pairs, begin, begin + bins * interval, interval


# geh ----------------------------------------------------------------------------------------------------------

def test_geh_identities_hold_over_the_reals():
    """PROVED-SYMBOLIC (model): with g2 = 2 (s - o)^2 / (o + s) for o, s >= 0 and o + s > 0, z3 proves over the
    reals that g2 is symmetric, non-negative, zero only for o == s, scales linearly with the flows (so GEH scales
    with the square root) and is at most 2 (o + s). The float function ``geh`` is tested against it below."""
    z3 = pytest.importorskip("z3")
    o, s, c = z3.Reals("o s c")
    domain = z3.And(o >= 0, s >= 0, o + s > 0)

    def g2(a, b):
        return 2 * (b - a) * (b - a) / (a + b)

    for claim in (g2(o, s) == g2(s, o), g2(o, s) >= 0, z3.Implies(g2(o, s) == 0, o == s),
                  z3.Implies(c > 0, g2(c * o, c * s) == c * g2(o, s)), g2(o, s) <= 2 * (o + s)):
        solver = z3.Solver()
        solver.add(domain, z3.Not(claim))
        assert solver.check() == z3.unsat, claim


_FLOWS = st.one_of(st.just(0.0), st.floats(1e-100, 1e7))


@given(o=_FLOWS, s=_FLOWS)
def test_geh_is_symmetric_non_negative_and_bounded(o, s):
    """TESTED: the float ``geh`` is exactly symmetric, finite, zero for equal flows and at most sqrt(2 (o + s)),
    for flows that are zero or at least 1e-100."""
    value = geh(o, s)
    assert value == geh(s, o) and value >= 0.0 and math.isfinite(value)
    assert value <= math.sqrt(2.0 * (o + s)) * (1 + 1e-12)
    assert geh(o, o) == 0.0


def test_geh_exceeds_its_bound_where_the_square_underflows():
    """REFUTED assumption (found by the search profile): the bound sqrt(2 (o + s)) does not hold for every float.
    Near 1e-159 the squared difference is a subnormal number and the result is 4e-8 too large; no flow is that
    small without being zero."""
    o, s = 0.0, 9.634350013402492e-159
    assert geh(o, s) > math.sqrt(2.0 * (o + s)) * (1 + 1e-9)


def test_geh_is_zero_only_for_equal_whole_counts():
    """PROVED-EXHAUSTIVE over whole flows 0..300 x 0..300 (bounded): GEH is zero exactly when the flows are equal,
    and grows with the simulated flow moving away from the observed one."""
    for o, s in itertools.product(range(301), repeat=2):
        assert (geh(o, s) == 0.0) == (o == s)
        if s >= o:
            assert geh(o, s + 1) > geh(o, s)


def test_geh_reads_a_negative_total_as_agreement():
    """REFUTED assumption: ``geh`` is not a distance on all reals. A non-positive total returns 0 whatever the
    difference; ``read_counts`` rejects negative counts, so the product never asks."""
    assert geh(-5.0, 3.0) == 0.0 and geh(-5.0, 5.0) == 0.0


# poisson ------------------------------------------------------------------------------------------------------

@given(mean=st.floats(1e-6, 400.0))
def test_poisson_mean_absolute_deviation_is_the_series_it_stands_for(mean):
    """TESTED: the closed form equals the sum of |k - mean| P(N = k), and never exceeds the standard deviation."""
    upper = int(mean + 40 * math.sqrt(mean) + 40)
    series = sum(abs(k - mean) * math.exp(-mean + k * math.log(mean) - math.lgamma(k + 1)) for k in range(upper))
    value = poisson_mean_absolute_deviation(mean)
    assert value == pytest.approx(series, rel=1e-9, abs=1e-12)
    assert 0.0 <= value <= math.sqrt(mean) * (1 + 1e-12)


def test_poisson_mean_absolute_deviation_is_continuous_at_whole_means_and_zero_below_one_count():
    """PROVED-EXHAUSTIVE over whole means 1..2000 (bounded): the two branches of floor(mean) meet at each whole
    mean; a mean of zero or less has no deviation."""
    for mean in range(1, 2001):
        below = math.nextafter(float(mean), 0.0)
        assert poisson_mean_absolute_deviation(below) == pytest.approx(poisson_mean_absolute_deviation(mean), rel=1e-9)
    assert poisson_mean_absolute_deviation(0.0) == 0.0 == poisson_mean_absolute_deviation(-3.0)


def test_poisson_mean_absolute_deviation_loses_precision_for_means_no_detector_counts():
    """REFUTED assumption: the log form is not accurate for every mean. It subtracts terms of the size of
    ``mean * log(mean)``, so the result drifts from the limit sqrt(2 mean / pi) by 2 % near 1e12 and by more than a
    quarter at 1e14. Up to 1e9 (no detector interval counts that many vehicles) it agrees within 1e-4 of
    the limit for means of 1000 and more; at 1e40 the rounding error alone overflows ``exp``."""
    def drift(mean: float) -> float:
        return abs(poisson_mean_absolute_deviation(mean) / math.sqrt(2 * mean / math.pi) - 1)

    for exponent in range(3, 10):
        for factor in (1.0, 3.3, 7.77):
            assert drift(factor * 10.0 ** exponent) < 1e-4
    assert drift(1e14) > 0.25
    with pytest.raises(OverflowError):
        poisson_mean_absolute_deviation(1e40)


# quantile -----------------------------------------------------------------------------------------------------

@given(values=st.lists(st.floats(0, 1e6), min_size=1, max_size=30), share=st.floats(0, 1))
def test_quantile_stays_between_the_extremes_and_grows_with_the_share(values, share):
    """TESTED: a quantile lies within the values, is the minimum at 0 and the maximum at 1, and is monotone."""
    value = _quantile(values, share)
    assert min(values) <= value <= max(values)
    assert _quantile(values, 0.0) == min(values) and _quantile(values, 1.0) == max(values)
    assert _quantile(values, share / 2) <= value + 1e-9 * max(values)
    assert _quantile(values, share) == _quantile(list(reversed(values)), share)


def test_quantile_of_no_value_is_an_error_the_caller_must_avoid():
    """REFUTED assumption: ``_quantile`` has no value for an empty list (IndexError). ``count_metrics`` returns
    ``{"bins": 0}`` before it could ask."""
    with pytest.raises(IndexError):
        _quantile([], 0.5)
    assert count_metrics([], interval_s=900) == {"bins": 0}


# count_metrics ------------------------------------------------------------------------------------------------

@given(data=_gridded_pairs())
def test_count_metrics_keep_their_order_relations(data):
    """TESTED: |bias| <= MAE <= RMSE <= max_abs_error, shares within 0..100, GEH median <= p95, Theil's U in 0..1,
    WAPE and bias_percent exist exactly when something was observed, totals are the sums of the pairs."""
    pairs, _begin, _end, interval = data
    metrics = count_metrics(pairs, interval_s=interval)
    slack = 1e-9 * (1 + metrics["max_abs_error"])
    assert metrics["bins"] == len(pairs)
    assert abs(metrics["bias"]) <= metrics["MAE"] + slack
    assert metrics["MAE"] <= metrics["RMSE"] + slack <= metrics["max_abs_error"] + 2 * slack
    assert 0.0 <= metrics["GEH_lt5_percent"] <= metrics["GEH_lt10_percent"] <= 100.0
    assert 0.0 <= metrics["GEH_median"] <= metrics["GEH_p95"]
    assert metrics["observed_total"] == sum(row[2] for row in pairs)
    assert metrics["simulated_total"] == sum(row[3] for row in pairs)
    assert (metrics["WAPE"] is None) == (metrics["observed_total"] == 0) == (metrics["bias_percent"] is None)
    if metrics["theil_U"] is not None:
        assert 0.0 <= metrics["theil_U"] <= 1.0 + 1e-12
    assert metrics["noise_floor_MAE"] >= 0.0
    assert (metrics["MAE"] == 0.0) == all(row[2] == row[3] for row in pairs)


def test_theil_shares_sum_to_one_over_the_reals():
    """PROVED-SYMBOLIC (model): for three pairs z3 proves over the reals that the mean squared error equals
    (mean_s - mean_o)^2 + (sd_s - sd_o)^2 + 2 (sd_o sd_s - covariance), the three numerators ``count_metrics``
    divides by the mean squared error. The proof is of this identity for n = 3, not of the float code."""
    z3 = pytest.importorskip("z3")
    n = 3
    o = z3.Reals("o0 o1 o2")
    s = z3.Reals("s0 s1 s2")
    sd_o, sd_s = z3.Reals("sd_o sd_s")
    mean_o, mean_s = sum(o) / n, sum(s) / n
    mse = sum((b - a) * (b - a) for a, b in zip(o, s)) / n
    covariance = sum((a - mean_o) * (b - mean_s) for a, b in zip(o, s)) / n
    solver = z3.Solver()
    solver.add(sd_o >= 0, sd_s >= 0, sd_o * sd_o == sum((a - mean_o) * (a - mean_o) for a in o) / n,
               sd_s * sd_s == sum((b - mean_s) * (b - mean_s) for b in s) / n)
    solver.add(mse != (mean_s - mean_o) * (mean_s - mean_o) + (sd_s - sd_o) * (sd_s - sd_o)
               + 2 * (sd_o * sd_s - covariance))
    assert solver.check() == z3.unsat


@given(data=_gridded_pairs())
def test_theil_shares_sum_to_one_for_counts(data):
    """TESTED: with whole counts up to 100 000 the three float shares exist exactly when there is an error, are
    not negative and sum to one within 1e-6."""
    pairs, _begin, _end, interval = data
    metrics = count_metrics(pairs, interval_s=interval)
    shares = [metrics["U_M"], metrics["U_S"], metrics["U_C"]]
    if metrics["MAE"] == 0:
        assert shares == [None, None, None]
    else:
        assert all(share >= -1e-9 for share in shares)
        assert sum(shares) == pytest.approx(1.0, abs=1e-6)


@given(data=_gridded_pairs(), seed=st.randoms(use_true_random=False))
def test_count_metrics_of_whole_counts_do_not_depend_on_the_order_of_the_pairs(data, seed):
    """TESTED: every metric is the same, within float rounding of the sums, for any order of the pairs; the totals,
    the extremes and the GEH shares are exactly the same."""
    pairs, _begin, _end, interval = data
    shuffled = list(pairs)
    seed.shuffle(shuffled)
    first, second = count_metrics(pairs, interval_s=interval), count_metrics(shuffled, interval_s=interval)
    for key in ("bins", "observed_total", "simulated_total", "max_abs_error", "MAE", "bias", "GEH_lt5_percent",
                "GEH_lt10_percent", "GEH_median", "GEH_p95"):
        assert first[key] == second[key], key
    for key, value in first.items():
        assert second[key] == pytest.approx(value, rel=1e-9, abs=1e-9), key


@given(data=_gridded_pairs(), factor=st.sampled_from([2, 3, 4, 10]))
def test_scale_free_metrics_do_not_change_when_every_count_is_scaled(data, factor):
    """TESTED: WAPE, bias_percent and Theil's U and shares are ratios: scaling all counts leaves them unchanged,
    while MAE, RMSE and bias scale with the counts."""
    pairs, _begin, _end, interval = data
    scaled = [(detector, start, o * factor, s * factor) for detector, start, o, s in pairs]
    first, second = count_metrics(pairs, interval_s=interval), count_metrics(scaled, interval_s=interval)
    for key in ("WAPE", "bias_percent", "theil_U", "U_M", "U_S", "U_C"):
        assert (first[key] is None) == (second[key] is None), key
        if first[key] is not None:
            assert second[key] == pytest.approx(first[key], rel=1e-6, abs=1e-6), key
    for key in ("MAE", "RMSE", "bias", "max_abs_error"):
        assert second[key] == pytest.approx(first[key] * factor, rel=1e-9, abs=1e-9), key


def test_count_metrics_cannot_take_an_interval_of_no_length():
    """REFUTED assumption: ``count_metrics`` is not total in ``interval_s``; zero divides. ``read_counts`` only
    returns a positive interval (end > begin on every row)."""
    with pytest.raises(ZeroDivisionError):
        count_metrics([("d", 0, 1.0, 1.0)], interval_s=0)


# aggregate ----------------------------------------------------------------------------------------------------

def test_a_block_with_an_unknown_interval_is_dropped_even_when_no_block_is_complete():
    """REFUTED, fixed: ``aggregate`` took the largest block for a complete one, so three known quarter hours of
    every hour were summed and scored as hours. ``scorecard`` now passes the interval length and a block is kept
    only with ``width_s // interval_s`` pairs."""
    pairs = [("d", second, 10.0, 10.0) for second in (0, 900, 1800, 3600, 4500, 5400)]
    assert aggregate(pairs, begin=0, width_s=3600, interval_s=900) == []
    card = scorecard(pairs, begin=0, end=7200, interval_s=900)
    assert card["per_hour"] == {"bins": 0} == card["per_window"]
    assert card["per_interval"]["bins"] == 6 and card["per_detector"]["d"]["bins"] == 6
    # Without the interval length the function cannot know: the old reading stays, and is the reason for the fix.
    assert aggregate(pairs, begin=0, width_s=3600) == [("d", 0, 30.0, 30.0), ("d", 3600, 30.0, 30.0)]


@given(data=_gridded_pairs(), width_bins=st.integers(1, 6))
def test_aggregate_keeps_exactly_the_complete_blocks_and_their_sums(data, width_bins):
    """TESTED: every kept block starts on the block grid, holds every interval of the block and sums exactly its
    pairs; every dropped block misses an interval; the result is sorted, has one row per block and does not
    depend on the order of the pairs."""
    pairs, begin, _end, interval = data
    width = width_bins * interval
    blocks = aggregate(pairs, begin=begin, width_s=width, interval_s=interval)
    known = {(detector, start): (o, s) for detector, start, o, s in pairs}
    assert blocks == sorted(blocks) and len({row[:2] for row in blocks}) == len(blocks)
    kept = set()
    for detector, start, observed, simulated in blocks:
        assert (start - begin) % width == 0
        cells = [(detector, start + index * interval) for index in range(width_bins)]
        assert all(cell in known for cell in cells)
        assert observed == sum(known[cell][0] for cell in cells)
        assert simulated == sum(known[cell][1] for cell in cells)
        kept.add((detector, start))
    for detector, start in known:
        block = (detector, begin + (start - begin) // width * width)
        complete = all((detector, block[1] + index * interval) in known for index in range(width_bins))
        assert (block in kept) == complete
    assert aggregate(list(reversed(pairs)), begin=begin, width_s=width, interval_s=interval) == blocks


@given(data=_gridded_pairs())
def test_aggregate_at_the_interval_length_is_the_sorted_input(data):
    """TESTED: blocks of one interval change nothing but the order."""
    pairs, begin, _end, interval = data
    assert aggregate(pairs, begin=begin, width_s=interval, interval_s=interval) == sorted(pairs)


@given(data=_gridded_pairs())
def test_aggregate_conserves_the_counts_of_a_grid_without_gaps(data):
    """TESTED: when every detector knows every interval, the hourly and window sums are the interval sums."""
    pairs, begin, end, interval = data
    detectors = {row[0] for row in pairs}
    full = [(detector, start, 3.0, 5.0) for detector in sorted(detectors) for start in range(begin, end, interval)]
    window = aggregate(full, begin=begin, width_s=end - begin, interval_s=interval)
    assert [row[0] for row in window] == sorted(detectors)
    assert sum(row[2] for row in window) == sum(row[2] for row in full)
    assert sum(row[3] for row in window) == sum(row[3] for row in full)


# scorecard ----------------------------------------------------------------------------------------------------

@given(data=_gridded_pairs())
def test_scorecard_never_scores_an_incomplete_hour_or_window(data):
    """TESTED: the window scale holds exactly the detectors known in every interval, the hour scale exactly the
    complete hours, the interval scale every pair, and the detector scale every detector in sorted order."""
    pairs, begin, end, interval = data
    card = scorecard(pairs, begin=begin, end=end, interval_s=interval)
    known = {(detector, start) for detector, start, _o, _s in pairs}
    detectors = sorted({row[0] for row in pairs})
    complete = [detector for detector in detectors
                if all((detector, start) in known for start in range(begin, end, interval))]
    assert card["per_interval"]["bins"] == len(pairs)
    assert card["per_window"]["bins"] == len(complete)
    assert list(card["per_detector"]) == detectors
    assert sum(item["bins"] for item in card["per_detector"].values()) == len(pairs)
    assert ("per_hour" in card) == (interval < 3600 and end - begin > 3600)
    if "per_hour" in card:
        per_hour = 3600 // interval
        hours = sum(all((detector, hour + index * interval) in known for index in range(per_hour))
                    for detector in detectors for hour in range(begin, end, 3600))
        assert card["per_hour"]["bins"] == hours
    if complete:
        assert card["per_window"]["observed_total"] == sum(row[2] for row in pairs if row[0] in complete)


def test_scorecard_cannot_take_an_empty_window():
    """REFUTED assumption: ``scorecard`` is not total; a window with end == begin divides by zero. ``read_counts``
    rejects such a window before the twin scores it."""
    with pytest.raises(ZeroDivisionError):
        scorecard([("d", 0, 1.0, 1.0)], begin=0, end=0, interval_s=900)


# pairs_from, skill --------------------------------------------------------------------------------------------

_CELLS = st.tuples(DETECTORS, st.integers(0, 6).map(lambda index: index * 900))


@given(observed=st.dictionaries(_CELLS, COUNTS, max_size=12), simulated=st.dictionaries(_CELLS, COUNTS, max_size=12),
       wanted=st.one_of(st.none(), st.lists(DETECTORS, max_size=4)))
def test_pairs_are_exactly_the_intervals_known_on_both_sides(observed, simulated, wanted):
    """TESTED: a pair exists exactly for an interval that is observed, simulated and of a wanted detector; no
    interval missing on either side is filled with zero; the pairs are sorted and carry the values unchanged."""
    pairs = pairs_from(observed, simulated, wanted)
    expected = {key for key in observed if key in simulated and (wanted is None or key[0] in wanted)}
    assert [row[:2] for row in pairs] == sorted(expected)
    assert all(row[2] == observed[row[:2]] and row[3] == simulated[row[:2]] for row in pairs)
    assert all(isinstance(row[2], float) and isinstance(row[3], float) for row in pairs)


def test_skill_over_every_kind_of_argument():
    """PROVED-EXHAUSTIVE over the kinds of argument (None, zero, positive, model below, at and above baseline):
    no skill without a model error or a positive baseline; else 1 for a perfect model, 0 at the baseline,
    negative beyond it."""
    for model, baseline in itertools.product([None, 0.0, 0.5, 2.0, 7.0], [None, 0, 0.0, 2.0]):
        value = skill(model, baseline)
        if model is None or not baseline:
            assert value is None
        else:
            assert value == 1.0 - model / baseline
            assert (value == 1.0) == (model == 0.0) and (value > 0) == (model < baseline)


@given(model=st.floats(0, 1e6), baseline=st.floats(1e-6, 1e6))
def test_skill_is_at_most_one_and_falls_as_the_model_error_grows(model, baseline):
    """TESTED: skill never exceeds 1 and is monotone in the model error."""
    assume(math.isfinite(model / baseline))
    assert skill(model, baseline) <= 1.0
    assert skill(model + 1.0, baseline) <= skill(model, baseline)
