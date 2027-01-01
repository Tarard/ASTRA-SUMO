"""Lights with one green stage for cars, on small networks built by netconvert."""

from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core import osm_workflow
from astra_sumo.core.candidate_contracts import file_sha256
from astra_sumo.core.command_runner import run_command
from astra_sumo.core.one_stage_lights import keep_planned_cycles
from astra_sumo.core.twin_supply import replanned_network
from native_sumo import start_sumo

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")


def _net(tmp_path: Path, *, crossing: bool = False, side_road: bool = False, side_rights: str = "") -> Path:
    """A road from a to b with a light at m; with a foot path across it, or with a side road from s."""
    nodes = {"a": (0, 0), "m": (400, 0), "b": (800, 0)}
    edges = [("in", "a", "m", ""), ("out", "m", "b", "")]
    if crossing:
        nodes |= {"p": (400, 60), "q": (400, -60)}
        edges += [(f"{x}{y}", x, y, 'allow="pedestrian"') for x, y in (("p", "m"), ("m", "p"), ("q", "m"), ("m", "q"))]
    if side_road:
        nodes["s"] = (400, -300)
        edges.append(("side", "s", "m", side_rights))
    files = {
        "nod": "<nodes>" + "".join(f'<node id="{name}" x="{x}" y="{y}" type="{"traffic_light" if name == "m" else "priority"}"/>'
                                   for name, (x, y) in nodes.items()) + "</nodes>",
        "edg": "<edges>" + "".join(f'<edge id="{name}" from="{start}" to="{end}" numLanes="1" speed="13.89" '
                                   f'{rights or "disallow=" + chr(34) + "pedestrian" + chr(34)}/>'
                                   for name, start, end, rights in edges) + "</edges>",
        "con": "<connections>" + ('<crossing node="m" edges="in" priority="1"/>' if crossing else "") + "</connections>"}
    for kind, text in files.items():
        (tmp_path / f"net.{kind}.xml").write_text(text)
    net = tmp_path / "net.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "net.nod.xml"), "-e", str(tmp_path / "net.edg.xml"), "-x",
                        str(tmp_path / "net.con.xml"), "--tls.default-type", "actuated", "--no-turnarounds", "true",
                        "--walkingareas", str(crossing).lower(), "-o", str(net)])
    assert done.returncode == 0, done.stderr
    return net


def _program(net: Path) -> tuple[str | None, list[dict[str, str]]]:
    logic = ET.parse(net).getroot().find("tlLogic")
    return logic.get("type"), [dict(phase.attrib) for phase in logic.findall("phase")]


def _without_programs(net: Path) -> list[str]:
    root = ET.parse(net).getroot()
    for logic in root.findall("tlLogic"):
        root.remove(logic)
    return [ET.canonicalize(ET.tostring(element, encoding="unicode"), strip_text=True) for element in root]


def _stops_in_an_hour(net: Path) -> int:
    """How often the empty road's light goes from green to yellow."""
    sumo = start_sumo(["sumo", "-n", str(net), "--no-step-log", "--no-warnings"], label=str(net))
    try:
        states = []
        for _ in range(3600):
            sumo.simulationStep()
            states.append(sumo.trafficlight.getRedYellowGreenState("m")[0])
        return sum(before in "Gg" and after == "y" for before, after in zip(states, states[1:]))
    finally:
        sumo.close()


def test_a_light_with_one_car_stage_runs_its_planned_seconds(tmp_path: Path) -> None:
    net = _net(tmp_path)
    before = file_sha256(net)
    report = keep_planned_cycles(net, tmp_path / "out", network_for_cars=True)
    built = Path(report["net_file"])
    assert (report["status"], report["changed_count"]) == ("measured", 1)
    kind, phases = _program(built)
    assert kind == "static"
    assert [(phase["duration"], phase["state"]) for phase in phases] == [
        (phase["duration"], phase["state"]) for phase in _program(net)[1]]
    assert not any({"minDur", "maxDur", "next"} & phase.keys() for phase in phases)
    assert report["lights"] == [{"signal": "m", "rested_in_green": False, "changed": True, "cycle_s": 90.0, "green_s": 82.0}]
    # Nothing but the program differs, and the net given is as it was.
    assert _without_programs(built) == _without_programs(net) and file_sha256(net) == before
    assert _stops_in_an_hour(net) > 200 and 38 <= _stops_in_an_hour(built) <= 41


