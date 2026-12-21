"""Count metrics of a twin: what the Theil shares and the interval lengths may be."""
from __future__ import annotations

import pytest

from astra_sumo.core.twin_metrics import aggregate, count_metrics, scorecard


def test_the_theil_shares_of_counts_on_one_line_are_not_negative() -> None:
    # Simulated = 1.3 * observed + 5: the correlation is 1 and rounding must not carry it past 1.
    metrics = count_metrics([("d", begin, observed, 1.3 * observed + 5.0)
                             for begin, observed in ((0, 1.0), (900, 4.0), (1800, 7.0))], interval_s=900)
    assert min(metrics["U_M"], metrics["U_S"], metrics["U_C"]) >= 0.0
    assert metrics["U_M"] + metrics["U_S"] + metrics["U_C"] == pytest.approx(1.0, abs=1e-9)


def test_an_interval_or_a_window_without_length_is_refused() -> None:
    pairs = [("d", 0, 10.0, 10.0)]
    with pytest.raises(ValueError, match="interval_s"):
        count_metrics(pairs, interval_s=0)
    with pytest.raises(ValueError, match="width_s"):
        aggregate(pairs, begin=0, width_s=0, interval_s=900)
    for end in (100, float("nan")):
        with pytest.raises(ValueError, match="after begin"):
            scorecard(pairs, begin=100, end=end, interval_s=900)
