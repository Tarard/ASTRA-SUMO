"""Property tests of signal programs seen by the twin: capacity, long cycles, actuated copies and test signal plans.

Each test names the commit whose fix or rule it generalises.
"""
from __future__ import annotations

import math
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from astra_sumo.core.detector_twin import LONG_CYCLE_S, long_signal_cycles
from astra_sumo.core.twin_capacity import SATURATION_FLOW_PER_LANE_H, green_shares, signal_capacity_check
from astra_sumo.core.twin_supply import actuated_programs, turn_flows

LINKS = 4
state_st = st.text(alphabet="GgryR", min_size=LINKS, max_size=LINKS)
durations_st = st.integers(1, 90).map(float)


@st.composite
def phase_lists(draw, min_size=1):
    phases = []
    for state in draw(st.lists(state_st, min_size=min_size, max_size=6)):
        duration = draw(durations_st)
        low = draw(st.integers(1, int(duration))) if draw(st.booleans()) else duration
        high = duration + draw(st.integers(0, 60)) if low != duration or draw(st.booleans()) else duration
        phases.append({"state": state, "duration": duration, "min": float(low), "max": float(high)})
    return phases


def _net_with_programs(folder: Path, programs: dict[str, list[dict]], kind: str = "static") -> Path:
    root = ET.Element("net")
    ET.SubElement(root, "edge", id="a")
    for tls_id, phases in programs.items():
        logic = ET.SubElement(root, "tlLogic", id=tls_id, type=kind, programID="0", offset="0")
        for phase in phases:
            attributes = {"duration": f"{phase['duration']:g}", "state": phase["state"]}
            if phase["min"] != phase["duration"] or phase["max"] != phase["duration"]:
                attributes.update(minDur=f"{phase['min']:g}", maxDur=f"{phase['max']:g}")
            ET.SubElement(logic, "phase", attributes)
    path = folder / "net.net.xml"
    ET.ElementTree(root).write(path)
    return path


# --- counted flow against signal capacity (twin_capacity) --------------------------------------------------------

@given(phase_lists(), st.sets(st.integers(0, LINKS - 1), min_size=1))
def test_green_share_is_the_green_time_over_the_cycle_and_an_actuated_one_is_never_smaller(phases, links) -> None:
    """da6f4ae5: the green share of a set of links is the time of the phases in which one of them is green over the
    cycle; the largest share an actuated program allows (own greens at maxDur, the rest at minDur) lies in [0, 1], is
    never below the share as written, and equals it for a fixed-time program."""
    written, largest = green_shares(phases, links)
    green = [phase for phase in phases if any(phase["state"][index] in "Gg" for index in links)]
    assert written == pytest.approx(sum(phase["duration"] for phase in green) / sum(phase["duration"] for phase in phases))
    assert 0.0 <= written <= 1.0 + 1e-12 and 0.0 <= largest <= 1.0 + 1e-12
    assert largest >= written - 1e-12
    fixed = [{**phase, "min": phase["duration"], "max": phase["duration"]} for phase in phases]
    assert green_shares(fixed, links)[1] == pytest.approx(green_shares(fixed, links)[0])


@given(phase_lists(), st.sets(st.integers(0, LINKS - 1), min_size=1), st.integers(0, 5), st.integers(1, 60),
       st.sets(st.integers(0, LINKS - 1)))
def test_green_share_grows_with_the_green_and_with_the_links_counted(phases, links, which, extra, more) -> None:
    """da6f4ae5: lengthening a phase in which the links are green never lowers their share, lengthening another
    phase never raises it, and counting more links of the approach never lowers it."""
    written, largest = green_shares(phases, links)
    index = which % len(phases)
    longer = [dict(phase) for phase in phases]
    for key in ("duration", "min", "max"):
        longer[index][key] += extra
    again = green_shares(longer, links)
    if any(phases[index]["state"][link] in "Gg" for link in links):
        assert again[0] >= written - 1e-12 and again[1] >= largest - 1e-12
    else:
        assert again[0] <= written + 1e-12 and again[1] <= largest + 1e-12
    wider = green_shares(phases, links | more)
    assert wider[0] >= written - 1e-12


