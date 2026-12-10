from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from astra_sumo.sources.hamburg import heading_of, write_hamburg_tables


class _Service:
    """Answers the two kinds of request the adapter makes, from fixed records."""

    def __init__(self) -> None:
        self.requests: list[str] = []

    def collection(self, path: str, *, params: dict[str, object]):
        self.requests.append(path)
        if path == "Datastreams":
            def stream(number: int, station: str, direction: str, lon: float) -> dict[str, object]:
                return {"@iot.id": number, "observedArea": {"type": "Point", "coordinates": [lon, 53.55]},
                        "properties": {"knotenarm": "2"},
                        "Thing": {"properties": {"assetID": station, "richtung": direction}}}
            values = [stream(1, "0100921", "Nord nach Süd", 9.99), stream(2, "0100920", "Keine Richtung", 9.99),
                      stream(3, "0200911", "West nach Ost", 9.50)]
        else:
            assert path == "Datastreams(1)/Observations", path
            assert "phenomenonTime ge 2026-12-01T05:00:00Z and phenomenonTime lt 2026-12-01T05:45:00Z" in str(params)
            values = [{"phenomenonTime": "2026-12-01T05:00:00Z/2026-12-01T05:14:59Z", "result": 31},
                      {"phenomenonTime": "2026-12-01T05:30:00Z/2026-12-01T05:44:59Z", "result": 44},
                      {"phenomenonTime": "2026-12-01T05:35:00Z/2026-12-01T05:39:59Z", "result": 7}]
        return values, [], [f"https://example.invalid/{path}"]


def test_directions_in_words_become_headings() -> None:
    assert (heading_of("Nord nach Süd"), heading_of("Südwest nach Nordost"), heading_of("Keine Richtung")) \
        == (180.0, 45.0, None)


def test_stations_in_the_bbox_with_a_direction_become_detectors_and_missing_intervals_stay_out(tmp_path: Path) -> None:
    service = _Service()
    report = write_hamburg_tables(output_dir=tmp_path / "out", bbox="9.9,53.5,10.1,53.6", window_begin="2026-12-01T06:00",
                                  window_end="2026-12-01T06:45", client=service)
    # Station 0200911 lies outside the bbox; 0100920 is the sum of both directions.
    assert (report["detectors"], report["stations_without_direction_left_out"], report["count_rows"],
            report["unknown_intervals"]) == (1, 1, 2, 1)
    assert service.requests == ["Datastreams", "Datastreams(1)/Observations"]
    detectors = list(csv.DictReader((tmp_path / "out/detectors.csv").open(encoding="utf-8")))
    assert [(row["detector_id"], row["heading_deg"], row["heading_basis"]) for row in detectors] \
        == [("hh_0100921", "180", "Nord nach Süd")]
    counts = list(csv.DictReader((tmp_path / "out/counts.csv").open(encoding="utf-8")))
    # 06:00 local is 05:00 UTC in winter; the 06:15 interval has no observation and the 5-minute record is no interval.
    assert [(row["begin"], row["end"], row["count"]) for row in counts] == [("0", "900", "31"), ("1800", "2700", "44")]
    source = json.loads((tmp_path / "out/source.json").read_text(encoding="utf-8"))
    assert "dl-de/by-2-0" in source["source"] and len(source["request_urls"]) == 2
    with pytest.raises(ValueError, match="already holds"):
        write_hamburg_tables(output_dir=tmp_path / "out", bbox="9.9,53.5,10.1,53.6", window_begin="2026-12-01T06:00",
                             window_end="2026-12-01T06:45", client=service)
    with pytest.raises(ValueError, match="quarter hour"):
        write_hamburg_tables(output_dir=tmp_path / "other", bbox="9.9,53.5,10.1,53.6", window_begin="2026-12-01T06:05",
                             window_end="2026-12-01T06:45", client=service)
