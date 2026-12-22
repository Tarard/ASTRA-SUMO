from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from astra_sumo.sources.zurich import write_zurich_tables

HEADER = ["MSID", "ZSID", "ZSName", "Achse", "EKoord", "NKoord", "Richtung", "AnzDetektoren", "MessungDatZeit",
          "AnzFahrzeuge", "AnzFahrzeugeStatus"]


def _rows(path: Path) -> list[dict[str, str]]:
    return list(csv.DictReader(path.open(encoding="utf-8")))


def test_only_measured_hours_become_counts_and_inward_gets_a_heading(tmp_path: Path) -> None:
    source = tmp_path / "zurich.csv"
    # Z001 lies south of the centre on Seestrasse; Z070 names a street as its direction.
    lines = [
        ["Z001M002", "Z001", "Seestrasse", "Seestrasse", 2682873.9, 1243967.9, "einwärts", 1, "2026-10-20T06:00:00+02:00", 300, "Gemessen"],
        ["Z001M002", "Z001", "Seestrasse", "Seestrasse", 2682873.9, 1243967.9, "einwärts", 1, "2026-10-20T07:00:00+02:00", 410, "Imputiert"],
        ["Z001M002", "Z001", "Seestrasse", "Seestrasse", 2682873.9, 1243967.9, "einwärts", 1, "2026-10-20T08:00:00+02:00", 0, "Fehlend"],
        ["Z001M001", "Z001", "Seestrasse", "Seestrasse", 2682870.9, 1243966.9, "auswärts", 1, "2026-10-20T07:00:00+02:00", 280, "Gemessen"],
        ["Z070M002", "Z070", "Hohlstrasse", "Hohlstrasse", 2681629.46, 1248290.46, "Seebahnstrasse", 1, "2026-10-20T07:00:00+02:00", 586, "Gemessen"],
        ["Z070M002", "Z070", "Hohlstrasse", "Hohlstrasse", 2681629.46, 1248290.46, "Seebahnstrasse", 1, "2026-10-20T09:00:00+02:00", 700, "Gemessen"],
    ]
    with source.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows([HEADER, *lines])
    before = source.read_bytes()
    report = write_zurich_tables(counts_file=source, output_dir=tmp_path / "out", window_begin="2026-10-20T06:00",
                                 window_end="2026-10-20T09:00")
    assert source.read_bytes() == before
    assert (report["status"], report["detectors"], report["detectors_with_heading"], report["count_rows"]) \
        == ("measured", 3, 2, 3)
    assert json.loads((tmp_path / "out/source.json").read_text(encoding="utf-8"))["window_begin"] == "2026-10-20T06:00"
    assert report["hours_by_status"] == {"Gemessen": 3, "Imputiert": 1, "Fehlend": 1}
    counts = {(row["detector_id"], row["begin"], row["end"]): row["count"] for row in _rows(tmp_path / "out/counts.csv")}
    assert counts == {("Z001M002", "0", "3600"): "300", ("Z001M001", "3600", "7200"): "280",
                      ("Z070M002", "3600", "7200"): "586"}
    detectors = {row["detector_id"]: row for row in _rows(tmp_path / "out/detectors.csv")}
    inward, outward = float(detectors["Z001M002"]["heading_deg"]), float(detectors["Z001M001"]["heading_deg"])
    assert inward < 30 and abs(abs(inward - outward) - 180) < 1  # the centre is north of this point
    assert (detectors["Z070M002"]["heading_deg"], detectors["Z070M002"]["direction_name"]) == ("", "Seebahnstrasse")
    assert 8.53 < float(detectors["Z001M002"]["lon"]) < 8.54 and 47.33 < float(detectors["Z001M002"]["lat"]) < 47.35

    west_only = write_zurich_tables(counts_file=source, output_dir=tmp_path / "west", window_begin="2026-10-20T06:00",
                                    window_end="2026-10-20T09:00", bbox="8.50,47.36,8.53,47.39")
    assert west_only["detectors"] == 1
    with pytest.raises(ValueError, match="already holds"):
        write_zurich_tables(counts_file=source, output_dir=tmp_path / "out", window_begin="2026-10-20T06:00",
                            window_end="2026-10-20T09:00")
