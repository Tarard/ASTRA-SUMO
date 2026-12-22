"""Time-dependent fitting of vehicles to counts, the twin metrics and the run-time signal programs."""
from __future__ import annotations

import math
import shutil
from pathlib import Path

import pytest

from astra_sumo.core import twin_calibration as tc
from astra_sumo.core.twin_metrics import aggregate, count_metrics, poisson_mean_absolute_deviation, scorecard
from astra_sumo.core.twin_supply import actuated_programs, arm_programs, served_programs

# A chain a -> b -> c of 1000 m edges driven at 10 m/s: 100 s per edge. Detectors halfway along a and c.
LENGTHS = {"a": 1000.0, "b": 1000.0, "c": 1000.0, "d": 1000.0}
TRAVEL = {edge_id: 100.0 for edge_id in LENGTHS}
POSITIONS = {"a": 500.0, "c": 500.0}
WINDOW = tc.Window(begin=0, interval=300, bins=4, lead_s=300)


def test_crossing_offsets_follow_the_route_and_the_detector_position() -> None:
    assert tc.crossing_offsets(("a", "b", "c"), POSITIONS, TRAVEL, LENGTHS) == (("a", 50.0), ("c", 250.0))
    model = tc.build_route_model([("through", ("a", "b", "c")), ("none", ("b", "d"))], POSITIONS, TRAVEL, LENGTHS)
    assert model.route_ids == ("through",)  # a route without a counted edge cannot be fitted to a count


def test_vehicles_meet_every_count_at_the_travel_time_of_each_crossing() -> None:
    # Only one route: every vehicle crosses a, then c 200 s later, so a vehicle counted at a in one interval is
    # counted at c in the next. A fit that ignores travel times would put them into the same interval.
    model = tc.build_route_model([("through", ("a", "b", "c"))], POSITIONS, TRAVEL, LENGTHS)
    targets = {("a", 0): 4, ("c", 1): 4, ("a", 2): 2, ("c", 3): 2}
    vehicles = tc.sample_demand(model, targets, WINDOW, seed=3, margin_s=0.0)
    predicted = tc.predicted_counts(vehicles, model, WINDOW, POSITIONS, TRAVEL, LENGTHS)
    assert predicted == targets and len(vehicles) == 6
    assert all(-WINDOW.lead_s <= vehicle.depart < WINDOW.end for vehicle in vehicles)


def test_sampling_stops_when_no_route_has_room_and_follows_the_weights() -> None:
    routes = [("long", ("a", "b", "c")), ("short", ("c", "d"))]
    model = tc.build_route_model(routes, POSITIONS, TRAVEL, LENGTHS)
    targets = {("c", 1): 20}
    only_short = tc.sample_demand(model, targets, WINDOW, weights=[0.0, 1.0], seed=1)
    assert {vehicle.route_id for vehicle in only_short} == {"short"} and len(only_short) == 20
    # A counted edge without a count in the window constrains nothing and cannot carry a vehicle on its own.
    assert tc.sample_demand(model, {("a", 0): 0}, WINDOW, seed=1) == []
    with pytest.raises(ValueError, match="one finite non-negative"):
        tc.sample_demand(model, targets, WINDOW, weights=[1.0])


def test_retiming_moves_vehicles_to_their_measured_crossings_and_refills_the_room() -> None:
    model = tc.build_route_model([("through", ("a", "b", "c"))], POSITIONS, TRAVEL, LENGTHS)
    targets = {("a", 1): 2, ("c", 1): 2}
    # Measured in a run: both vehicles took 400 s instead of 200 s from a to c, so c counted them in interval 2.
    vehicles = [tc.Vehicle("v0", "through", 260.0, {"a": 50.0, "c": 450.0}),
                tc.Vehicle("v1", "through", 270.0, {"a": 50.0, "c": 450.0})]
    retimed, stats = tc.retime_demand(vehicles, model, targets, WINDOW, seed=2, margin_s=0.0)
    # At that travel time no departure puts both crossings into interval 1: both are dropped and two new
    # vehicles at the model's travel time fill the room.
    assert (stats["dropped"], stats["added"], stats["room_left"]) == (2, 2, 0)
    assert all(vehicle.vehicle_id.startswith("r") for vehicle in retimed)
    # Vehicles that fit only need a move: the crossings of a 50 s late vehicle are pulled back into interval 1.
    late = [tc.Vehicle("v0", "through", 360.0, {"a": 50.0, "c": 250.0})]
    moved, stats = tc.retime_demand(late, model, {("a", 1): 1, ("c", 2): 1}, WINDOW, seed=2, margin_s=0.0)
    assert (stats["moved"], stats["dropped"]) == (0, 0) and moved[0].depart == 360.0
    shifted, stats = tc.retime_demand(late, model, {("a", 1): 1, ("c", 1): 1}, WINDOW, seed=2, margin_s=0.0)
    assert stats["moved"] == 1 and shifted[0].vehicle_id == "v0"
    assert 300.0 <= shifted[0].depart + 50.0 and shifted[0].depart + 250.0 < 600.0 and shifted[0].depart < 360.0


