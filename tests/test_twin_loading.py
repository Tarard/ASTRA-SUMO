"""Behaviour of the paced passage policy. Only the marked CLI test invokes SUMO."""
from __future__ import annotations

import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter

import pytest

from astra_sumo import cli
from astra_sumo.core import twin_calibrators
from astra_sumo.core.twin_calibrators import write_calibrators
from astra_sumo.core.twin_loading import limit_shared_turns, paced_demand, restore_alternatives, signal_lanes

CAR = {"length": 4.5, "minGap": 2.3, "sigma": 0.438}


def _plan(rate=1200):
    return ET.fromstring(
        f'<additional><calibrator edge="a"><flow vehsPerHour="{rate}"/></calibrator>'
        '<routeDistribution id="onward_a"><route edges="a b c" probability="9"/>'
        '<route edges="a b c d" probability="1"/></routeDistribution></additional>'
    )


def test_restore_long_fitted_bypasses_preserves_mass_and_excludes_reversals_and_shortcuts():
    root = _plan()
    lengths = dict.fromkeys("abcdexyz", 100)
    lengths["x"] = 400
    onward = {"a": Counter({tuple("abx"): 2, tuple("ax"): 1, tuple("abcy"): 90,
                            tuple("ae"): 7, tuple("abxz"): 14, tuple("axba"): 8})}
    result = restore_alternatives(root, onward, lengths, {("b", "c"): {"1"}}, {("x", "z")}, 60)
    assert result[0]["routes_added"] == 2 and result[0]["bypass_share_before_screen"] == pytest.approx(.4)
    weights = {r.attrib["edges"]: float(r.attrib["probability"]) for r in root.iter("route")}
    assert weights == pytest.approx({"a b c": 5.4, "a b c d": .6, "a b x": 8/3, "a x": 4/3})


@pytest.mark.parametrize("reason", ["low_peak", "no_option", "several_lanes", "past_count", "far", "already_split"])
def test_no_diversion_without_a_forced_busy_lane_and_a_usable_alternative(reason):
    root = _plan(900 if reason == "low_peak" else 1400)
    if reason == "already_split":
        root.find("routeDistribution/route").set("edges", "a b y")
    if reason == "past_count":
        ET.SubElement(root, "calibrator", edge="b")
    links = {("b", "c"): {"1", "2"} if reason == "several_lanes" else {"1"}}
    old = ET.tostring(root)
    lengths = {"a": 100, "b": 420 if reason == "far" else 150, "x": 410}
    onward = {} if reason == "no_option" else {"a": Counter({("a", "x"): 1})}
    assert not restore_alternatives(root, onward, lengths, links, set(), 60)
    assert ET.tostring(root) == old


def _fork():
    return ET.fromstring(
        '<additional><calibrator edge="s"/><calibrator edge="a"/>'
        '<routeDistribution id="onward_s"><route edges="s a b x" probability="30"/>'
        '<route edges="s a b y" probability="15"/><route edges="s a b y z" probability="45"/>'
        '<route edges="s d" probability="10"/></routeDistribution>'
        '<routeDistribution id="onward_a"><route edges="a b x" probability="1"/>'
        '<route edges="a b y" probability="9"/></routeDistribution></additional>'
    )


def test_cap_conditions_on_the_whole_prefix_and_preserves_earlier_splits():
    root = _fork()
    lengths = {"s": 800, "a": 30, "b": 20, "y": 45}
    signals = {("s", "a"): {"0"}, ("b", "x"): {"0"}, ("b", "y"): {"0", "1", "2"}}
    result = limit_shared_turns(root, lengths, signals)
    assert len(result) == 1 and result[0]["origin"] == "s"
    assert [float(r.attrib["probability"]) for r in root.iter("route")] == pytest.approx([15, 18.75, 56.25, 10, 1, 9])


@pytest.mark.parametrize("reason", ["no_upstream_signal", "disjoint", "long"])
def test_no_cap_outside_short_signalled_links(reason):
    root = _fork()
    lengths = {"s": 800, "a": 30, "b": 21 if reason == "long" else 20, "y": 45}
    signals = {("b", "x"): {"3" if reason == "disjoint" else "0"}, ("b", "y"): {"0", "1", "2"}}
    if reason != "no_upstream_signal":
        signals["s", "a"] = {"0"}
    assert not limit_shared_turns(root, lengths, signals)


