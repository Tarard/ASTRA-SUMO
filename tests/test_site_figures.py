"""The project page reads the twin's figures from manifests written before and after GEH moved to whole hours."""

import importlib.util
from pathlib import Path

import pytest

from astra_sumo.core.twin_metrics import scorecard

SCRIPT = Path(__file__).resolve().parents[1] / "docs" / "site" / "src" / "twin_figures.py"
spec = importlib.util.spec_from_file_location("twin_figures", SCRIPT)
twin_figures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(twin_figures)


def _manifest(interval_s=900):
    # Two hours at one station: the first is met, the second is short by 40 of 100 vehicles in every interval.
    pairs = [("d1", begin, 100.0, 100.0 if begin < 3600 else 60.0) for begin in range(0, 7200, interval_s)]
    return {"stages": {"comparison": {"scorecards": {"fit": scorecard(pairs, begin=0, end=7200, interval_s=interval_s)}}}}


def test_the_page_reads_a_current_manifest():
    manifest = _manifest()
    assert "GEH_lt5_percent" not in manifest["stages"]["comparison"]["scorecards"]["fit"]["per_interval"]
    assert twin_figures.station_fit(manifest) == {
        "bins": 8, "MAE": 20.0, "observed_mean": 100.0, "hours": 2, "hours_GEH_lt5_percent": 50.0}


def test_an_old_manifest_gives_the_hours_too_and_not_its_quarter_hours():
    manifest = _manifest()
    manifest["stages"]["comparison"]["scorecards"]["fit"]["per_interval"].update(
        GEH_basis="hourly_flow", GEH_lt5_percent=87.5)
    assert twin_figures.station_fit(manifest)["hours_GEH_lt5_percent"] == 50.0


def test_a_manifest_without_hours_is_refused():
    manifest = _manifest()
    del manifest["stages"]["comparison"]["scorecards"]["fit"]["per_hour"]
    with pytest.raises(ValueError, match="no GEH per hour"):
        twin_figures.station_fit(manifest)
