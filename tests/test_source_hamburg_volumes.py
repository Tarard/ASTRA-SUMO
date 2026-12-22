from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from astra_sumo.sources import hamburg_volumes
from astra_sumo.sources.hamburg_volumes import FeaturesClient, write_hamburg_volumes

BBOX = "9.9,53.5,10.1,53.6"


class _Service:
    def features(self, dataset: str, collection: str, bbox: str):
        line = {"type": "LineString", "coordinates": [[9.95, 53.55], [9.96, 53.55]]}
        two = {"type": "MultiLineString", "coordinates": [line["coordinates"], [[9.97, 53.55], [9.98, 53.55]]]}
        point = {"type": "Point", "coordinates": [9.95, 53.55]}
        found = {
            "verkehrsmengen_dtv_hvs_2019": [{"id": 7, "geometry": two, "properties": {"dtv": 14000}},
                                            {"id": 3, "geometry": line, "properties": {"dtv": 40000}},
                                            {"id": 9, "geometry": line, "properties": {"dtv": None}}],
            "verkehrsmengen_dtv_bab_2019": [],
            "verkehrsstaerken_dtv_dtvw": [
                {"id": 1, "geometry": point, "properties": {
                    "zaehlstelle": "0296910", "bezeichnung": "Budapester Straße", "dtv_2023": 21000, "dtvw_2023": 22000,
                    "dtv_2024": 23000, "dtv_2025": 9000,
                    "anmerkung_2025": "Baustelleneinfluss, Daten nicht verwendbar"}},
                {"id": 2, "geometry": point, "properties": {"zaehlstelle": "0111110", "bezeichnung": "Nirgends"}}]}
        return found[collection], [f"https://example.invalid/{dataset}/{collection}"]


def _rows(path: Path) -> list[dict[str, str]]:
    return list(csv.DictReader(path.open(encoding="utf-8")))


def test_modelled_segments_and_measured_gauges_stay_apart(tmp_path: Path) -> None:
    report = write_hamburg_volumes(output_dir=tmp_path / "out", bbox=BBOX, client=_Service())
    segments = _rows(tmp_path / "out/prior-volumes.csv")
    assert [(row["segment_id"], row["vehicles_per_day"]) for row in segments] == [
        ("hvs_3", "40000"), ("hvs_7", "14000"), ("hvs_7_1", "14000")]
    assert {(row["kind"], row["day_type"], row["directions"], row["stations"]) for row in segments} == {
        ("modelled", "all", "both", "")}
    assert segments[0]["geometry"] == "LINESTRING (9.9500000 53.5500000, 9.9600000 53.5500000)"
    assert report["segments_without_volume_or_line_left_out"] == 1  # unknown is no row, never zero
    # The newest usable year counts, separately for all days and weekdays; both name the stations they come from.
    gauges = _rows(tmp_path / "out/gauge-volumes.csv")
    assert [(row["day_type"], row["year"], row["vehicles_per_day"], row["kind"]) for row in gauges] == [
        ("all", "2024", "23000", "measured"), ("weekday", "2023", "22000", "measured")]
    assert {row["stations"] for row in gauges} == {"0296911 0296912"}
    assert (report["gauges"], report["gauges_without_usable_year_left_out"]) == (1, 1)
    assert len(json.loads((tmp_path / "out/source.json").read_text(encoding="utf-8"))["request_urls"]) == 3
    with pytest.raises(ValueError, match="already holds"):
        write_hamburg_volumes(output_dir=tmp_path / "out", bbox=BBOX, client=_Service())
    with pytest.raises(ValueError, match="west,south,east,north"):
        write_hamburg_volumes(output_dir=tmp_path / "other", bbox="10.1,53.5,9.9,53.6", client=_Service())


def test_the_client_follows_next_pages_of_the_same_service_only(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = {"first": {"features": [{"id": 1}], "links": [{"rel": "next", "href": "https://a.invalid/v1/second"}]},
             "second": {"features": [{"id": 2}], "links": []}}

    class _Response:
        def __init__(self, page: dict) -> None:
            self.page = page

        def __enter__(self):
            return self

        def __exit__(self, *_exc) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(self.page).encode()

    monkeypatch.setattr(hamburg_volumes, "urlopen",
                        lambda request, timeout: _Response(pages["second" if request.full_url.endswith("second") else "first"]))
    client = FeaturesClient("https://a.invalid/v1/")
    found, urls = client.features("roads", "volumes", BBOX)
    assert [feature["id"] for feature in found] == [1, 2] and len(urls) == 2
    pages["first"]["links"][0]["href"] = "https://b.invalid/second"
    with pytest.raises(ValueError, match="unexpected next page"):
        client.features("roads", "volumes", BBOX)
