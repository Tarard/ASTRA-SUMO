"""Invariants of the signal program helpers of the layer cut and the capacity check
(``core/network/network_layers.py``, ``core/twin_capacity.py``).

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (the whole finite domain is enumerated),
PROVED-SYMBOLIC (z3 over the reals, a model of the formula), TESTED (hypothesis, evidence only) or REFUTED (a
counterexample exists; the test pins it or the fix).
"""
from __future__ import annotations

import itertools
import xml.etree.ElementTree as ET

import pytest
from hypothesis import given, strategies as st

from astra_sumo.core.network import network_layers as nl
from astra_sumo.core.twin_capacity import green_shares

_SIGNALS = "GgyrRuoOs"
_STATES = st.text(_SIGNALS, min_size=1, max_size=5)
_SECONDS = st.sampled_from([1.0, 2.0, 3.0, 4.0, 5.5, 27.0, 31.0, 0.1, 0.2, 1.1, 2.2])
_PHASES = st.lists(st.tuples(_SECONDS, _STATES), min_size=1, max_size=8)


def _logic(phases, **attributes) -> ET.Element:
    logic = ET.Element("tlLogic", {"id": "j", "type": "static", "programID": "0", "offset": "0", **attributes})
    for duration, state in phases:
        ET.SubElement(logic, "phase", {"duration": f"{duration:g}", "state": state})
    return logic


def _split(phases, random):
    """The same program with some phases cut into two consecutive phases of the same state."""
    result = []
    for duration, state in phases:
        if random.random() < 0.5 and duration >= 2:
            first = float(random.randint(1, int(duration) - 1)) if duration >= 2 else duration / 2
            result += [(first, state), (duration - first, state)]
        else:
            result.append((duration, state))
    return result


# timelines ----------------------------------------------------------------------------------------------------

@given(phases=_PHASES, index=st.integers(-2, 6), random=st.randoms(use_true_random=False))
def test_the_timeline_of_a_link_keeps_the_sequence_and_the_cycle(phases, index, random):
    """TESTED: the timeline of a link lasts one cycle, never repeats a signal in two consecutive rows, shows the
    signals of the link in phase order, is empty of signals for a link the states do not hold (also for a
    negative index, which is not read from the end), and does not change when a phase is cut into two phases
    of the same state."""
    program = {"phases": phases}
    timeline = nl._timeline(program, str(index))
    assert sum(seconds for _signal, seconds in timeline) == pytest.approx(nl._cycle(program), abs=1e-5)
    assert all(first[0] != second[0] for first, second in zip(timeline, timeline[1:]))
    expected = [state[index] if 0 <= index < len(state) else "" for _duration, state in phases]
    assert [signal for signal, _seconds in timeline] == [signal for position, signal in enumerate(expected)
                                                         if position == 0 or expected[position - 1] != signal]
    assert nl._timeline({"phases": _split(phases, random)}, str(index)) == timeline
    assert nl._cycle({"phases": _split(phases, random)}) == nl._cycle(program)


def test_a_link_index_that_is_no_number_has_no_timeline():
    """PROVED-EXHAUSTIVE over the kinds of index tried: text that is no whole number gives None; padded digits
    are read; an empty program has an empty timeline and a cycle of zero."""
    program = {"phases": [(3.0, "Gr"), (2.0, "yr")]}
    for index in ("", "a", "1.0", "1e0", "0x1", "--1", "None"):
        assert nl._timeline(program, index) is None
    assert nl._timeline(program, " 1 ") == [("r", 5.0)] and nl._timeline(program, "+0") == [("G", 3.0), ("y", 2.0)]
    assert nl._timeline({"phases": []}, "0") == [] and nl._cycle({"phases": []}) == 0