@pytest.mark.parametrize("for_cars", [False, True])
def test_a_light_that_rests_until_a_walker_comes_stays_only_where_people_walk(tmp_path: Path, for_cars: bool) -> None:
    net = _net(tmp_path, crossing=True)
    assert "next" in _program(net)[1][0] and _stops_in_an_hour(net) == 0
    report = keep_planned_cycles(net, tmp_path / "out", network_for_cars=for_cars)
    assert report["lights"][0]["rested_in_green"] and report["lights"][0]["changed"] is for_cars
    if for_cars:
        assert _stops_in_an_hour(Path(report["net_file"])) >= 38
    else:
        assert (report["status"], report["net_file"], report["left_resting_count"]) == ("no_effect", str(net), 1)


def test_the_light_stays_fixed_when_a_twin_plans_the_programs_again(tmp_path: Path) -> None:
    built = Path(keep_planned_cycles(_net(tmp_path), tmp_path / "out", network_for_cars=True)["net_file"])
    # A red longer than a clearance, as a longer foot stage leaves it: a twin then plans every program again.
    tree = ET.parse(built)
    phases = tree.getroot().find("tlLogic").findall("phase")
    phases[0].set("duration", "77")
    phases[-1].set("duration", "10")
    tree.write(built)
    replanned = replanned_network(built, tmp_path / "replanned.net.xml")
    assert replanned["status"] == "measured"
    kind, phases = _program(Path(replanned["file"]))
    assert kind == "static" and not any({"minDur", "maxDur", "next"} & phase.keys() for phase in phases)
    assert 38 <= _stops_in_an_hour(Path(replanned["file"])) <= 41


def test_a_light_with_a_side_road_is_not_touched(tmp_path: Path) -> None:
    net = _net(tmp_path, side_road=True)
    report = keep_planned_cycles(net, tmp_path / "out", network_for_cars=True)
    assert (report["status"], report["net_file"], report["lights"]) == ("no_effect", str(net), [])
    assert not list((tmp_path / "out").glob("*.net.xml"))


@pytest.mark.parametrize("cut", ["a side road for buses", "a red for everybody"])
def test_a_light_whose_plan_gives_the_cars_little_green_stays_as_built(tmp_path: Path, cut: str) -> None:
    """The other stage belongs to a stream that is no car's: the built light ends it early, fixed seconds would not."""
    if cut == "a side road for buses":
        net = _net(tmp_path, side_road=True, side_rights='allow="bus"')
    else:
        net = _net(tmp_path)
        tree = ET.parse(net)
        phases = tree.getroot().find("tlLogic").findall("phase")
        phases[0].set("duration", "42")
        phases[-1].set("duration", "45")
        tree.write(net)
    before = file_sha256(net)
    report = keep_planned_cycles(net, tmp_path / "out", network_for_cars=True)
    assert (report["status"], report["net_file"], report["changed_count"]) == ("no_effect", str(net), 0)
    assert (report["left_with_little_green_count"], report["left_resting_count"]) == (1, 0)
    light = report["lights"][0]
    assert light["signal"] == "m" and light["reason"] == "plan_gives_the_cars_less_green_than_the_built_light_can"
    assert light["green_s"] < 0.6 * light["cycle_s"] and file_sha256(net) == before


