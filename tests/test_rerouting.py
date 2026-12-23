"""Vehicles that look for another way: they avoid a jam that has just begun, and keep off roads for destination traffic only."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from astra_sumo.core.command_runner import resolve_sumo_program
from astra_sumo.core.detector_twin import run_detector_twin
from astra_sumo.core.twin_calibrators import close_destination_roads, run_calibrated

pytestmark = pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO required")
MAIN, BESIDE = "wa ab be", "wa ac cd db be"


@pytest.fixture
def net(tmp_path: Path) -> Path:
    """A main road from w over a and b to e, and a way beside it over c and d that takes 600 m more."""
    nodes = {"w": (0, 0), "a": (300, 0), "b": (600, 0), "e": (900, 0), "c": (300, 300), "d": (600, 300)}
    (tmp_path / "n.nod.xml").write_text("<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}"/>' for n, (x, y) in nodes.items()) + "</nodes>", encoding="utf-8")
    (tmp_path / "n.edg.xml").write_text("<edges>" + "".join(f'<edge id="{a}{b}" from="{a}" to="{b}" numLanes="1" speed="14"/>'
                                                       for a, b in ("wa", "ab", "be", "ac", "cd", "db")) + "</edges>", encoding="utf-8")
    subprocess.run([resolve_sumo_program("netconvert"), "-n", str(tmp_path / "n.nod.xml"), "-e", str(tmp_path / "n.edg.xml"), "-o", str(tmp_path / "n.net.xml"),
                    "--no-turnarounds"], check=True, capture_output=True)
    return tmp_path / "n.net.xml"


def _ways(run_dir: Path) -> dict[str, str]:
    return dict(re.findall(r'<vehicle id="([^"]*)".*?edges="([^"]*)"', (run_dir / "ways.xml").read_text(encoding="utf-8"), re.S))


def _drive(net: Path, run_dir: Path, demand: list[Path], *options: str, additional: list[Path] | None = None, end: int = 4000) -> dict[str, str]:
    run_dir.mkdir(exist_ok=True)
    run = run_calibrated(net_file=net, run_dir=run_dir, additional_files=additional or [], begin=0, end=end, route_files=tuple(demand),
                         reroute_period_s=60, time_to_teleport_s=-1, sumo_options=(
                             "--vehroute-output", "ways.xml", "--vehroute-output.last-route", "true", "--vehroute-output.write-unfinished", "true", *options))
    assert run["status"] == "measured", run
    return _ways(run_dir)


def test_vehicles_leave_a_road_on_which_a_jam_has_just_begun(net: Path, tmp_path: Path) -> None:
    cars = [(600, f'<vehicle id="stands" depart="600"><route edges="{MAIN}"/><stop lane="ab_0" endPos="250" duration="3000"/></vehicle>')]
    cars += [(at, f'<vehicle id="v{at}" depart="{at}"><route edges="{MAIN}"/></vehicle>') for at in range(0, 3600, 20) if at != 600]
    demand = tmp_path / "jam.rou.xml"
    demand.write_text("<routes>" + "".join(text for _, text in sorted(cars)) + "</routes>", encoding="utf-8")
    ways = _drive(net, tmp_path / "run", [demand])
    assert all(ways[f"v{at}"] == MAIN for at in range(0, 500, 20))
    # The road is blocked from about 620 s on. With SUMO's default of 180 averaging steps no vehicle at all left it.
    late = [ways[f"v{at}"] for at in range(1800, 3400, 20)]
    assert late.count(BESIDE) > 0.9 * len(late)


def _tag(net: Path, edge: str) -> None:
    text = net.read_text(encoding="utf-8")
    start = text.index("</edge>", text.index(f'<edge id="{edge}"'))
    net.write_text(text[:start] + '<param key="vehicle" value="destination"/>' + text[start:], encoding="utf-8")


def test_rerouted_vehicles_keep_off_a_road_for_destination_traffic_unless_they_have_one(net: Path, tmp_path: Path) -> None:
    demand = tmp_path / "trips.rou.xml"
    demand.write_text("<routes>" + "".join(f'<vehicle id="{name}" depart="{at}"><route edges="{way}"/></vehicle>' for at, (name, way) in enumerate(
        {"through": MAIN, "legal": BESIDE, "to_it": "wa ab", "from_it": "ab be"}.items())) + "</routes>", encoding="utf-8")
    assert close_destination_roads(net, [demand], tmp_path, timeout_seconds=60)["additional"] is None
    _tag(net, "ab")
    # Rerouting alone leads the vehicle that had the legal way through the closed road.
    assert _drive(net, tmp_path / "open", [demand])["legal"] == MAIN
    run_dir = tmp_path / "closed"
    run_dir.mkdir()
    closing = close_destination_roads(net, [demand], run_dir, timeout_seconds=60)
    assert (closing["roads"], closing["vehicles_with_a_destination_there"], closing["vehicles_led_round"]) == (1, 2, 1)
    ways = _drive(net, run_dir, closing["demand"], "--ignore-route-errors", "true", additional=[closing["additional"]])
    assert ways == {"through": BESIDE, "legal": BESIDE, "to_it": "wa ab", "from_it": "ab be"}


def test_a_vehicle_without_another_way_may_pass(net: Path, tmp_path: Path) -> None:
    _tag(net, "wa")
    _tag(net, "be")
    demand = tmp_path / "trips.rou.xml"
    demand.write_text('<routes><vehicle id="v" depart="0"><route edges="ab be"/></vehicle></routes>', encoding="utf-8")
    assert close_destination_roads(net, [demand], tmp_path, timeout_seconds=60)["vehicles_with_a_destination_there"] == 1


def test_the_settings_belong_to_whole_trips(tmp_path: Path) -> None:
    files = {}
    for name in ("net_file", "detectors_csv", "counts_csv"):
        files[name] = tmp_path / f"{name}.txt"
        files[name].write_text("detector_id\n", encoding="utf-8")
    with pytest.raises(ValueError, match="whole_trips_model"):
        run_detector_twin(**files, output_dir=tmp_path / "a", fit_method="calibrators", supply={"whole_trips_model": "microscopic"})
    with pytest.raises(ValueError, match="reroute_period_s"):
        run_detector_twin(**files, output_dir=tmp_path / "b", supply={"reroute_period_s": 60})