class _Connection:
    def __init__(self, index: int) -> None:
        self.index = index

    def getTLSID(self) -> str:
        return "tls"

    def getTLLinkIndex(self) -> int:
        return self.index


class _Lane:
    def __init__(self, edge_id: str, number: int, links: list[int], passenger: bool) -> None:
        self.name, self.links, self.passenger = f"{edge_id}_{number}", links, passenger

    def allows(self, _vehicle_class: str) -> bool:
        return self.passenger

    def getID(self) -> str:
        return self.name

    def getOutgoing(self) -> list[_Connection]:
        return [_Connection(index) for index in self.links]


class _Edge:
    def __init__(self, edge_id: str, lanes: list[_Lane], following: list["_Edge"]) -> None:
        self.edge_id, self.lanes, self.following = edge_id, lanes, following

    def getID(self) -> str:
        return self.edge_id

    def getLanes(self) -> list[_Lane]:
        return self.lanes

    def getOutgoing(self) -> list["_Edge"]:
        return self.following

    def allows(self, _vehicle_class: str) -> bool:
        return True

    def getLaneNumber(self) -> int:
        return len(self.lanes)

    def getSpeed(self) -> float:
        return 13.9


class _Net:
    def __init__(self, edges: list[_Edge]) -> None:
        self.edges = {edge.getID(): edge for edge in edges}

    def getEdges(self, withInternal: bool = False) -> list[_Edge]:
        del withInternal
        return list(self.edges.values())

    def getEdge(self, edge_id: str) -> _Edge:
        return self.edges[edge_id]


@pytest.mark.xfail(strict=True, reason=(
    'one always-green lane with a peak flow of 1 veh/h: ratio 0.0 is read as missing and '
    'counted above capacity'
))
@settings(max_examples=50)
@given(phase_lists(), st.lists(st.tuples(st.lists(st.integers(0, LINKS - 1), min_size=1, max_size=2, unique=True),
                                         st.booleans()), min_size=1, max_size=3),
       st.integers(0, 3), st.integers(1, 4000))
def test_capacity_is_lanes_times_saturation_flow_times_green_share(phases, lanes, upstream, flow) -> None:
    """da6f4ae5: the capacity of the next signalised approach downstream of a detector is the sum over its passenger
    lanes of 1800 vehicles an hour times the lane's green share, as written and at most; the ratio is the counted
    peak over it, and a detector without a flow or without a signal downstream is not reported."""
    signal = _Edge("signal", [_Lane("signal", number, links, passenger) for number, (links, passenger) in enumerate(lanes)], [])
    chain = [signal]
    for number in range(upstream):
        chain.append(_Edge(f"up{number}", [_Lane(f"up{number}", 0, [], True)], [chain[-1]]))
    net = _Net([*chain, _Edge("apart", [_Lane("apart", 0, [], True)], [])])
    shares = [green_shares(phases, set(links)) for links, passenger in lanes if passenger]
    with tempfile.TemporaryDirectory() as folder:
        net_file = _net_with_programs(Path(folder), {"tls": phases})
        result = signal_capacity_check(net, net_file, {"d": float(flow), "lonely": float(flow), "silent": 0.0},
                                       {"d": chain[-1].getID(), "lonely": "apart", "silent": "signal"})
    assert result["saturation_flow_per_lane_h"] == SATURATION_FLOW_PER_LANE_H == 1800.0
    if not shares:
        assert result["status"] == "no_effect" and result["approaches"] == []
        return
    assert result["status"] == "measured" and [row["detector_id"] for row in result["approaches"]] == ["d"]
    row = result["approaches"][0]
    written, largest = (sum(1800.0 * share[side] for share in shares) for side in (0, 1))
    assert row["signal_edge"] == "signal" and row["signalised_lanes"] == len(shares)
    assert row["capacity_as_written_per_hour"] == round(written) and row["capacity_at_most_per_hour"] == round(largest)
    assert row["capacity_at_most_per_hour"] >= row["capacity_as_written_per_hour"] - 1
    assert row["ratio_as_written"] == (round(flow / written, 2) if written else None)
    assert row["ratio_at_most"] == (round(flow / largest, 2) if largest else None)
    # A flow far below capacity has a ratio that rounds to 0.0: that is a small ratio, not a missing one.
    assert result["above_capacity_at_most"] == int(row["ratio_at_most"] is None or row["ratio_at_most"] > 1.0)
    assert result["above_capacity_as_written"] == int(row["ratio_as_written"] is None or row["ratio_as_written"] > 1.0)


