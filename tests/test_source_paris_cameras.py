from __future__ import annotations

import csv
from pathlib import Path

import pytest

from astra_sumo.sources.paris_cameras import write_paris_camera_tables

CAR, BUS, BIKE, MOTO = "Véhicules légers < 3,5t", "Autobus et autocars", "Vélos", "2 roues motorisées"
GENERAL, BUS_LANE, CYCLE = "Voie de circulation générale", "Voie Bus", "Piste cyclable"


class _Service:
    def __init__(self) -> None:
        self.where = ""

    def export(self, dataset: str, *, params: dict[str, str]):
        self.where = params["where"]
        rows = []
        # Local midnight of a November day is 23:00 UTC of the day before.
        hours = ["2026-11-23T23:00:00+00:00", "2026-11-24T00:00:00+00:00"]

        def lane(site: str, sens: str, voie: str, path: str, classes: dict[str, int], times: list[str] = hours) -> None:
            rows.extend({"id_trajectoire": f"{site}_{path}", "id_site": site, "label": f"site {site}", "t": t, "mode": mode,
                         "nb_usagers": number, "voie": voie, "sens": sens, "coordonnees_geo": {"lon": 2.34, "lat": 48.86}}
                        for t in times for mode, number in classes.items())

        lane("1", "S-N", GENERAL, "1 -> 1", {CAR: 10, BUS: 1, MOTO: 4, BIKE: 7})
        lane("1", "S-N", BUS_LANE, "2 -> 2", {CAR: 30, BUS: 5, MOTO: 0, BIKE: 9})
        lane("1", "S-N", CYCLE, "3 -> 3", {CAR: 2, BIKE: 90})
        lane("1", "N-S", BUS_LANE, "4 -> 4", {BUS: 6, CAR: 1})
        lane("2", "E-O", GENERAL, "1 -> 1", {CAR: 0, BIKE: 0})  # not even a bicycle: the lane is not observed
        lane("3", "NO-SE", GENERAL, "1 -> 1", {CAR: 0, BIKE: 3})  # a quiet lane: its zero is a count
        lane("3", "NO-SE", BUS_LANE, "2 -> 2", {BUS: 2}, hours[:1])
        return rows, ["https://example.invalid/export"]


def _rows(path: Path) -> list[dict[str, str]]:
    return list(csv.DictReader(path.open(encoding="utf-8")))


def test_a_direction_is_the_sum_of_its_motor_lanes_and_everything_left_out_is_listed(tmp_path: Path) -> None:
    service, window = _Service(), {"window_begin": "2026-11-24T00:00", "window_end": "2026-11-24T02:00"}
    report = write_paris_camera_tables(output_dir=tmp_path / "out", bbox="2.3,48.8,2.4,48.9", client=service, **window)
    assert "t >= date'2026-11-23T23:00:00Z' and t < date'2026-11-24T01:00:00Z'" in service.where
    counts = [(row["detector_id"], row["begin"], row["count"]) for row in _rows(tmp_path / "out/counts.csv")]
    assert counts == [("paris_camera_1_S-N", "0", "46"), ("paris_camera_1_S-N", "3600", "46"),
                      ("paris_camera_3_NO-SE", "0", "2")]
    assert [row["count"] for row in _rows(tmp_path / "out/motorcycles.csv")] == ["4", "4", "0"]
    detectors = _rows(tmp_path / "out/detectors.csv")
    assert [(row["detector_id"], row["heading_deg"], row["lanes"]) for row in detectors] == [
        ("paris_camera_1_S-N", "0", f"{GENERAL}; {BUS_LANE}"), ("paris_camera_3_NO-SE", "135", f"{GENERAL}; {BUS_LANE}")]
    assert [(row["detector_id"], row["reason"], row["motor_vehicles"]) for row in _rows(tmp_path / "out/screened.csv")] == [
        ("paris_camera_1_N-S", "bus_lane_only", "14"), ("paris_camera_1_S-N", "motor_vehicles_on_a_cycle_track", "4"),
        ("paris_camera_2_E-O", "nothing_counted_in_any_class", ""), ("paris_camera_3_NO-SE", "a_lane_has_no_record", "")]
    assert (report["detectors"], report["count_rows"]) == (2, 3)
    with pytest.raises(ValueError, match="already holds"):
        write_paris_camera_tables(output_dir=tmp_path / "out", bbox="2.3,48.8,2.4,48.9", client=service, **window)
    with pytest.raises(ValueError, match="full hour"):
        write_paris_camera_tables(output_dir=tmp_path / "half", bbox="2.3,48.8,2.4,48.9", client=service,
                                  window_begin="2026-11-24T00:30", window_end="2026-11-24T01:30")