@given(phases=_PHASES)
def test_the_common_state_length_is_the_length_all_phases_share(phases):
    """TESTED: the state length is the one length of all phase states, and None when they differ."""
    lengths = {len(state) for _duration, state in phases}
    assert nl._state_length({"phases": phases}) == (lengths.pop() if len(lengths) == 1 else None)
    assert nl._state_length({"phases": []}) is None


# cut and merged programs --------------------------------------------------------------------------------------

@given(phases=_PHASES, length=st.integers(0, 6))
def test_a_cut_program_keeps_everything_but_the_tail_of_each_state(phases, length):
    """TESTED: cutting a program leaves the number and order of its phases, their durations and every other
    attribute as declared, shortens each state to its first ``length`` signals, changes nothing at a length the
    states already have, and cutting twice is cutting once."""
    logic = _logic(phases, name="hostile <&> \"name\"")
    ET.SubElement(logic, "param", {"key": "k", "value": "v"})
    source = ET.tostring(logic, encoding="unicode")
    cut = nl._cut_program(source, length)
    assert cut.attrib == logic.attrib and [child.tag for child in cut] == [child.tag for child in logic]
    for before, after in zip(logic.findall("phase"), cut.findall("phase")):
        assert after.get("state") == before.get("state")[:length] and after.get("duration") == before.get("duration")
    again = nl._cut_program(ET.tostring(cut, encoding="unicode"), length)
    assert nl._declaration(again) == nl._declaration(cut)
    assert nl._declaration(nl._cut_program(source, 99)) == nl._declaration(logic)
    assert ET.tostring(logic, encoding="unicode") == source, "the source text is not changed"


@given(phases=_PHASES, random=st.randoms(use_true_random=False))
def test_a_program_whose_equal_phases_merged_runs_the_same_sequence(phases, random):
    """TESTED: a program and the same program with runs of equal states split differently are the same
    sequence; a program with a changed state, another duration, a reversed order or another attribute of the
    program is not."""
    expected = _logic(phases)
    assert nl._same_sequence(_logic(_split(phases, random)), expected)
    assert nl._same_sequence(expected, expected)
    other_state = [(duration, state[:-1] + ("r" if state[-1] != "r" else "G")) for duration, state in phases]
    assert not nl._same_sequence(_logic(other_state), expected)
    longer = [(duration + 1.0, state) if position == 0 else (duration, state)
              for position, (duration, state) in enumerate(phases)]
    assert not nl._same_sequence(_logic(longer), expected)
    assert not nl._same_sequence(_logic(phases, offset="5"), expected)
    runs = nl._state_runs(expected)
    if [state for state, _seconds in runs] != [state for state, _seconds in reversed(runs)]:
        assert not nl._same_sequence(_logic(list(reversed(phases))), expected)


def test_seconds_that_do_not_add_up_in_binary_are_still_the_same_sequence():
    """REFUTED, fixed: ``_state_runs`` compared summed seconds exactly, so two phases of 1.1 s and 2.2 s
    (3.3000000000000003) were not the 3.3 s phase netconvert merges them into and a program that was restored
    as written was reported as rewritten. The seconds are now rounded to a microsecond, as ``_timeline`` does."""
    split = _logic([(1.1, "Gr"), (2.2, "Gr"), (3.0, "yr")])
    merged = _logic([(3.3, "Gr"), (3.0, "yr")])
    assert nl._state_runs(split) == nl._state_runs(merged) == [("Gr", 3.3), ("yr", 3.0)]
    assert nl._same_sequence(merged, split) and nl._same_sequence(split, merged)