# --- long signal cycles (detector_twin) ------------------------------------------------------------------------------

@settings(max_examples=60)
@given(st.dictionaries(st.sampled_from(["t1", "t2", "t3", "t4"]), phase_lists(), max_size=4),
       st.floats(1, 400, allow_nan=False), st.floats(0, 200, allow_nan=False))
def test_exactly_the_programs_with_a_cycle_above_the_limit_are_reported(programs, limit, more) -> None:
    """18ad2b5a: a signal program is reported as long exactly when the sum of its phase durations exceeds the limit,
    with that cycle, longest first; a higher limit reports a subset; the network file is not changed."""
    with tempfile.TemporaryDirectory() as folder:
        net_file = _net_with_programs(Path(folder), programs)
        before = net_file.read_bytes()
        found = long_signal_cycles(net_file, longer_than_s=limit)
        fewer = long_signal_cycles(net_file, longer_than_s=limit + more)
        default = long_signal_cycles(net_file)
        assert net_file.read_bytes() == before
    cycles = {tls_id: sum(phase["duration"] for phase in phases) for tls_id, phases in programs.items()}
    assert {row["tls_id"]: row["cycle_s"] for row in found} == {tls_id: round(cycle) for tls_id, cycle in cycles.items()
                                                                if cycle > limit}
    assert [row["cycle_s"] for row in found] == sorted((row["cycle_s"] for row in found), reverse=True)
    assert all(row["phases"] == len(programs[row["tls_id"]]) for row in found)
    assert {row["tls_id"] for row in fewer} <= {row["tls_id"] for row in found}
    assert {row["tls_id"] for row in default} == {tls_id for tls_id, cycle in cycles.items() if cycle > LONG_CYCLE_S}


# --- actuated copies and turn flows (twin_supply) --------------------------------------------------------------------

@settings(max_examples=60)
@given(st.dictionaries(st.sampled_from(["t1", "t2", "t3"]), phase_lists(), max_size=3),
       st.sampled_from(["static", "actuated", "delay_based"]), st.integers(1, 20), st.integers(20, 90))
