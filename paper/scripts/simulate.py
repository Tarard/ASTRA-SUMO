"""Seeded common-OD simulation for experiment A (a sanity check, not a validation).

Every network of an area receives the same trips: the seeded point pairs of ``net_metrics.od_points``, snapped to
edges by ``net_metrics.snap_pairs`` (the same snapping as the reachability measure), with evenly spaced departures
over one hour. A pair without an edge at either end is not written. ``duarouter`` then routes the trips and drops
the ones it cannot route; only routed vehicles are simulated. (``sumo --ignore-route-errors`` is not used: it
inserts unroutable trips and teleports them to their destination, so they would count as arrived.)
Completion is arrived vehicles over all OD pairs. The output is SUMO's own statistics.
"""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import sumo

SUMO_BIN = Path(sumo.SUMO_HOME) / "bin" / "sumo"
DUAROUTER_BIN = Path(sumo.SUMO_HOME) / "bin" / "duarouter"


def write_trips(path: Path, snapped: list[tuple[str | None, str | None]], horizon: float) -> int:
    """Trips for the snapped pairs; a pair without an edge at either end is left out and counted as not loaded."""
    lines = ['<routes>', '  <vType id="car" vClass="passenger"/>']
    count = len(snapped)
    written = 0
    for index, (origin, destination) in enumerate(snapped):
        if origin is None or destination is None or origin == destination:
            continue
        depart = horizon * index / count
        lines.append(f'  <trip id="t{index}" type="car" depart="{depart:.2f}" from="{origin}" to="{destination}"/>')
        written += 1
    lines.append("</routes>")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return written


def run(net_file: Path, snapped, out_dir: Path, *, seed: int = 42, env=None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    trips = out_dir / "trips.xml"
    count = len(snapped)
    written = write_trips(trips, snapped, horizon=3600.0)
    routes = out_dir / "routes.rou.xml"
    router = subprocess.run(
        [str(DUAROUTER_BIN), "--net-file", str(net_file), "--route-files", str(trips), "--output-file", str(routes),
         "--ignore-errors", "true", "--seed", str(seed), "--no-step-log", "true"],
        capture_output=True, text=True, env=env,
    )
    (out_dir / "duarouter.log").write_text(router.stdout + router.stderr, encoding="utf-8")
    routed = sum(1 for _, elem in ET.iterparse(routes) if elem.tag == "vehicle") if routes.is_file() else 0
    statistics = out_dir / "statistics.xml"
    command = [
        str(SUMO_BIN),
        "--net-file", str(net_file),
        "--route-files", str(routes),
        "--seed", str(seed),
        "--end", "7200",
        "--time-to-teleport", "300",
        "--no-step-log", "true",
        "--statistic-output", str(statistics),
        "--duration-log.statistics", "true",
    ]
    process = subprocess.run(command, capture_output=True, text=True, env=env)
    (out_dir / "sumo.log").write_text(process.stdout + process.stderr, encoding="utf-8")
    result = {
        "command": command,
        "returncode": process.returncode,
        "od_pairs": count,
        "trips_written": written,
        "routed": routed,
        "routed_share": routed / count if count else None,
    }
    if not statistics.is_file():
        return result
    root = ET.parse(statistics).getroot()
    vehicles = root.find("vehicles")
    teleports = root.find("teleports")
    trip_stats = root.find("vehicleTripStatistics")
    if vehicles is not None:
        loaded = int(vehicles.get("loaded", 0))
        inserted = int(vehicles.get("inserted", 0))
        result.update(
            loaded=loaded,
            inserted=inserted,
            running=int(vehicles.get("running", 0)),
            waiting=int(vehicles.get("waiting", 0)),
        )
    if teleports is not None:
        result.update(
            teleports=int(teleports.get("total", 0)),
            teleports_jam=int(teleports.get("jam", 0)),
            teleports_yield=int(teleports.get("yield", 0)),
            teleports_wrong_lane=int(teleports.get("wrongLane", 0)),
        )
    if trip_stats is not None:
        result.update(
            arrived=int(trip_stats.get("count", 0)),
            mean_duration_s=float(trip_stats.get("duration", 0)),
            mean_time_loss_s=float(trip_stats.get("timeLoss", 0)),
        )
        result["completion_share"] = result["arrived"] / count
    return result