def test_lanes_ignore_cycle_track_and_unsignalled_connections(tmp_path):
    net = tmp_path / "net.xml"
    net.write_text('<net><edge id="a"><lane index="0"/><lane index="1" allow="bicycle"/></edge>'
                   '<edge id="b"><lane index="0" disallow="passenger"/><lane index="1"/></edge>'
                   '<connection from="a" to="b" fromLane="0" toLane="0" tl="j"/>'
                   '<connection from="a" to="b" fromLane="1" toLane="1" tl="j"/>'
                   '<connection from="a" to="b" fromLane="0" toLane="1" tl="j"/>'
                   '<connection from="b" to="a" fromLane="1" toLane="0"/></net>')
    assert signal_lanes(net) == {("a", "b"): {"0"}}


def test_pacing_keeps_targets_type_routes_and_missing_intervals(tmp_path):
    net = tmp_path / "net.xml"
    net.write_text('<net>' + ''.join(f'<edge id="{e}" from="x"><lane index="0" length="40"/></edge>'
                                      for e in 'abcde') + '</net>')
    plan, output = tmp_path / "plan.xml", tmp_path / "scheduled.xml"
    constraints = {(0, 900, "a"): 100, (1800, 2700, "a"): 0, (0, 900, "b"): 70,
                   (0, 900, "d"): 151, (0, 900, "e"): 10}
    result = write_calibrators(driven=[tuple("abc"), tuple("bc"), tuple("dc"), tuple("ec")],
                               constraints=constraints, output_file=plan, net_file=net,
                               vehicle_type=CAR, passage_policy="paced")
    assert result["passage_plan"]["policy"] == "paced"
    old = plan.read_bytes()
    report = paced_demand(plan, output)
    assert plan.read_bytes() == old
    assert {r["edge"] for r in report["origins"]} == {"a", "e"}
    assert report["scheduled"] == 93
    vehicles = ET.parse(output).getroot()
    assert len({v.get("id") for v in vehicles}) == 93
    deps = [int(v.get("depart")) for v in vehicles]
    assert deps == sorted(deps) and 0 <= deps[0] < deps[-1] < .85 * 900
    assert all(v.get("type") == "evidence_car" and v.get("departPos") == "4.4" for v in vehicles)
    assert Counter(v.get("route") for v in vehicles) == {"onward_a": 85, "onward_e": 8}
    assert len(ET.parse(plan).findall("calibrator/flow")) == len(constraints)


@pytest.mark.skipif(not shutil.which("sumo") or not shutil.which("netconvert"), reason="requires SUMO")
def test_cli_scheduled_cars_count_toward_target_once(tmp_path, monkeypatch):
    nodes, edges, net = [tmp_path / name for name in ("n.nod.xml", "e.edg.xml", "test.net.xml")]
    nodes.write_text("<nodes>" + "".join(f'<node id="{i}" x="{600*i}" y="0"/>' for i in range(5)) + "</nodes>")
    edges.write_text("<edges>" + "".join(f'<edge id="e{i}" from="{i}" to="{i+1}"/>' for i in range(4)) + "</edges>")
    subprocess.run(["netconvert", "-n", str(nodes), "-e", str(edges), "-o", str(net)], check=True)
    table, counts, evidence = [tmp_path / name for name in ("table.csv", "counts.csv", "evidence.json")]
    table.write_text("detector_id,edge_id,pos\nfit,e0,0.10\nfield,e1,100\n")
    counts.write_text("detector_id,begin,end,count\nfit,0,900,60\nfield,0,900,4321\n")
    evidence.write_text(json.dumps({"schema": "astra.vehicle-type/v1", "status": "measured", "vtype": CAR}))
    request, out = tmp_path / "request.json", tmp_path / "out"
    request.write_text(json.dumps({"net_file": str(net), "detectors_csv": str(table), "counts_csv": str(counts),
                                   "output_dir": str(out), "seed": 1, "fit_method": "calibrators",
                                   "supply": {"passage_policy": "paced", "vehicle_type_file": str(evidence)},
                                   "holdout_detectors": ["field"]}))
    monkeypatch.setattr(twin_calibrators, "RANDOM_TRIPS", 200)
    assert cli.main(["twin", "build", str(request)]) == 0
    m = json.loads((out / "twin.manifest.json").read_text())
    assert m["status"] == "measured" and m["inputs_unchanged"]
    run = m["stages"]["run"]
    assert run["pacing"]["departed"] == run["pacing"]["scheduled"] == 51
    assert run["calibrators"]["inserted"] == 9
    assert run["vehicles"]["inserted"] == run["calibrators"]["passed"] == 60
    assert run["calibrators"]["started_at_stations"] == 60 and run["calibrators"]["started_at_stations_share"] == 1
    assert any("started_at_stations_share" in warning for warning in m["warnings"])
    cards = m["stages"]["comparison"]["scorecards"]
    assert cards["fit"]["per_interval"]["MAE"] == 0
    assert cards["holdout"]["per_interval"]["observed_total"] == 4321
    assert 0 < cards["holdout"]["per_interval"]["simulated_total"] <= 60