def test_an_actuated_copy_keeps_every_phase_and_only_lets_greens_vary(programs, kind, low, high) -> None:
    """3ccc1b33: the actuated copy has one program per traffic light with the same phases, states and durations; only
    a green phase without yellow of a fixed-time program gets bounds, with minDur <= duration <= maxDur; a program
    that is not fixed-time is copied as it is; the network is not changed and nothing is written without a program."""
    with tempfile.TemporaryDirectory() as folder:
        net_file = _net_with_programs(Path(folder), programs, kind)
        before = net_file.read_bytes()
        result = actuated_programs(net_file, Path(folder) / "programs.add.xml", min_green_s=low, max_green_s=high)
        assert net_file.read_bytes() == before
        if not programs:
            assert result["file"] is None and not (Path(folder) / "programs.add.xml").exists()
            return
        written = ET.parse(result["file"]).getroot()
        source = ET.parse(net_file).getroot()
    assert [logic.get("id") for logic in written] == list(programs) and {logic.tag for logic in written} == {"tlLogic"}
    assert result["programs"] == len(programs) == result["made_actuated"] + result["copied"]
    assert result["made_actuated"] == (len(programs) if kind == "static" else 0)
    for logic, original in zip(written, source.findall("tlLogic")):
        assert logic.get("type") == ("actuated" if kind == "static" else kind)
        assert len(logic.findall("phase")) == len(original.findall("phase"))
        for phase, old in zip(logic.findall("phase"), original.findall("phase")):
            assert phase.get("state") == old.get("state") and phase.get("duration") == old.get("duration")
            state, had = old.get("state"), "minDur" in old.attrib
            green = any(signal in "Gg" for signal in state) and "y" not in state
            if kind == "static" and green and not had:
                assert float(phase.get("minDur")) <= float(phase.get("duration")) <= float(phase.get("maxDur"))
                assert float(phase.get("minDur")) == min(low, float(old.get("duration")))
            elif kind != "actuated" or had or not green:  # the remaining case is the xfail test below
                assert dict(phase.attrib) == dict(old.attrib)


@pytest.mark.xfail(strict=True, reason="an already actuated program with <phase duration='1' state='GGGG'/> (no minDur) "
                                       "is not copied as it is: the copy gets minDur='1' maxDur='60'")
@settings(max_examples=30)
@given(st.lists(st.tuples(st.sampled_from(["GGrr", "rrGG", "yyrr", "rrrr"]), st.integers(1, 60)), min_size=1, max_size=4))
def test_an_already_actuated_program_is_copied_as_it_is(phases) -> None:
    """Found while testing 3ccc1b33: ``actuated_programs`` documents that a program that is already actuated is copied
    as it is; every phase of the copy has the attributes of the source phase."""
    with tempfile.TemporaryDirectory() as folder:
        net_file = _net_with_programs(Path(folder), {"t": [
            {"state": state, "duration": float(duration), "min": float(duration), "max": float(duration)}
            for state, duration in phases]}, "actuated")
        result = actuated_programs(net_file, Path(folder) / "programs.add.xml")
        copied = [dict(phase.attrib) for phase in ET.parse(result["file"]).getroot().iter("phase")]
        assert copied == [dict(phase.attrib) for phase in ET.parse(net_file).getroot().iter("phase")]


@settings(max_examples=60)
@given(st.lists(st.tuples(st.integers(0, 10799), st.lists(st.sampled_from(["a", "b", "c"]), min_size=1, max_size=4)),
                max_size=30), st.sampled_from([900, 3600, 7200, 10800]), st.randoms(use_true_random=False))