def test_measured_offsets_replace_the_model_only_where_a_crossing_was_seen() -> None:
    model = tc.build_route_model([("through", ("a", "b", "c"))], POSITIONS, TRAVEL, LENGTHS)
    vehicles = [tc.Vehicle("v0", "through", 10.0, model.offsets(0)), tc.Vehicle("v1", "through", 20.0, model.offsets(0))]
    measured = tc.update_offsets(vehicles, {"v0": {"a": 1000.0 + 80.0, "c": 1000.0 + 400.0}}, model, shift_s=1000.0)
    assert measured == 1
    assert vehicles[0].offsets == {"a": 70.0, "c": 390.0} and vehicles[1].offsets == {"a": 50.0, "c": 250.0}


def test_route_weights_prefer_large_end_edges_and_short_routes() -> None:
    routes = [("big", ("a", "b")), ("small", ("c", "d")), ("long", ("a", "b", "c", "d"))]
    model = tc.build_route_model(routes, {"a": 1.0, "c": 1.0}, TRAVEL, LENGTHS)
    weights = tc.route_weights(model, lengths=LENGTHS, capacity={"a": 4.0, "b": 4.0, "c": 1.0, "d": 1.0},
                               length_scale_m=1000.0, capacity_power=1.0)
    assert weights[0] > weights[1] > 0 and weights[2] < weights[0]
    assert list(tc.route_weights(model, lengths=LENGTHS, capacity={}, length_scale_m=None, capacity_power=0.0)) \
        == [1.0, 1.0, 1.0]


def test_count_metrics_cover_error_bias_geh_theil_and_the_noise_floor() -> None:
    pairs = [("d1", 0, 10.0, 12.0), ("d1", 900, 20.0, 18.0), ("d2", 0, 30.0, 33.0), ("d2", 900, 40.0, 40.0)]
    metrics = count_metrics(pairs, interval_s=900)
    assert (metrics["bins"], metrics["MAE"], metrics["max_abs_error"]) == (4, 1.75, 3)
    assert metrics["WAPE"] == pytest.approx(7 / 100) and metrics["bias"] == pytest.approx(0.75)
    assert metrics["bias_percent"] == pytest.approx(3.0)
    # GEH belongs to counted hours: a quarter hour has none, the same pairs as hours do.
    assert not any(key.startswith("GEH") for key in metrics)
    hours = count_metrics(pairs, interval_s=3600)
    assert hours["GEH_median"] > 0 and hours["GEH_lt5_percent"] == 100.0 and hours["GEH_basis"] == "hourly_flow"
    assert metrics["U_M"] + metrics["U_S"] + metrics["U_C"] == pytest.approx(1.0)
    assert poisson_mean_absolute_deviation(1.0) == pytest.approx(2 * math.exp(-1))
    assert count_metrics(pairs[:1], interval_s=900)["noise_floor_MAE"] == pytest.approx(
        poisson_mean_absolute_deviation(10.0))
    assert count_metrics([], interval_s=900) == {"bins": 0}


def test_aggregation_never_reads_an_unknown_interval_as_zero() -> None:
    pairs = [("d1", second, 1.0, 1.0) for second in range(0, 7200, 900)]
    pairs += [("d2", second, 2.0, 3.0) for second in range(0, 7200, 900) if second != 900]  # one unknown interval
    hourly = aggregate(pairs, begin=0, width_s=3600)
    assert ("d1", 0, 4.0, 4.0) in hourly and ("d2", 3600, 8.0, 12.0) in hourly
    assert not any(row[0] == "d2" and row[1] == 0 for row in hourly)
    card = scorecard(pairs, begin=0, end=7200, interval_s=900)
    assert set(card) == {"per_interval", "per_hour", "per_window", "per_detector"}
    assert card["per_hour"]["bins"] == 3 and card["per_detector"]["d2"]["bins"] == 7


