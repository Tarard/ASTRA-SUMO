from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from astra_sumo.sources.paris import middle_and_heading, write_paris_tables
from astra_sumo.tools.source_tools import sumo_source_paris_tables


class _Service:
    """Answers the one export request of the adapter from fixed records."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str]]] = []

    def export(self, dataset: str, *, params: dict[str, str]):
        self.requests.append((dataset, params))

        def hour(arc: str, end: str, flow: float | None, state: str = "Ouvert", lon: float = 2.35,
                 line: list[list[float]] | None = None) -> dict[str, object]:
            line = line or [[lon - 0.001, 48.86], [lon + 0.001, 48.86]]
            return {"iu_ac": arc, "libelle": "Rivoli", "t_1h": end, "q": flow, "etat_barre": state,
                    "libelle_nd_amont": "Rivoli-Sebastopol", "libelle_nd_aval": "Rivoli-Pont_Neuf",
                    "geo_point_2d": {"lon": lon, "lat": 48.86},
                    "geo_shape": {"type": "Feature", "geometry": {"type": "LineString", "coordinates": line}}}
        west = [[2.351, 48.86], [2.349, 48.86]]
        # 06:00 local is 05:00 UTC in winter, and t_1h is the end of its hour.
        return [hour("21", "2026-11-24T06:00:00+00:00", 412.0, line=west),
                hour("21", "2026-11-24T07:00:00+00:00", None, line=west),
                hour("21", "2026-11-24T08:00:00+00:00", 520.6, line=west),
                hour("21", "2026-11-24T09:00:00+00:00", 9.0, line=west),  # the hour after the window
                hour("46", "2026-11-24T06:00:00+00:00", None, "Invalide"),
                hour("46", "2026-11-24T07:00:00+00:00", 77.0, "Barré"),
                hour("46", "2026-11-24T08:00:00+00:00", 5.0, "Invalide"),
                hour("900", "2026-11-24T06:00:00+00:00", 300.0, lon=2.50)], ["https://example.invalid/export"]


def test_the_heading_is_the_direction_of_the_line_at_half_its_length() -> None:
    # 100 m north, then about 300 m east: the middle lies on the eastbound part.
    lon, lat, heading = middle_and_heading([[2.35, 48.86], [2.35, 48.8609], [2.3541, 48.8609]])
    assert (round(heading), round(lat, 4)) == (90, 48.8609) and 2.35 < lon < 2.3541
    assert round(middle_and_heading([[2.35, 48.86], [2.35, 48.85]])[2]) == 180
    assert middle_and_heading([[2.35, 48.86], [2.35, 48.86]]) is None and middle_and_heading([]) is None


def test_arcs_in_the_bbox_become_detectors_and_hours_without_a_flow_stay_out(tmp_path: Path) -> None:
    service = _Service()
    report = write_paris_tables(output_dir=tmp_path / "out", bbox="2.3,48.8,2.4,48.9", window_begin="2026-11-24T06:00",
                                window_end="2026-11-24T09:00", client=service)
    # Arc 900 lies outside the bbox.
    assert (report["status"], report["detectors"], report["count_rows"], report["unknown_intervals"],
            report["hours_marked_invalid"], report["count_rows_arc_closed"], report["detectors_without_count"]) \
        == ("measured", 2, 3, 3, 2, 1, 0)
    dataset, params = service.requests[0]
    assert dataset == "comptages-routiers-permanents" and len(service.requests) == 1
    assert params["where"] == ("in_bbox(geo_point_2d, 48.8000000, 2.3000000, 48.9000000, 2.4000000) and "
                               "t_1h > date'2026-11-24T05:00:00Z' and t_1h <= date'2026-11-24T08:00:00Z'")
    detectors = list(csv.DictReader((tmp_path / "out/detectors.csv").open(encoding="utf-8")))
    assert [(row["detector_id"], row["heading_deg"], row["lon"], row["upstream_node"]) for row in detectors] \
        == [("paris_21", "270.0", "2.3500000", "Rivoli-Sebastopol"), ("paris_46", "90.0", "2.3500000", "Rivoli-Sebastopol")]
    counts = list(csv.DictReader((tmp_path / "out/counts.csv").open(encoding="utf-8")))
    # The null hour and the invalid hours have no row; the flow of the closed arc is a count; 520.6 is rounded.
    assert [(row["detector_id"], row["begin"], row["end"], row["count"]) for row in counts] \
        == [("paris_21", "0", "3600", "412"), ("paris_21", "7200", "10800", "521"), ("paris_46", "3600", "7200", "77")]
    source = json.loads((tmp_path / "out/source.json").read_text(encoding="utf-8"))
    assert "ODbL" in source["source"] and "Ville de Paris" in source["source"]
    assert source["request_urls"] == ["https://example.invalid/export"]
    with pytest.raises(ValueError, match="already holds"):
        write_paris_tables(output_dir=tmp_path / "out", bbox="2.3,48.8,2.4,48.9", window_begin="2026-11-24T06:00",
                           window_end="2026-11-24T09:00", client=service)


@pytest.mark.parametrize(("bbox", "begin", "end", "message"), [
    ("2.3,48.8,2.4,48.9", "2026-11-24T06:30", "2026-11-24T09:30", "full hour"),
    ("2.3,48.8,2.4,48.9", "2026-11-24T06:00", "2026-11-24T06:00", "full hour"),
    ("2.4,48.8,2.3,48.9", "2026-11-24T06:00", "2026-11-24T09:00", "bbox is"),
    ("2.6,48.8,2.7,48.9", "2026-11-24T06:00", "2026-11-24T09:00", "no counted arc"),
])
def test_a_wrong_window_or_bbox_is_refused_and_writes_nothing(tmp_path: Path, bbox, begin, end, message) -> None:
    with pytest.raises(ValueError, match=message):
        write_paris_tables(output_dir=tmp_path / "out", bbox=bbox, window_begin=begin, window_end=end, client=_Service())
    assert not (tmp_path / "out").exists()


def test_the_tool_reports_a_refused_request_as_blocked(tmp_path: Path) -> None:
    result = sumo_source_paris_tables(output_dir=str(tmp_path / "out"), bbox="2.3,48.8", window_begin="2026-11-24T06:00",
                                      window_end="2026-11-24T09:00")
    assert result["status"] == "blocked" and "bbox" in result["reason"]
