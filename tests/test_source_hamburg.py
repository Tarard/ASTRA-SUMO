from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from astra_sumo.sources.hamburg import heading_of, write_hamburg_lane_tables, write_hamburg_tables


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


class _Fields:
    """Count fields of one signal: two streams that differ only in how the field is written, one outside the bbox."""

    def __init__(self) -> None:
        self.requests: list[str] = []

    def collection(self, path: str, *, params: dict[str, object]):
        self.requests.append(path)
        if path == "Datastreams":
            assert "Anzahl_Kfz_Zaehlfeld_5-Min" in str(params["$filter"]) and "st_intersects" in str(params["$filter"])

            def stream(number: int, field: str, lon: float, use: str | None = None) -> dict[str, object]:
                return {"@iot.id": number, "observedArea": {"type": "Point", "coordinates": [lon, 53.55]},
                        "properties": {"knotenName": "0333", "assetID": field, "fahrspur": use}}
            # A page boundary serves stream 7 twice.
            values = [stream(7, "Z.4.2", 9.99, "Links"), stream(8, "Z4.2", 9.9901), stream(7, "Z.4.2", 9.99, "Links"),
                      stream(9, "Z.1", 9.5)]
        else:
            assert "phenomenonTime ge 2026-12-01T05:00:00Z and phenomenonTime lt 2026-12-01T05:15:00Z" in str(params)
            values = {"Datastreams(7)/Observations": [
                {"phenomenonTime": "2026-12-01T05:00:00Z/2026-12-01T05:04:59Z", "result": 6},
                {"phenomenonTime": "2026-12-01T05:10:00Z/2026-12-01T05:14:59Z", "result": 9},
                {"phenomenonTime": "2026-12-01T05:10:00Z/2026-12-01T05:14:59Z", "result": 8}],
                "Datastreams(8)/Observations": []}[path]
        return values, [], [f"https://example.invalid/{path}"]


def test_count_fields_become_lane_detectors_with_5_minute_counts(tmp_path: Path) -> None:
    service = _Fields()
    report = write_hamburg_lane_tables(output_dir=tmp_path / "out", bbox="9.9,53.5,10.1,53.6",
                                       window_begin="2026-12-01T06:00", window_end="2026-12-01T06:15", client=service)
    assert service.requests == ["Datastreams", "Datastreams(7)/Observations", "Datastreams(8)/Observations"]
    assert (report["detectors"], report["detectors_with_counts"], report["detectors_with_a_lane_use"],
            report["count_rows"], report["unknown_intervals"]) == (2, 1, 1, 2, 4)
    detectors = list(csv.DictReader((tmp_path / "out/detectors.csv").open(encoding="utf-8")))
    # Two fields written alike stay two detectors; no direction of travel is given, the lane use only where known.
    assert [(row["detector_id"], row["heading_deg"], row["lane_use"], row["signal"], row["field"]) for row in detectors] \
        == [("hhf_0333_Z-4-2", "", "Links", "0333", "Z.4.2"), ("hhf_0333_Z4-2", "", "", "0333", "Z4.2")]
    counts = list(csv.DictReader((tmp_path / "out/counts.csv").open(encoding="utf-8")))
    # The interval at 06:05 has no observation; of two values for 06:10 the later one stands.
    assert [(row["detector_id"], row["begin"], row["end"], row["count"]) for row in counts] \
        == [("hhf_0333_Z-4-2", "0", "300", "6"), ("hhf_0333_Z-4-2", "600", "900", "8")]
    assert "dl-de/by-2-0" in json.loads((tmp_path / "out/source.json").read_text(encoding="utf-8"))["source"]
    with pytest.raises(ValueError, match="5-minute"):
        write_hamburg_lane_tables(output_dir=tmp_path / "other", bbox="9.9,53.5,10.1,53.6",
                                  window_begin="2026-12-01T06:02", window_end="2026-12-01T06:15", client=service)


class _WholeDay:
    """One station and one count field that have an observation in every interval the request asks for."""

    def __init__(self, seconds: int, stream: dict[str, object]) -> None:
        self.seconds, self.stream = seconds, stream

    def collection(self, path: str, *, params: dict[str, object]):
        if path == "Datastreams":
            return [self.stream], [], []
        first, last = (datetime.fromisoformat(text) for text in re.findall(r"phenomenonTime (?:ge|lt) (\S+)", str(params["$filter"])))
        values = []
        while first < last:
            stop = first + timedelta(seconds=self.seconds - 1)
            values.append({"phenomenonTime": f"{first:%Y-%m-%dT%H:%M:%SZ}/{stop:%Y-%m-%dT%H:%M:%SZ}", "result": 3})
            first += timedelta(seconds=self.seconds)
        return values, [], []


@pytest.mark.parametrize(("day", "after", "hours"), [
    ("2026-10-25", "2026-10-26", 25), ("2026-03-29", "2026-03-30", 23), ("2026-12-01", "2026-12-02", 24)])
def test_a_day_on_which_the_clock_changes_keeps_every_station_interval(tmp_path: Path, day: str, after: str, hours: int) -> None:
    stream = {"@iot.id": 1, "observedArea": {"type": "Point", "coordinates": [9.99, 53.55]},
              "properties": {"knotenarm": "2"}, "Thing": {"properties": {"assetID": "0100921", "richtung": "Nord nach Süd"}}}
    report = write_hamburg_tables(output_dir=tmp_path / "out", bbox="9.9,53.5,10.1,53.6", window_begin=f"{day}T00:00",
                                  window_end=f"{after}T00:00", client=_WholeDay(900, stream))
    rows = list(csv.DictReader((tmp_path / "out/counts.csv").open(encoding="utf-8")))
    assert (len(rows), report["unknown_intervals"]) == (4 * hours, 0)
    assert rows[-1]["end"] == str(3600 * hours)


def test_a_day_on_which_the_clock_changes_keeps_every_count_field_interval(tmp_path: Path) -> None:
    stream = {"@iot.id": 7, "observedArea": {"type": "Point", "coordinates": [9.99, 53.55]},
              "properties": {"knotenName": "0333", "assetID": "Z.1", "fahrspur": None}}
    report = write_hamburg_lane_tables(output_dir=tmp_path / "out", bbox="9.9,53.5,10.1,53.6", window_begin="2026-10-25T00:00",
                                       window_end="2026-10-26T00:00", client=_WholeDay(300, stream))
    rows = list(csv.DictReader((tmp_path / "out/counts.csv").open(encoding="utf-8")))
    assert (len(rows), report["unknown_intervals"], rows[-1]["end"]) == (12 * 25, 0, "90000")
