"""Behaviour of the opt-in passage planner and its twin build request."""
from __future__ import annotations

import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from astra_sumo import cli
from astra_sumo.core import twin_calibrators
from astra_sumo.core.twin_calibrators import write_calibrators
from astra_sumo.tools.digital_twin_tools import sumo_detector_twin


@pytest.fixture
def network(tmp_path: Path) -> Path:
    net = tmp_path / "fork.xml"
    net.write_text(
        '<net><edge id=":internal" function="internal"><lane length="1"/></edge>'
        + "".join(f'<edge id="{edge}" from="x"><lane length="{2 if edge == "b" else 80}"/></edge>'
                  for edge in "abcdef")
        + '<connection from="a" to="b" fromLane="0" dir="l"/>'
          '<connection from="a" to="b" fromLane="0" dir="l"/>'
          '<connection from="a" to="b" fromLane="1" dir="l"/>'
          '<connection from="a" to="c" fromLane="2" dir="s"/>'
          '<connection from="b" to="d" fromLane="0" dir="s"/>'
          '<connection from="b" to="e" fromLane="1" dir="s"/>'
          '<connection from="c" to="f" fromLane="0" dir="t"/></net>', encoding="utf-8")
    return net


def build(network, routes, policy, *, edge="a", vehicle=None):
    path = network.parent / f"{policy}.add.xml"
    result = write_calibrators(driven=routes, constraints={(0, 900, edge): 83, (1800, 2700, edge): 0},
                               output_file=path, passage_policy=policy, vehicle_type=vehicle, net_file=network)
    root = ET.parse(path).getroot()
    weights = {r.attrib["edges"]: float(r.attrib["probability"]) for r in root.iter("route")}
    return root, result, weights


def test_local_preserves_observations_and_conditional_route_weights(network):
    original = network.read_bytes()
    routes = [("a", "b", "d")] * 60 + [("a", "b", "e")] * 30 + [("a", "c")] * 10
    root, result, w = build(network, routes + [("a",), ("a", "c", "f")], "local")
    assert set(w) == {"a b d", "a b e", "a c"}
    assert sum(w.values()) == pytest.approx(100)
    assert w["a b d"] / w["a b e"] == pytest.approx(2)
    assert w["a c"] == pytest.approx(0.15 * 10 + 0.85 * 100 / 3)
    plan = result["passage_plan"]
    assert plan["balanced_splits"] == 1 and plan["excluded_routes"] == 2
    assert plan["edge_share_on_route"] == pytest.approx(5 / 6)
    assert result["routes_onward"] == 3
    assert [(f.get("begin"), f.get("vehsPerHour")) for f in root.iter("flow")] == [("0", "332.00"), ("1800", "0.00")]
    assert root.find("vType") is None  # the car stays SUMO's default unless a vehicle type is given
    for flow in root.iter("flow"):
        assert "type" not in flow.attrib and float(flow.get("departPos")) == pytest.approx(4.9)
    assert network.read_bytes() == original


def test_a_moderate_split_is_left_as_fitted(network):
    routes = [("a", "b", "d")] * 6 + [("a", "b", "e")] + [("a", "c")] * 3
    _, result, local = build(network, routes, "local")
    assert local == {"a b d": 6, "a b e": 1, "a c": 3}
    assert result["passage_plan"]["balanced_splits"] == 0


def test_vehicle_type_alone_keeps_the_routes_and_types_the_flows(network):
    root, result, w = build(network, [("a",), ("a", "c", "f")], None, vehicle={"length": 4.5, "minGap": 2.3})
    assert w == {"a": 1, "a c f": 1}
    assert result["passage_plan"]["policy"] is None
    car = root.find("vType")
    assert (car.get("length"), car.get("minGap")) == ("4.5", "2.3")
    assert all(flow.get("type") == car.get("id") and flow.get("departPos") == "4.4" for flow in root.iter("flow"))


def test_fallback_keeps_last_route_and_starts_inside_short_lane(network):
    root, result, w = build(network, [("b",)], "local", edge="b")
    assert w == {"b": 1}
    assert result["passage_plan"]["fallback_distributions"] == ["onward_b"]
    assert 0 <= float(root.find("calibrator/flow").get("departPos")) < 2


def test_unrequested_policy_preserves_original_plan(network):
    root, result, w = build(network, [("a",), ("a", "c", "f")], None)
    assert w == {"a": 1, "a c f": 1}
    assert "passage_plan" not in result and root.find("vType") is None
    assert all("departPos" not in flow.attrib and "type" not in flow.attrib for flow in root.iter("flow"))


@pytest.mark.parametrize("method,policy", [("dynamic", "local"), ("calibrators", "bogus")])
def test_bad_request_is_blocked_before_fitting(network, tmp_path, method, policy):
    result = sumo_detector_twin(net_file=str(network), detectors_csv=str(network), counts_csv=str(network),
                                output_dir=str(tmp_path / "output"), fit_method=method, supply={"passage_policy": policy})
    assert result["status"] == "blocked" and "passage_policy" in result["reason"]
    assert not (tmp_path / "output").exists()


@pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO required")
def test_cli_replays_complete_passages_and_separates_holdout(tmp_path, monkeypatch):
    nodes, edges, net = (tmp_path / name for name in ("n.nod.xml", "e.edg.xml", "road.net.xml"))
    nodes.write_text("<nodes>" + "".join(f'<node id="{i}" x="{i * 600}" y="0"/>' for i in range(5)) + "</nodes>")
    edges.write_text("<edges>" + "".join(f'<edge id="e{i}" from="{i}" to="{i+1}"/>' for i in range(4)) + "</edges>")
    subprocess.run(["netconvert", "-n", str(nodes), "-e", str(edges), "-o", str(net)], check=True)
    detectors, counts = tmp_path / "detectors.csv", tmp_path / "counts.csv"
    detectors.write_text("detector_id,edge_id,pos\nfit,e0,0.10\nfield,e1,100\n")
    counts.write_text("detector_id,begin,end,count\nfit,0,900,60\nfield,0,900,4321\n")
    request = tmp_path / "build.json"
    output = tmp_path / "twin"
    request.write_text(json.dumps({"net_file": str(net), "detectors_csv": str(detectors), "counts_csv": str(counts),
                                   "output_dir": str(output), "seed": 1, "fit_method": "calibrators",
                                   "supply": {"passage_policy": "local", "unserved_phases": "keep"},
                                   "holdout_detectors": ["field"]}))
    monkeypatch.setattr(twin_calibrators, "RANDOM_TRIPS", 200)
    assert cli.main(["twin", "build", str(request)]) == 0
    report = json.loads((output / "twin.manifest.json").read_text())
    assert report["status"] == "measured" and report["inputs_unchanged"]
    stages = report["stages"]
    assert stages["fit"]["passage_plan"]["policy"] == "local"
    assert stages["run"]["calibrators"]["inserted_share"] == 1
    assert [cal.get("edge") for cal in ET.parse(report["artifacts"]["calibrators"]).iter("calibrator")] == ["e0"]
    cards = stages["comparison"]["scorecards"]
    assert cards["fit"]["per_interval"]["MAE"] == 0
    assert cards["holdout"]["per_interval"]["observed_total"] == 4321
    assert cards["holdout"]["per_interval"]["simulated_total"] <= 60


@pytest.mark.parametrize("states,dropped", [(["GG"], True), (["Gg"], False), (["Gr", "rG"], False)])
def test_screen_only_drops_weak_crossing_on_simultaneous_protected_green(tmp_path, states, dropped):
    net = tmp_path / "fork.xml"
    net.write_text(
        '<net><edge id=":j" function="internal"><lane id=":x" shape="0,0 1,1"/>'
        '<lane id=":y" shape="1,0 0,1"/></edge>'
        + "".join(f'<edge id="{edge}" from="x"><lane length="50"/></edge>' for edge in "abcde")
        + '<tlLogic id="t">' + "".join(f'<phase state="{s}"/>' for s in states) + '</tlLogic>'
          '<connection from="b" to="d" fromLane="0" via=":x" tl="t" linkIndex="0"/>'
          '<connection from="c" to="e" fromLane="0" via=":y" tl="t" linkIndex="1"/></net>')
    _, result, w = build(net, [("a", "b", "d")] * 2 + [("a", "c", "e")], "screened")
    assert result["passage_plan"]["turn_screen"]["excluded_routes"] == int(dropped)
    assert ("a c e" not in w) == dropped
    assert "a b d" in w


def test_screen_never_empties_a_distribution_when_turn_has_no_alternative(tmp_path):
    from astra_sumo.core.twin_turn_conflicts import screen_turns

    net = tmp_path / "conflict.xml"
    net.write_text(
        '<net><edge id=":j" function="internal"><lane id=":x" shape="0,0 1,1"/>'
        '<lane id=":y" shape="1,0 0,1"/></edge>'
        '<tlLogic id="t"><phase state="GG"/></tlLogic>'
        '<connection from="b" to="d" via=":x" tl="t" linkIndex="0"/>'
        '<connection from="c" to="e" via=":y" tl="t" linkIndex="1"/></net>')
    plan = ET.fromstring(
        '<additional><routeDistribution id="one"><route edges="a b d" probability="1"/></routeDistribution>'
        '<routeDistribution id="two"><route edges="b d" probability="1"/></routeDistribution>'
        '<routeDistribution id="three"><route edges="c e" probability="1"/></routeDistribution></additional>')
    before = ET.tostring(plan)
    result = screen_turns(plan, net)
    assert result["distributions_without_alternative"] == ["three"]
    assert result["excluded_routes"] == 0
    assert ET.tostring(plan) == before
