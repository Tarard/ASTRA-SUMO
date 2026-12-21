"""A passenger-car type fitted to evidence: how much road a queued car takes and how fast a queue discharges.

SUMO's default car is 5 m long, stops 2.5 m behind its leader and drives with ``sigma`` 0.5. Whether a counted
flow gets through a signal depends on these: the standstill spacing decides how many cars a short edge stores,
the discharge headway how many a green passes. Both can be observed, the first on an aerial photo of a queue, the
second in published measurements of saturation flow. This module takes such evidence, each value with its
source, and returns the type whose simulated queue has that spacing and that headway.

``length`` and ``minGap`` follow from the evidence directly. The headway is then set with ``sigma``, the driver
imperfection of the Krauss model, measured the way the field studies measure it: a saturated one-lane approach
to a signal, headways at the stop line from the fifth vehicle of each queue on.

Evidence is not proof. The type says what the cited sources say about cars in general; it is not a measurement
of the fleet on the simulated day, and the result keeps the sources so a reader can judge them.
"""
from __future__ import annotations

import json
import statistics
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .command_runner import run_command

SCHEMA = "astra.vehicle-type/v1"
DEFAULT_LENGTH_M = 5.0  # SUMO's passenger car
DEFAULT_MIN_GAP_M = 2.5
FIRST_COUNTED_POSITION = 5  # headways from this queue position on, as in saturation-flow surveys
HEADWAY_TOLERANCE_S = 0.02
QUANTITIES = ("queue_spacing_m", "vehicle_length_m", "discharge_headway_s")
_RANGES = {"queue_spacing_m": (4.0, 12.0), "vehicle_length_m": (3.0, 7.0), "discharge_headway_s": (1.2, 3.0)}