def test_a_phase_that_carries_more_than_a_duration_and_a_state_is_not_compared_by_runs():
    """PROVED-EXHAUSTIVE over the phase attributes SUMO knows beyond duration, state and the green bounds
    (``next``, ``name``, ``vehext``, ``yellow``, ``red1``, ``red2``, ``earliestEnd``, ``latestEnd``): a program
    with any of them has no runs, so only an identical declaration counts as held; ``minDur`` and ``maxDur`` do
    not prevent the comparison."""
    for attribute in ("next", "name", "vehext", "yellow", "red1", "red2", "earliestEnd", "latestEnd"):
        logic = _logic([(3.0, "Gr"), (2.0, "yr")])
        logic.find("phase").set(attribute, "1")
        assert nl._state_runs(logic) is None and not nl._same_sequence(logic, logic)
    bounded = _logic([(3.0, "Gr"), (2.0, "yr")])
    bounded.find("phase").set("minDur", "1")
    bounded.find("phase").set("maxDur", "9")
    assert nl._state_runs(bounded) == [("Gr", 3.0), ("yr", 2.0)]


# roundabouts, frames, shapes ----------------------------------------------------------------------------------

def test_the_outermost_roundabouts_over_every_set_of_up_to_three_entries():
    """PROVED-EXHAUSTIVE over every set of one to three entries out of the 16 a universe of two nodes and two
    edges allows (696 sets): the result is a part of the entries, none of its members lies inside another entry,
    and every entry lies inside a member."""
    subsets = [frozenset(found) for size in range(3) for found in itertools.combinations("ab", size)]
    edges = [frozenset(found) for size in range(3) for found in itertools.combinations("xy", size)]
    universe = list(itertools.product(subsets, edges))
    assert len(universe) == 16
    count = 0
    for size in (1, 2, 3):
        for chosen in itertools.combinations(universe, size):
            entries = set(chosen)
            outer = nl._outermost_roundabouts(entries)
            count += 1
            assert outer <= entries and outer
            for entry in entries:
                inside = [other for other in entries if other != entry and entry[0] <= other[0] and entry[1] <= other[1]]
                assert (entry in outer) == (not inside)
                assert any(entry[0] <= member[0] and entry[1] <= member[1] for member in outer)
    assert count == 16 + 120 + 560
    assert nl._outermost_roundabouts(set()) == set()


_OFFSETS = st.lists(st.integers(-10**7, 10**7).map(lambda value: value / 100), min_size=2, max_size=3)


@given(offset=_OFFSETS, nudge=st.sampled_from([0.0, 4e-7, -4e-7, 2e-6, 0.01]), places=st.sampled_from([2, 6, 9]))
def test_two_frames_are_the_same_within_a_micrometre_whatever_the_precision(offset, nudge, places):
    """TESTED: the same projection and an offset written at another precision is the same frame; a shift beyond
    the tolerance, another projection or another number of coordinates is not; the relation is symmetric."""
    first = {"netOffset": ",".join(f"{value:.2f}" for value in offset), "projParameter": "+proj=utm +zone=32"}
    second = {"netOffset": ",".join(f"{value + nudge:.{places}f}" for value in offset), "projParameter": "+proj=utm +zone=32"}
    moved = max(abs(float(a) - float(b)) for a, b in zip(first["netOffset"].split(","), second["netOffset"].split(",")))
    assert nl._same_frame(first, second) == nl._same_frame(second, first) == (moved <= 1e-6)
    assert nl._same_frame(first, first)
    assert not nl._same_frame(first, {**first, "projParameter": "!"})
    assert not nl._same_frame(first, {**first, "netOffset": first["netOffset"] + ",0.00"})
    assert nl._same_frame({"netOffset": "here"}, {"netOffset": "here"}) and not nl._same_frame({"netOffset": "a"}, {})


_SHAPES = st.lists(st.tuples(st.integers(-500, 500), st.integers(-500, 500)), min_size=1, max_size=5)


def _text(points, shift=(0.0, 0.0)) -> str:
    return " ".join(f"{x / 10 + shift[0]:.2f},{y / 10 + shift[1]:.2f}" for x, y in points)


