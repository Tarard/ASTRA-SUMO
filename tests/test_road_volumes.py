"""The table of road volumes: which source a road gets, and where the simulation leaves its range."""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import sumolib

from astra_sumo.core.command_runner import resolve_sumo_program
from astra_sumo.core.road_volumes import RANGES, road_volumes, volumes_by_edge
from astra_sumo.tools.digital_twin_tools import sumo_detector_twin, sumo_twin_report

pytestmark = pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO required")
SHAPE = [0.01] * 6 + [0.06] * 12 + [0.04] * 5 + [0.02]


def _table(path: Path, rows: list[dict[str, object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, ["geometry", "directions", "vehicles_per_day", "stations", "kind", "year", "source"])
        writer.writeheader()
        writer.writerows(rows)
    return path


def _rows(path: Path) -> dict[str, dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return {row["edge_id"]: row for row in csv.DictReader(handle)}


@pytest.fixture(scope="module")
def net_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Six separate main roads 300 m apart, r5 with a second carriageway, and a side street."""
    folder = tmp_path_factory.mktemp("roads")
    nodes, edges = [], []
    for number in range(6):
        y = 300 * number
        nodes += [f'<node id="a{number}" x="0" y="{y}"/>', f'<node id="b{number}" x="600" y="{y}"/>', f'<node id="c{number}" x="1200" y="{y}"/>']
        edges += [f'<edge id="r{number}" from="a{number}" to="b{number}" numLanes="2" speed="13.9" type="highway.primary"/>',
                  f'<edge id="s{number}" from="b{number}" to="c{number}" numLanes="2" speed="13.9" type="highway.primary"/>']
    nodes += ['<node id="d" x="1200" y="1520"/>', '<node id="e" x="0" y="1520"/>', '<node id="f" x="0" y="2000"/>', '<node id="g" x="300" y="2000"/>']
    edges += ['<edge id="back" from="d" to="e" numLanes="2" speed="13.9" type="highway.primary"/>',
              '<edge id="side" from="f" to="g" numLanes="1" speed="8.3" type="highway.residential"/>']
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(nodes) + "</nodes>", encoding="utf-8")
    (folder / "n.edg.xml").write_text("<edges>" + "".join(edges) + "</edges>", encoding="utf-8")
    subprocess.run([resolve_sumo_program("netconvert"), "-n", str(folder / "n.nod.xml"), "-e", str(folder / "n.edg.xml"),
                    "-o", str(folder / "n.net.xml"), "--no-turnarounds", "--junctions.corner-detail", "0"], check=True, capture_output=True)
    return folder / "n.net.xml"


def test_a_road_gets_the_best_source_and_a_mark_where_the_simulation_leaves_its_range(
        net_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sumolib.net.Net, "convertLonLat2XY", lambda self, x, y: (x, y))
    net = sumolib.net.readNet(str(net_file))
    measured = _table(tmp_path / "measured.csv", [
        {"geometry": f"POINT (100 {y})", "directions": "both", "vehicles_per_day": volume, "kind": "measured", "year": year}
        for y, volume, year in ((0, 5000, 2025), (900, 20000, 2025), (1200, 9000, 2010))])
    model = _table(tmp_path / "model.csv", [
        {"geometry": f"LINESTRING (0 {y}, 1200 {y})", "directions": "both", "vehicles_per_day": 30000, "kind": "modelled", "year": 2019, "source": "city model"}
        for y in (900, 1500, 1520)])
    counted = {f"r{number}": [share * volume for share in SHAPE] for number, volume in ((0, 8000), (1, 10000), (2, 12000))}
    simulated = {"r0": [350.0] * 24, "r3": [100.0] * 24, "r4": [900.0] * 24, "r5": [600.0] * 24}
    result = road_volumes(net, counted, [measured, model], output_dir=tmp_path, simulated=simulated, counts_year=2026)

    rows = _rows(tmp_path / "road-volumes.csv")
    found = {name: (rows[name]["source"], rows[name]["vehicles_per_day"], rows[name]["simulated_is"]) for name in ("r0", "r3", "r4", "r5", "side")}
    # The count of the day goes before an older one, a measured volume before a model; one of 2010 is too old to be used, and
    # a divided road shares the volume of both directions.
    assert found == {"r0": ("counted on the day", "8000", "inside"), "r3": ("measured 0 to 3 years before", "20000", "below"),
                     "r4": ("road class", "10000", "above"), "r5": ("model", "15000", "inside"), "side": ("unknown", "", "")}
    assert (rows["r5"]["origin"], rows["r3"]["origin"], rows["r4"]["origin"]) == ("city model 2019", "2025", "")
    assert int(rows["r4"]["range_low"]) == 10000 * RANGES["road class"][0]
    hourly = [row for row in csv.DictReader((tmp_path / "road-volumes-hourly.csv").open(encoding="utf-8")) if row["edge_id"] == "r3"]
    assert len(hourly) == 24 and sum(int(row["vehicles"]) for row in hourly) == pytest.approx(20000, abs=24)
    assert {row["source"]: row["edges"] for row in result["by_source"]}["unknown"] == 1
    # What a table knows about a held-out road stays out of it.
    assert "r3" not in volumes_by_edge(net, measured, counts_year=2026, away_from=["r3"])
    with pytest.raises(ValueError, match="counts_year"):
        volumes_by_edge(net, measured)


def test_a_day_with_calibrators_writes_the_table_and_the_report_names_it(net_file: Path, tmp_path: Path) -> None:
    detectors = tmp_path / "detectors.csv"
    detectors.write_text("detector_id,edge_id\n" + "".join(f"d{number},r{number}\n" for number in range(4)), encoding="utf-8")
    counts = tmp_path / "counts.csv"
    counts.write_text("detector_id,begin,end,count\n" + "".join(
        f"d{number},{3600 * hour},{3600 * hour + 3600},{round(SHAPE[hour] * 1000)}\n" for number in range(4) for hour in range(24)), encoding="utf-8")
    run = sumo_detector_twin(net_file=str(net_file), detectors_csv=str(detectors), counts_csv=str(counts), output_dir=str(tmp_path / "twin"),
                             fit_method="calibrators", holdout_detectors=["d3"], step_length=1.0)
    assert run["status"] == "measured", run
    table = run["stages"]["road_volumes"]
    assert table["status"] == "measured", table
    rows = _rows(Path(table["file"]))
    assert rows["r0"]["source"] == "counted on the day" and rows["r0"]["simulated_is"] == "inside"
    # The held-out count is not in the table; the road past the counted one carries what the calibrator sent on.
    assert rows["r3"]["source"] == "road class" and rows["r3"]["simulated_is"] == "below"
    assert int(rows["s0"]["simulated_per_day"]) == pytest.approx(int(rows["r0"]["simulated_per_day"]), rel=0.05)
    report = sumo_twin_report(run_dirs=[str(tmp_path / "twin")], output_dir=str(tmp_path / "report"))
    assert report["road_volumes"]["by_source"] == json.loads(Path(run["artifacts"]["manifest"]).read_text())["stages"]["road_volumes"]["by_source"]
    assert "| counted on the day |" in Path(report["artifacts"]["text"]).read_text(encoding="utf-8")