def test_the_build_changes_the_lights_only_when_asked(tmp_path: Path, monkeypatch) -> None:
    calls = []

    def changed(net_file, _output, *, network_for_cars):
        calls.append(network_for_cars)
        return {"status": "measured", "net_file": str(tmp_path / "cycles.net.xml")}

    monkeypatch.setattr(osm_workflow.cleanup, "keep_planned_cycles", changed)
    for asked, layers in (
            (False, {}), (True, {"vehicle": {"gate": "pass"}}), (True, {"vehicle": {"gate": "blocked"}}), (True, {"multimodal": {}})):
        run = osm_workflow.cleanup._Run(net_file=tmp_path / "core.net.xml", output_dir=tmp_path, one_stage_lights_keep_cycle=asked,
                                        network_layers_section={"network_layers": layers})
        osm_workflow.cleanup._keep_planned_cycles(run)
        assert run.net_file == tmp_path / ("cycles.net.xml" if asked else "core.net.xml")
        assert (run.one_stage_lights_report is None) is not asked
    assert calls == [True, False, False]


def test_the_build_plans_the_lights_again_only_when_vehicles_alone_are_asked_for(tmp_path: Path, monkeypatch) -> None:
    calls, joined = [], []

    def planned(net_file, output, *, timeout_seconds):
        calls.append((net_file, timeout_seconds))
        return {"status": "measured", "file": str(output)}

    def one_light(net_file, osm_file, output):
        joined.append((net_file, osm_file))
        return {"status": "no_effect", "file": None}

    monkeypatch.setattr(osm_workflow.cleanup, "replanned_network", planned)
    monkeypatch.setattr(osm_workflow.cleanup, "one_light_per_junction", one_light)
    ok, blocked = {"gate": "review_required"}, {"gate": "blocked"}
    for profile, layers, again in (("multimodal", {"vehicle": ok}, True), ("multimodal", {"vehicle": blocked}, False),
                                   ("multimodal", {"vehicle": ok, "multimodal": ok}, False), ("multimodal", {"multimodal": ok}, False),
                                   ("vehicle_core", {"vehicle": ok}, False)):
        core = tmp_path / "core.net.xml"
        run = osm_workflow.cleanup._Run(net_file=core, output_dir=tmp_path, prefix="p", timeout_seconds=9, osm_file=tmp_path / "map.osm",
                                        build_kwargs={"netconvert_profile": profile},
                                        network_layers_section={"network_layers": layers})
        osm_workflow.cleanup._plan_signals_for_cars(run)
        assert run.net_file == (tmp_path / "car_signals" / "p_car_signals.net.xml" if again else core)
        assert (run.car_signals_report is not None) is again
    assert calls == [(tmp_path / "core.net.xml", 9)]
    assert joined == [(tmp_path / "car_signals" / "p_car_signals.net.xml", tmp_path / "map.osm")]


@pytest.mark.parametrize("status", ["measured", "no_effect", "blocked"])
def test_the_lights_of_one_junction_go_together_once_they_are_planned_for_cars(tmp_path: Path, monkeypatch, status: str) -> None:
    """With the stages of walkers still in the programs nothing is joined."""
    core, planned, one = (tmp_path / f"{name}.net.xml" for name in ("core", "planned", "one"))
    monkeypatch.setattr(osm_workflow.cleanup, "replanned_network", lambda *_args, **_options: {
        "status": status, "file": str(planned) if status == "measured" else None})
    monkeypatch.setattr(osm_workflow.cleanup, "one_light_per_junction", lambda net_file, _osm, _output: {
        "status": "measured", "file": str(one), "from": net_file})
    run = osm_workflow.cleanup._Run(net_file=core, output_dir=tmp_path, prefix="p", timeout_seconds=9, osm_file=None,
                                    build_kwargs={"netconvert_profile": "multimodal"},
                                    network_layers_section={"network_layers": {"vehicle": {"gate": "pass"}}})
    osm_workflow.cleanup._plan_signals_for_cars(run)
    assert run.net_file == (core if status == "blocked" else one)
    assert run.car_signals_report.get("one_light_per_junction", {}).get("from") == {"measured": planned, "no_effect": core, "blocked": None}[status]