def test_actuated_programs_keep_the_phases_and_let_greens_vary(tmp_path: Path) -> None:
    net = tmp_path / "n.net.xml"
    net.write_text('<net><edge id="e"/><tlLogic id="j" type="static" programID="0" offset="0">'
                   '<phase duration="31" state="GGrr"/><phase duration="4" state="yyrr"/>'
                   '<phase duration="31" state="rrGG"/><phase duration="4" state="rryy"/></tlLogic>'
                   '<tlLogic id="k" type="actuated" programID="0" offset="0"><phase duration="20" state="G" minDur="5" '
                   'maxDur="40"/></tlLogic></net>', encoding="utf-8")
    before = net.read_bytes()
    result = actuated_programs(net, tmp_path / "programs.add.xml")
    assert (result["programs"], result["made_actuated"], result["copied"]) == (2, 1, 1)
    import xml.etree.ElementTree as ET

    root = ET.parse(tmp_path / "programs.add.xml").getroot()
    first = root.find("tlLogic[@id='j']")
    assert first.get("type") == "actuated" and [phase.get("state") for phase in first] == ["GGrr", "yyrr", "rrGG", "rryy"]
    assert [(phase.get("minDur"), phase.get("maxDur")) for phase in first] == [("5", "60"), (None, None), ("5", "60"),
                                                                                (None, None)]
    assert root.find("tlLogic[@id='k']/phase").get("maxDur") == "40" and net.read_bytes() == before


@pytest.mark.skipif(not shutil.which("netconvert"), reason="SUMO required")
def test_webster_programs_give_the_busy_approach_the_longer_green(tmp_path: Path) -> None:
    import subprocess
    import xml.etree.ElementTree as ET

    from astra_sumo.core.twin_supply import webster_programs

    nodes = {"c": (0, 0), "w": (-300, 0), "e": (300, 0), "n": (0, 300), "s": (0, -300)}
    (tmp_path / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{x}" y="{y}" type="{"traffic_light" if name == "c" else "priority"}"/>'
        for name, (x, y) in nodes.items()) + "</nodes>", encoding="utf-8")
    (tmp_path / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}{b}" from="{a}" to="{b}" numLanes="1" speed="13.9"/>'
        for a, b in (("w", "c"), ("c", "e"), ("n", "c"), ("c", "s"))) + "</edges>", encoding="utf-8")
    net = tmp_path / "x.net.xml"
    subprocess.run(["netconvert", "-n", str(tmp_path / "n.nod.xml"), "-e", str(tmp_path / "e.edg.xml"),
                    "--no-turnarounds", "-o", str(net)], check=True, capture_output=True)
    routes = tmp_path / "r.rou.xml"
    vehicles = [("wc ce", 3600 * index / 600) for index in range(600)] + [("nc cs", 3600 * index / 150)
                                                                         for index in range(150)]
    routes.write_text("<routes>" + "".join(
        f'<vehicle id="v{number}" depart="{depart:.1f}"><route edges="{edges}"/></vehicle>'
        for number, (edges, depart) in enumerate(sorted(vehicles, key=lambda item: item[1]))) + "</routes>",
        encoding="utf-8")
    result = webster_programs(net, routes, tmp_path / "w.add.xml", begin_s=0, end_s=3600)
    assert result["retimed"] == 1 and result["oversaturated_programs"] == 0
    phases = ET.parse(tmp_path / "w.add.xml").getroot().find("tlLogic").findall("phase")
    greens = {phase.get("state"): float(phase.get("duration")) for phase in phases
              if "G" in phase.get("state") and "y" not in phase.get("state")}
    link_of = {}
    import sumolib

    for incoming, _outgoing, index in sumolib.net.readNet(str(net)).getTLS("c").getConnections():
        link_of[incoming.getEdge().getID()] = index
    west = max(duration for state, duration in greens.items() if state[link_of["wc"]] == "G")
    north = max(duration for state, duration in greens.items() if state[link_of["nc"]] == "G")
    assert west > 2 * north  # 600 against 150 vehicles per hour


def test_a_network_without_signals_keeps_its_programs(tmp_path: Path) -> None:
    net = tmp_path / "plain.net.xml"
    net.write_text('<net><edge id="e"/></net>', encoding="utf-8")
    assert actuated_programs(net, tmp_path / "a.add.xml")["file"] is None and not (tmp_path / "a.add.xml").exists()