def test_a_turn_flow_is_the_busiest_hour_of_that_turn(vehicles, window, random) -> None:
    """3ccc1b33: the flow of a turn is its largest hourly count among the vehicles departing inside the window (a
    shorter window scaled to an hour), independent of the order of the vehicles; a turn nobody drives has no flow."""
    def flows(rows):
        with tempfile.TemporaryDirectory() as folder:
            root = ET.Element("routes")
            for number, (depart, edges) in enumerate(rows):
                ET.SubElement(ET.SubElement(root, "vehicle", id=f"v{number}", depart=str(depart)), "route",
                              edges=" ".join(edges))
            ET.ElementTree(root).write(Path(folder) / "d.rou.xml")
            return turn_flows(Path(folder) / "d.rou.xml", begin_s=0, end_s=window)

    found = flows(vehicles)
    counted: dict[tuple[str, str], dict[int, int]] = {}
    for depart, edges in vehicles:
        if depart < window:
            for turn in zip(edges, edges[1:]):
                counted.setdefault(turn, {}).setdefault(depart // 3600, 0)
                counted[turn][depart // 3600] += 1
    scale = 3600 / min(window, 3600)
    assert found == {turn: pytest.approx(max(hours.values()) * scale) for turn, hours in counted.items()}
    shuffled = list(vehicles)
    random.shuffle(shuffled)
    assert flows(shuffled) == found


# --- generic test signal plan (topology_signal_rebuild) --------------------------------------------------------------

@settings(max_examples=40)
@given(st.lists(st.booleans(), min_size=3, max_size=3), st.lists(st.tuples(st.integers(2, 60), st.integers(1, 20)),
                                                                 min_size=6, max_size=6),
       st.sets(st.sampled_from(["J0", "J1", "OUTSIDE"]), min_size=1), st.integers(5, 40), st.integers(3, 6))
def test_a_test_signal_plan_never_shows_green_to_two_conflicting_links(conflicting, lanes, targets, green, yellow) -> None:
    """8a060fd4 (its clearance-phase function is gone; this is the rule on today's plan): in every phase of the plan
    no two links whose requests are foes are green together, every controlled link gets a green, each green stage
    of a controller with conflicts is followed by its own yellow and an all-red long enough to clear the junction,
    and controllers that share a conflict keep one cycle."""
    from test_topology_signal_rebuild import _network

    from astra_sumo.core.topology_signal_rebuild import build_topology_test_signal_plan

    root = _network()
    clearance = {}
    for number, junction_id in enumerate(("J0", "J1", "OUTSIDE")):
        junction = root.find(f"junction[@id='{junction_id}']")
        if not conflicting[number]:
            for request in junction.findall("request"):
                request.set("foes", "00")
                request.set("response", "00")
        for index in range(2):
            length, speed = lanes[number * 2 + index]
            lane = root.find(f"edge[@id=':{junction_id}_{index}']/lane")
            lane.set("length", str(length))
            lane.set("speed", str(speed))
            tls = "shared-controller" if number < 2 else "outside-controller"
            clearance[(tls, (number * 2 if number < 2 else 0) + index)] = length / speed + 5.0 / speed
    plan = build_topology_test_signal_plan(root, target_junction_ids=sorted(targets), green_seconds=green,
                                           yellow_seconds=yellow)
    controllers = {row["tls_id"]: row for row in plan["controllers"]}
    assert set(controllers) == set(plan["target_tls_ids"]) == (
        ({"shared-controller"} if targets & {"J0", "J1"} else set()) | ({"outside-controller"} if "OUTSIDE" in targets else set()))
    pairs = [((first[0], first[1]), (second[0], second[1])) for first, second in plan["conflict_pairs"]]
    for (first_tls, first), (second_tls, second) in pairs:
        assert first_tls == second_tls  # no junction of this network is shared by two controllers
        assert not any(phase["state"][first] == phase["state"][second] == "G" for phase in controllers[first_tls]["phases"])
    for tls_id, controller in controllers.items():
        phases = controller["phases"]
        assert all(len(phase["state"]) == controller["state_length"] for phase in phases)
        assert all(any(phase["state"][index] == "G" for phase in phases) for index in range(controller["state_length"]))
        if any(tls_id == pair[0][0] for pair in pairs):
            assert len(phases) % 3 == 0 and len(phases) >= 6
            for start in range(0, len(phases), 3):
                stage, amber, red = phases[start:start + 3]
                assert stage["duration"] == green and amber["duration"] == yellow
                assert amber["state"] == stage["state"].replace("G", "y") and set(red["state"]) == {"r"}
                needed = max(clearance[(tls_id, index)] for index, signal in enumerate(stage["state"]) if signal == "G")
                assert red["duration"] >= max(2, math.ceil(needed))
        else:
            assert phases == [{"duration": green, "state": "G" * controller["state_length"]}]
    for bad_green, bad_yellow in ((green, 2.5), (4, yellow), (math.inf, yellow), (green, math.nan)):
        with pytest.raises(ValueError):
            build_topology_test_signal_plan(root, target_junction_ids=sorted(targets), green_seconds=bad_green,
                                            yellow_seconds=bad_yellow)
