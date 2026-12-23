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
from astra_sumo.core.road_volumes import RANGES, road_volumes, volumes_by_edge, volumes_of_tables
from astra_sumo.tools.digital_twin_tools import sumo_detector_twin, sumo_twin_report

pytestmark = pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO required")
SHAPE = [0.01] * 6 + [0.06] * 12 + [0.04] * 5 + [0.02]


def _table(path: Path, rows: list[dict[str, object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, ["geometry", "directions", "vehicles_per_day", "stations", "kind", "year", "source", "junction", "middle"])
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
    stages = json.loads(Path(run["artifacts"]["manifest"]).read_text())["stages"]
    assert report["road_volumes"]["by_source"] == stages["road_volumes"]["by_source"]
    km = stages["report"]["headline"]["vehicle_km"]
    assert km == report["headline"]["vehicle_km"]
    assert km["fitted"]["mean"] >= km["drivable"]["mean"] > 0
    assert 0 < km["driven_on_covered_roads"]["mean"] <= km["driven"]["mean"]
    assert km["volume_table"]["mean"] > 0
    assert "| counted on the day |" in Path(report["artifacts"]["text"]).read_text(encoding="utf-8")


def test_a_two_way_volume_is_shared_by_the_road_and_not_by_the_piece(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sumolib.net.Net, "convertLonLat2XY", lambda self, x, y: (x, y))
    nodes = {**{f"a{i}": (300 * i, 0) for i in range(4)}, **{f"b{i}": (300 * i, 10) for i in range(3)},  # divided, its other side cut off in the last piece
             "c0": (0, 600), "c1": (900, 600),  # one-way street, alone
             "d0": (0, 1200), "d1": (900, 1200), "e0": (0, 1270), "e1": (900, 1270),  # 70 m apart: one road or two streets?
             "f0": (0, 1800), "f1": (900, 1800), "g0": (0, 1810), "g1": (900, 1810),  # divided, with an impossible volume
             "h0": (0, 2400), "h1": (450, 2400), "h2": (900, 2400), "k": (450, 2150)}  # a side street that can only join the main road
    edges = [("east0", "a0", "a1"), ("east1", "a1", "a2"), ("cut", "a2", "a3"), ("west1", "b2", "b1"), ("west0", "b1", "b0"), ("single", "c0", "c1"),
             ("near", "d0", "d1"), ("far", "e1", "e0"), ("much", "f0", "f1"), ("muchback", "g1", "g0"), ("main0", "h0", "h1"), ("main1", "h1", "h2"), ("side", "k", "h1")]
    (tmp_path / "n.nod.xml").write_text("<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}"/>' for n, (x, y) in nodes.items()) + "</nodes>", encoding="utf-8")
    (tmp_path / "n.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{e}" from="{a}" to="{b}" numLanes="2" speed="13.9" type="highway.{"tertiary" if e == "side" else "primary"}"/>' for e, a, b in edges) + "</edges>", encoding="utf-8")
    subprocess.run([resolve_sumo_program("netconvert"), "-n", str(tmp_path / "n.nod.xml"), "-e", str(tmp_path / "n.edg.xml"), "-o", str(tmp_path / "n.net.xml"),
                    "--no-turnarounds"], check=True, capture_output=True)
    net = sumolib.net.readNet(str(tmp_path / "n.net.xml"))
    lines = _table(tmp_path / "lines.csv", [
        {"geometry": f"LINESTRING (0 {y}, 900 {y})", "directions": "both", "vehicles_per_day": volume, "kind": "modelled", "year": 2019}
        for y, volume in ((0, 24000), (600, 15000), (1200, 18000), (1800, 90000))])
    doubts: dict[str, str] = {}
    found = {edge: values[0] for edge, values in volumes_by_edge(net, lines, not_used=doubts).items()}
    assert found["east0"] == found["west0"] == found["cut"] == 12000 and found["single"] == 15000
    assert "near" not in found and doubts["near"] == "direction_of_a_two_way_volume_unknown"
    assert "much" not in found and doubts["much"] == "more_than_the_lanes_carry"
    # The count of a side street says nothing about the main road it joins.
    point = _table(tmp_path / "side.csv", [{"geometry": "POINT (450 2250)", "directions": "both", "vehicles_per_day": 900, "kind": "measured", "year": 2025}])
    assert set(volumes_by_edge(net, point, counts_year=2026)) == {"side"}
    rows = road_volumes(net, {}, [lines], output_dir=tmp_path)
    assert rows["volumes_not_used"]["direction_of_a_two_way_volume_unknown"] >= 1
    assert _rows(tmp_path / "road-volumes.csv")["much"]["note"] == "more_than_the_lanes_carry"


def test_where_two_tables_contradict_each_other_neither_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sumolib.net.Net, "convertLonLat2XY", lambda self, x, y: (x, y))
    # A main road through a junction of two parts, 14 m apart: the count of a small arm (1,300) lies beside the piece between them.
    nodes = {"w": (0, 300), "m1": (400, 300), "m2": (414, 300), "e": (814, 300), "n": (400, 600), "s": (414, 0)}
    edges = [("west", "w", "m1", "primary"), ("piece", "m1", "m2", "primary"), ("east", "m2", "e", "primary"),
             ("north", "n", "m1", "residential"), ("south", "m2", "s", "residential")]
    (tmp_path / "n.nod.xml").write_text("<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}"/>' for n, (x, y) in nodes.items()) + "</nodes>", encoding="utf-8")
    (tmp_path / "n.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{e}" from="{a}" to="{b}" numLanes="2" speed="13.9" type="highway.{kind}"/>' for e, a, b, kind in edges) + "</edges>", encoding="utf-8")
    subprocess.run([resolve_sumo_program("netconvert"), "-n", str(tmp_path / "n.nod.xml"), "-e", str(tmp_path / "n.edg.xml"), "-o", str(tmp_path / "n.net.xml"),
                    "--no-turnarounds"], check=True, capture_output=True)
    net = sumolib.net.readNet(str(tmp_path / "n.net.xml"))
    counts = _table(tmp_path / "counts.csv", [{"geometry": f"POINT ({x} 300)", "directions": "both", "vehicles_per_day": volume, "kind": "measured", "year": 2025}
                                              for x, volume in ((200, 21000), (407, 1300), (614, 26000))])
    city_map = _table(tmp_path / "map.csv", [{"geometry": "LINESTRING (0 300, 814 300)", "directions": "both", "vehicles_per_day": 24000, "kind": "modelled", "year": 2019}])
    # One table alone has nothing to contradict it.
    assert volumes_of_tables(net, [counts], counts_year=2026)[0]["piece"][0] == 1300
    doubts: dict[str, str] = {}
    first, second = volumes_of_tables(net, [counts, city_map], counts_year=2026, not_used=doubts)
    assert set(first) == set(second) == {"west", "east"} and first["west"][0] == 21000
    assert doubts == {"piece": "the_sources_disagree: 1300 (measured 0 to 3 years before), 24000 (model)"}
    report = road_volumes(net, {}, [counts, city_map], output_dir=tmp_path, counts_year=2026)
    assert report["volumes_not_used"] == {"the_sources_disagree": 1}
    row = _rows(tmp_path / "road-volumes.csv")["piece"]
    assert row["source"] == "unknown" and "1300" in row["note"] and "24000" in row["note"]


def test_a_junction_count_goes_to_the_road_of_its_arm_and_never_to_the_crossing_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sumolib.net.Net, "convertLonLat2XY", lambda self, x, y: (x, y))
    # The arms are marked 24 m from the middle on eight sides. The main road runs from north-west to south-east, turned by 35 degrees from the arms east
    # and west it is counted on, so the mark of the north arm lies beside it too. The street to the north is residential and gets no volume.
    nodes = {"m": (0, 0), "e": (400, -280), "w": (-400, 280), "s": (0, -400), "n": (0, 400)}
    edges = [("east", "m", "e", "primary"), ("west", "w", "m", "primary"), ("south", "m", "s", "secondary"), ("north", "m", "n", "residential")]
    (tmp_path / "n.nod.xml").write_text("<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}"/>' for n, (x, y) in nodes.items()) + "</nodes>", encoding="utf-8")
    (tmp_path / "n.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{e}" from="{a}" to="{b}" numLanes="2" speed="13.9" type="highway.{kind}" spreadType="center"/>' for e, a, b, kind in edges) + "</edges>", encoding="utf-8")
    subprocess.run([resolve_sumo_program("netconvert"), "-n", str(tmp_path / "n.nod.xml"), "-e", str(tmp_path / "n.edg.xml"), "-o", str(tmp_path / "n.net.xml"),
                    "--no-turnarounds"], check=True, capture_output=True)
    net = sumolib.net.readNet(str(tmp_path / "n.net.xml"))
    middle = net.getNode("m").getCoord()
    marks = {"east": (24, 0, 20000), "west": (-24, 0, 21000), "south": (0, -24, 4000), "north": (0, 24, 900)}
    rows = [{"geometry": f"POINT ({middle[0] + x} {middle[1] + y})", "directions": "both", "vehicles_per_day": volume, "kind": "measured", "year": 2025}
            for x, y, volume in marks.values()]
    arms = [{**row, "junction": "7", "middle": f"POINT ({middle[0]} {middle[1]})"} for row in rows]
    # Without the arms the nearest road is taken, and the main road gets the 900 of the side street.
    only_north = volumes_by_edge(net, _table(tmp_path / "north.csv", rows[3:]), counts_year=2026)
    assert only_north and set(only_north) <= {"east", "west"}
    doubts: dict[str, str] = {}
    assert volumes_by_edge(net, _table(tmp_path / "north-arm.csv", arms[3:]), counts_year=2026, not_used=doubts) == {}
    assert set(doubts.values()) == {"no_road_on_the_counted_arm"}
    found = volumes_by_edge(net, _table(tmp_path / "arms.csv", arms), counts_year=2026)
    assert {edge: volume for edge, (volume, _source, _origin) in found.items()} == {"east": 20000, "west": 21000, "south": 4000}
    # A road goes to the arm it lies nearest to: with a south-east arm in the table the east arm has no road left.
    corner = {**arms[0], "geometry": f"POINT ({middle[0] + 17} {middle[1] - 17})", "vehicles_per_day": 7000}
    both = volumes_by_edge(net, _table(tmp_path / "corner.csv", [arms[0], corner]), counts_year=2026)
    assert {edge: volume for edge, (volume, _source, _origin) in both.items()} == {"east": 7000}


def test_one_volume_for_a_tunnel_and_the_road_above_goes_to_neither_and_a_count_at_the_surface_not_below(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sumolib.net.Net, "convertLonLat2XY", lambda self, x, y: (x, y))
    nodes = {"w": (0, 100), "m": (600, 100), "e": (1200, 100), "s": (600, 700), "t": (0, 112), "u": (1200, 112)}
    edges = [("west", "w", "m", ""), ("east", "m", "e", ""), ("side", "m", "s", ""), ("tunnel", "t", "u", '<param key="tunnel" value="yes"/>')]
    (tmp_path / "n.nod.xml").write_text("<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}"/>' for n, (x, y) in nodes.items()) + "</nodes>", encoding="utf-8")
    (tmp_path / "n.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{e}" from="{a}" to="{b}" numLanes="2" speed="13.9" type="highway.primary" spreadType="center">{more}</edge>' for e, a, b, more in edges) + "</edges>", encoding="utf-8")
    subprocess.run([resolve_sumo_program("netconvert"), "-n", str(tmp_path / "n.nod.xml"), "-e", str(tmp_path / "n.edg.xml"), "-o", str(tmp_path / "n.net.xml"),
                    "--no-turnarounds"], check=True, capture_output=True)
    net = sumolib.net.readNet(str(tmp_path / "n.net.xml"))
    x, y = net.getNode("m").getCoord()
    doubts: dict[str, str] = {}
    line = _table(tmp_path / "map.csv", [{"geometry": f"LINESTRING ({x - 600} {y + 5}, {x + 600} {y + 5})", "directions": "both", "vehicles_per_day": 30000, "kind": "modelled"}])
    assert volumes_by_edge(net, line, not_used=doubts) == {}
    assert doubts == dict.fromkeys(("west", "east", "tunnel"), "one_volume_for_a_tunnel_and_the_road_above")
    # The mark of the arm lies nearer to the tunnel than to the road it counts.
    arm = _table(tmp_path / "arm.csv", [{"geometry": f"POINT ({x + 24} {y + 9})", "directions": "both", "vehicles_per_day": 9000, "kind": "measured", "year": 2025,
                                         "junction": "1", "middle": f"POINT ({x} {y})"}])
    assert {edge: volume for edge, (volume, _source, _origin) in volumes_by_edge(net, arm, counts_year=2026).items()} == {"east": 9000}