@pytest.mark.skipif(not shutil.which("netconvert"), reason="SUMO required")
def test_an_arm_that_arrives_as_two_edges_shares_the_green_of_the_arm_it_faces(tmp_path: Path) -> None:
    import subprocess
    import xml.etree.ElementTree as ET

    (tmp_path / "n.nod.xml").write_text(
        '<nodes><node id="c" x="0" y="0" type="traffic_light"/><node id="w1" x="-200" y="4"/>'
        '<node id="w2" x="-200" y="-6"/><node id="e" x="200" y="0"/><node id="n" x="0" y="200"/>'
        '<node id="s" x="0" y="-200"/></nodes>', encoding="utf-8")
    edges = [("w1_c", "w1", "c", 2), ("w2_c", "w2", "c", 1), ("c_w", "c", "w1", 2), ("e_c", "e", "c", 2),
             ("c_e", "c", "e", 2), ("n_c", "n", "c", 1), ("c_n", "c", "n", 1), ("s_c", "s", "c", 1), ("c_s", "c", "s", 1)]
    (tmp_path / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{name}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.9"/>' for name, a, b, lanes in edges)
        + "</edges>", encoding="utf-8")
    net = tmp_path / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(tmp_path / "n.nod.xml"), "--edge-files", str(tmp_path / "e.edg.xml"),
                    "--no-turnarounds", "--output-file", str(net)], check=True, capture_output=True)
    before = net.read_bytes()
    original = [phase.get("state") for phase in ET.parse(net).getroot().find("tlLogic")]
    # netconvert pairs single edges: the second western edge is left with a green group of its own.
    assert sum("y" not in state for state in original) == 3

    report = arm_programs(net, tmp_path / "arms.add.xml")
    assert net.read_bytes() == before and report["programs"] == 1
    assert (report["changed"][0]["green_groups_before"], report["changed"][0]["green_groups_after"]) == (3, 2)
    phases = [phase.get("state") for phase in ET.parse(tmp_path / "arms.add.xml").getroot().find("tlLogic")]
    greens = [state for state in phases if "y" not in state]
    assert len(greens) == 2 and len(phases) == 4  # every green keeps its yellow
    # The two groups are the east-west arms and the north-south arms: no signal is green in both.
    assert not any(a in "Gg" and b in "Gg" for a, b in zip(*greens))
    # Every signal that was green somewhere is still green somewhere.
    assert all(any(state[index] in "Gg" for state in greens) for index in range(len(original[0]))
               if any(state[index] in "Gg" for state in original))

    # A junction whose arms already share their greens is left alone and nothing is written.
    plain = tmp_path / "plain.net.xml"
    (tmp_path / "p.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{name}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.9"/>' for name, a, b, lanes in edges
        if name != "w2_c") + "</edges>", encoding="utf-8")
    subprocess.run(["netconvert", "--node-files", str(tmp_path / "n.nod.xml"), "--edge-files", str(tmp_path / "p.edg.xml"),
                    "--no-turnarounds", "--output-file", str(plain)], check=True, capture_output=True)
    assert arm_programs(plain, tmp_path / "none.add.xml") == {"programs": 0, "file": None, "changed": []}
    assert not (tmp_path / "none.add.xml").exists()