@given(points=_SHAPES, others=_SHAPES, dx=st.integers(-300, 300), dy=st.integers(-300, 300))
def test_the_shift_of_a_shape_is_the_largest_move_of_a_point(points, others, dx, dy):
    """TESTED: a shape against itself has shift 0, against itself moved as a whole the length of the move,
    against a shape with another number of points no shift (None); the shift is symmetric and never negative."""
    before = _text(points)
    assert nl._shape_shift(before, before) == 0.0
    moved = _text(points, (dx / 100, dy / 100))
    assert nl._shape_shift(before, moved) == pytest.approx((dx * dx + dy * dy) ** 0.5 / 100, abs=1e-9)
    other = _text(others)
    shift = nl._shape_shift(before, other)
    assert shift == nl._shape_shift(other, before)
    assert (shift is None) == (len(points) != len(others)) and (shift is None or shift >= 0.0)


def test_a_change_of_height_alone_is_no_shift():
    """REFUTED assumption: a shift of 0 means the shape is as it was. Only x and y are compared, so a shape whose
    points moved in z alone has shift 0; the layer cut does not change heights."""
    assert nl._shape_shift("0.00,0.00,5.00 1.00,1.00,5.00", "0.00,0.00,9.00 1.00,1.00,9.00") == 0.0


# green shares -------------------------------------------------------------------------------------------------

def test_the_largest_green_share_is_at_least_the_written_one_over_the_reals():
    """PROVED-SYMBOLIC (model): with g the written green seconds, r the written other seconds, G >= g the summed
    maxima of the green phases and R <= r the summed minima of the others (all >= 0, g + r > 0), z3 proves over
    the reals that the written share g / (g + r) is at most the largest share, G / (G + R) or 0 when G + R is 0
    (the guard of the function; without it z3 finds g = G = R = 0), and that both lie in 0..1. The sums are the
    model; the function is tested against it below."""
    z3 = pytest.importorskip("z3")
    g, r, big, small = z3.Reals("g r G R")
    domain = z3.And(g >= 0, r >= 0, g + r > 0, big >= g, small >= 0, small <= r)
    written, largest = g / (g + r), z3.If(big + small > 0, big / (big + small), 0)
    for claim in (written <= largest, written >= 0, written <= 1, largest >= 0, largest <= 1):
        solver = z3.Solver()
        solver.add(domain, z3.Not(claim))
        assert solver.check() == z3.unsat, claim


_BOUNDED_PHASES = st.lists(st.tuples(st.integers(1, 60), st.integers(0, 30), st.integers(0, 60), _STATES).map(
    lambda row: {"duration": float(row[0]), "min": float(max(0, row[0] - row[1])), "max": float(row[0] + row[2]),
                 "state": row[3]}), min_size=1, max_size=8)


@given(phases=_BOUNDED_PHASES, links=st.sets(st.integers(0, 6), max_size=3))
def test_green_shares_lie_in_zero_to_one_and_the_largest_is_not_below_the_written(phases, links):
    """TESTED: for phases with min <= duration <= max both shares lie in 0..1, the largest is at least the
    written one, a link the states do not hold is never green, no link gives no green, and the written share is
    the green seconds over the cycle."""
    written, largest = green_shares(phases, links)
    assert 0.0 <= written <= largest + 1e-12 and largest <= 1.0
    green = [phase for phase in phases
             if any(index < len(phase["state"]) and phase["state"][index] in "Gg" for index in links)]
    cycle = sum(phase["duration"] for phase in phases)
    assert written == pytest.approx(sum(phase["duration"] for phase in green) / cycle)
    assert green_shares(phases, set()) == (0.0, 0.0) == green_shares(phases, {99})
    assert (written == 0.0) == (not green)


def test_a_program_without_time_has_no_green_share():
    """PROVED-EXHAUSTIVE over the degenerate programs: no phase, and phases of zero seconds, give (0, 0) instead
    of a division by zero."""
    assert green_shares([], {0}) == (0.0, 0.0)
    assert green_shares([{"duration": 0.0, "min": 0.0, "max": 0.0, "state": "G"}], {0}) == (0.0, 0.0)