def read_evidence(evidence: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The quantities of an evidence table, each ``{"value", "source", ...}``; a value needs its source."""
    unknown = set(evidence) - set(QUANTITIES) - {"speed_limit_kmh", "notes"}
    if unknown:
        raise ValueError(f"evidence takes {', '.join(QUANTITIES)}, speed_limit_kmh and notes, not {sorted(unknown)}")
    found: dict[str, dict[str, Any]] = {}
    for name in QUANTITIES:
        entry = evidence.get(name)
        if entry is None:
            continue
        if not isinstance(entry, dict) or "value" not in entry or not str(entry.get("source") or "").strip():
            raise ValueError(f"evidence.{name} needs a value and the source it was read from")
        value = float(entry["value"])
        low, high = _RANGES[name]
        if not low <= value <= high:
            raise ValueError(f"evidence.{name} of {value:g} lies outside {low:g} to {high:g}")
        found[name] = {**entry, "value": value}
    if not found:
        raise ValueError("evidence names none of " + ", ".join(QUANTITIES))
    return found


def _rig(work_dir: Path, *, speed_m_s: float, netconvert_binary: str, timeout_seconds: float) -> Path:
    """A one-lane road through a signal with a one-lane side road, half the cycle green for each."""
    (work_dir / "rig.nod.xml").write_text(
        '<nodes><node id="a" x="0" y="0"/><node id="b" x="600" y="0" type="traffic_light"/>'
        '<node id="c" x="1200" y="0"/><node id="d" x="600" y="-300"/><node id="e" x="600" y="300"/></nodes>\n',
        encoding="utf-8")
    (work_dir / "rig.edg.xml").write_text(
        "<edges>" + "".join(f'<edge id="{first}{second}" from="{first}" to="{second}" numLanes="1" speed="{speed_m_s:g}"/>'
                            for first, second in ("ab", "bc", "db", "be")) + "</edges>\n", encoding="utf-8")
    net = work_dir / "rig.net.xml"
    built = run_command([netconvert_binary, "-n", "rig.nod.xml", "-e", "rig.edg.xml", "-o", net.name,
                         "--no-turnarounds", "true", "--tls.cycle.time", "90", "--no-warnings", "true"],
                        cwd=work_dir, timeout_seconds=timeout_seconds)
    if built.status != "pass" or not net.is_file():
        raise OSError(f"netconvert did not build the signal approach: {(built.stderr or built.error)[-300:]}")
    return net


def queue_headways(event_file: Path) -> list[float]:
    """Stop-line headways of queued vehicles from ``FIRST_COUNTED_POSITION`` on, from instant-loop leave events."""
    times = [float(event.get("time")) for event in ET.parse(event_file).getroot()
             if event.get("state") == "leave" and event.get("occupancy") is not None]
    headways: list[float] = []
    position = 1
    for earlier, later in zip(times, times[1:]):
        if later - earlier > 8.0:  # the red between two queues
            position = 1
            continue
        position += 1
        if position >= FIRST_COUNTED_POSITION:
            headways.append(later - earlier)
    return headways


def discharge_headway(vtype: dict[str, float], work_dir: Path, *, speed_limit_kmh: float = 50.0,
                      seeds: tuple[int, ...] = (1, 2, 3), sumo_binary: str = "sumo",
                      netconvert_binary: str = "netconvert", timeout_seconds: float = 600.0) -> dict[str, Any]:
    """Mean and median queue discharge headway of a vehicle type at a saturated one-lane signal approach."""
    work_dir.mkdir(parents=True, exist_ok=True)
    net = work_dir / "rig.net.xml"
    if not net.is_file():
        _rig(work_dir, speed_m_s=speed_limit_kmh / 3.6, netconvert_binary=netconvert_binary,
             timeout_seconds=timeout_seconds)
    attributes = " ".join(f'{key}="{value:g}"' for key, value in sorted(vtype.items()))
    (work_dir / "rig.rou.xml").write_text(
        f'<routes><vType id="car" {attributes}/>'
        '<flow id="main" type="car" from="ab" to="bc" begin="0" end="7200" vehsPerHour="1700" departSpeed="max"/>'
        '<flow id="side" type="car" from="db" to="be" begin="0" end="7200" vehsPerHour="100"/></routes>\n',
        encoding="utf-8")
    (work_dir / "rig.add.xml").write_text(
        '<additional><instantInductionLoop id="stop_line" lane="ab_0" pos="-1" friendlyPos="true" '
        'file="rig-events.xml"/></additional>\n', encoding="utf-8")
    headways: list[float] = []
    for seed in seeds:
        ran = run_command([sumo_binary, "-n", net.name, "-r", "rig.rou.xml", "-a", "rig.add.xml", "--seed", str(seed),
                           "--end", "7200", "--no-step-log", "true", "--no-warnings", "true"],
                          cwd=work_dir, timeout_seconds=timeout_seconds)
        if ran.status != "pass":
            raise OSError(f"sumo did not run the signal approach: {(ran.stderr or ran.error)[-300:]}")
        headways.extend(queue_headways(work_dir / "rig-events.xml"))
    if not headways:
        raise OSError("no queue formed at the signal approach")
    return {"mean_s": round(statistics.fmean(headways), 3), "median_s": round(statistics.median(headways), 3),
            "headways": len(headways), "seeds": list(seeds), "speed_limit_kmh": speed_limit_kmh,
            "from_queue_position": FIRST_COUNTED_POSITION}


def fit_vehicle_type(*, evidence: dict[str, Any], output_dir: Path, sumo_binary: str = "sumo",
                     netconvert_binary: str = "netconvert", timeout_seconds: float = 600.0) -> dict[str, Any]:
    """Write ``vehicle-type.json``: the car type that reproduces the evidence, what it reaches, and the sources.

    ``evidence`` holds any of ``queue_spacing_m`` (front to front in a standing queue), ``vehicle_length_m`` and
    ``discharge_headway_s`` (mean headway at the stop line of a saturated lane), each as ``{"value", "source"}``
    with whatever else describes the measurement, and optionally ``speed_limit_kmh`` of the lanes the headway
    was measured on (50). A quantity without evidence keeps SUMO's default.
    """
    found = read_evidence(evidence)
    speed = float(evidence.get("speed_limit_kmh", 50.0))
    output_dir.mkdir(parents=True, exist_ok=True)
    length = found["vehicle_length_m"]["value"] if "vehicle_length_m" in found else DEFAULT_LENGTH_M
    vtype: dict[str, float] = {}
    if "vehicle_length_m" in found:
        vtype["length"] = round(length, 2)
    if "queue_spacing_m" in found:
        gap = found["queue_spacing_m"]["value"] - length
        if gap < 0.5:
            raise ValueError(f"queue spacing {found['queue_spacing_m']['value']:g} m leaves {gap:.2f} m behind a "
                             f"{length:g} m vehicle; give the vehicle length the spacing was read with")
        vtype["minGap"] = round(gap, 2)
    work = output_dir / "signal-approach"
    report: dict[str, Any] = {"schema": SCHEMA, "status": "measured", "reason": "", "evidence": found,
                              "speed_limit_kmh": speed, "trials": []}

    def measure(candidate: dict[str, float]) -> float:
        result = discharge_headway(candidate, work, speed_limit_kmh=speed, sumo_binary=sumo_binary,
                                   netconvert_binary=netconvert_binary, timeout_seconds=timeout_seconds)
        report["trials"].append({"vtype": dict(candidate), **result})
        return result["mean_s"]

    if "discharge_headway_s" in found:
        target = found["discharge_headway_s"]["value"]
        low, high = 0.0, 1.0
        reach = {low: measure({**vtype, "sigma": low}), high: measure({**vtype, "sigma": high})}
        if not reach[low] - HEADWAY_TOLERANCE_S <= target <= reach[high] + HEADWAY_TOLERANCE_S:
            report.update(status="blocked", reason="discharge_headway_outside_what_sigma_reaches",
                          reachable_headway_s=[reach[low], reach[high]])
        else:
            sigma, achieved = (low, reach[low]) if abs(reach[low] - target) <= abs(reach[high] - target) else (
                high, reach[high])
            for _round in range(7):
                if abs(achieved - target) <= HEADWAY_TOLERANCE_S:
                    break
                middle = round((low + high) / 2, 3)
                value = measure({**vtype, "sigma": middle})
                low, high = (middle, high) if value < target else (low, middle)
                if abs(value - target) < abs(achieved - target):
                    sigma, achieved = middle, value
            vtype["sigma"] = sigma
    reached = measure(vtype) if report["status"] == "measured" and "sigma" not in vtype else None
    if report["status"] == "measured":
        final = next(trial for trial in reversed(report["trials"]) if trial["vtype"] == vtype)
        report["vtype"] = vtype
        report["reached"] = {
            "queue_spacing_m": round(vtype.get("length", DEFAULT_LENGTH_M) + vtype.get("minGap", DEFAULT_MIN_GAP_M), 2),
            "discharge_headway_s": final["mean_s"] if reached is None else reached,
            "discharge_headway_median_s": final["median_s"]}
    report["claim_boundary"] = ("A car type that reproduces the cited values at a one-lane signal approach. The "
                                "sources describe cars in general, not the fleet of the simulated day.")
    target_file = output_dir / "vehicle-type.json"
    target_file.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    report["file"] = str(target_file)
    return report


def read_vehicle_type(path: Path) -> dict[str, Any]:
    """The ``vtype`` attributes and evidence of a ``vehicle-type.json`` that reached its targets."""
    report = json.loads(path.read_text(encoding="utf-8"))
    if report.get("schema") != SCHEMA or report.get("status") != "measured" or not isinstance(report.get("vtype"), dict):
        raise ValueError(f"{path} is not a measured {SCHEMA} file")
    allowed = {"length", "minGap", "sigma"}
    if set(report["vtype"]) - allowed:
        raise ValueError(f"{path}: vtype takes {sorted(allowed)} only")
    return {"vtype": {key: float(value) for key, value in report["vtype"].items()},
            "evidence": report.get("evidence", {}), "reached": report.get("reached", {})}