def test_phases_that_serve_only_links_the_network_lacks_are_left_out(tmp_path: Path) -> None:
    import xml.etree.ElementTree as ET

    # Signal indices 0-1 are the car approach, 2 a crossing; 3-4 belonged to a bus lane the layer cut removed.
    net = tmp_path / "net.net.xml"
    net.write_text(
        '<net><tlLogic id="j" type="actuated" programID="0" offset="0">'
        '<phase duration="30" state="GGrrr" minDur="5" maxDur="50"/><phase duration="3" state="yyrrr"/>'
        '<phase duration="2" state="rrrrr"/>'
        '<phase duration="20" state="rrrGG" minDur="5" maxDur="50"/><phase duration="3" state="rrryy"/>'
        '<phase duration="10" state="rrGrr"/><phase duration="2" state="rrrrr"/>'
        # the cut shortened the states of a tram phase: what is left is a long phase that is red everywhere
        '<phase duration="15" state="rrrrr"/><phase duration="3" state="rrrrr"/></tlLogic>'
        '<tlLogic id="k" type="static" programID="0" offset="0"><phase duration="40" state="Gr"/>'
        '<phase duration="40" state="rG"/></tlLogic>'
        '<connection from="a" to="b" fromLane="0" toLane="0" tl="j" linkIndex="0" dir="s" state="O"/>'
        '<connection from="a" to="c" fromLane="0" toLane="0" tl="j" linkIndex="1" dir="r" state="O"/>'
        '<connection from=":j_w0" to=":j_c0" fromLane="0" toLane="0" tl="j" linkIndex="2" dir="s" state="M"/>'
        '<connection from="a" to="b" fromLane="0" toLane="0" tl="k" linkIndex="0" dir="s" state="O"/>'
        '<connection from="d" to="b" fromLane="0" toLane="0" tl="k" linkIndex="1" dir="s" state="O"/></net>',
        encoding="utf-8")
    before = net.read_bytes()
    report = served_programs(net, tmp_path / "served.add.xml", mode="skip")
    assert net.read_bytes() == before and report["programs_without_unserved_phases"] == 1
    assert report["unserved_phases"] == [{"tls_id": "j", "phases_before": 9, "phases_after": 5,
                                          "cycle_before_s": 88.0, "cycle_after_s": 47.0}]
    logics = ET.parse(tmp_path / "served.add.xml").getroot().findall("tlLogic")
    # Only the changed program is written; the bus green and its yellow are gone, both clearances stay.
    assert [logic.get("id") for logic in logics] == ["j"]
    assert [phase.get("state") for phase in logics[0]] == ["GGrrr", "yyrrr", "rrrrr", "rrGrr", "rrrrr"]
    assert logics[0].find("phase").get("maxDur") == "50" and logics[0].get("type") == "actuated"

    # Shortened instead: the bus green and the tram remainder last 5 s, their yellow and clearance stay.
    short = served_programs(net, tmp_path / "short.add.xml")
    phases = [(phase.get("duration"), phase.get("state"), phase.get("maxDur"))
              for phase in ET.parse(tmp_path / "short.add.xml").getroot().find("tlLogic")]
    assert phases == [("30", "GGrrr", "50"), ("3", "yyrrr", None), ("2", "rrrrr", None), ("5", "rrrGG", None),
                      ("3", "rrryy", None), ("10", "rrGrr", None), ("2", "rrrrr", None), ("5", "rrrrr", None),
                      ("3", "rrrrr", None)]
    assert short["unserved_phases"][0]["cycle_after_s"] == 63.0

    # Programs given for the run replace the network's and are all written, so the run loads one file.
    given = tmp_path / "given.add.xml"
    given.write_text('<additional><tlLogic id="k" type="static" programID="mine" offset="0">'
                     '<phase duration="60" state="Gr"/><phase duration="20" state="rG"/></tlLogic></additional>',
                     encoding="utf-8")
    both = served_programs(net, tmp_path / "both.add.xml", programs_file=given, mode="skip")
    written = {logic.get("id"): [phase.get("duration") for phase in logic]
               for logic in ET.parse(tmp_path / "both.add.xml").getroot().findall("tlLogic")}
    assert written == {"j": ["30", "3", "2", "10", "2"], "k": ["60", "20"]} and both["programs_without_unserved_phases"] == 1
    # Nothing to leave out and nothing given: no file.
    clean = tmp_path / "clean.net.xml"
    clean.write_text(net.read_text(encoding="utf-8").replace('state="rrrGG" minDur="5" maxDur="50"', 'state="rrGrr"')
                     .replace('state="rrryy"', 'state="rryrr"').replace('<phase duration="15" state="rrrrr"/><phase duration="3" state="rrrrr"/>', ""),
                     encoding="utf-8")
    assert served_programs(clean, tmp_path / "none.add.xml")["file"] is None and not (tmp_path / "none.add.xml").exists()


def test_the_two_geh_figures_of_a_twin_say_what_they_are_computed_on() -> None:
    from astra_sumo.core.detector_demand import summarize_comparison

    # Four quarter hours of 60 counted against 40: GEH 2.8 on each count, 5.7 on the hour.
    raw = summarize_comparison([{"expected_total": 60, "measured_nVehEntered": 40}] * 4)
    card = scorecard([("d", 900 * number, 60.0, 40.0) for number in range(8)], begin=0, end=7200, interval_s=900)

    assert (raw["GEH_basis"], raw["GEH_lt5_percent"]) == ("interval_count", 100.0)
    assert (card["per_hour"]["GEH_basis"], card["per_hour"]["GEH_lt5_percent"]) == ("hourly_flow", 0.0)
    assert "GEH_lt5_percent" not in card["per_interval"]
    assert summarize_comparison([])["GEH_basis"] == "interval_count"
