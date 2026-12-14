"""Invariants of explore and release mode of ``astra network calibrate`` (``core/network_calibration.py``).

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (every case of a finite family is run),
TESTED (hypothesis, evidence only) or REFUTED (a counterexample exists and is pinned).
"""
from __future__ import annotations

import hashlib
import itertools
import json
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from astra_sumo import cli
from astra_sumo.core.network_calibration import (
    _numeric_deltas, _points, compare_calibration_scorecards, evaluate_network_calibration,
)

NETWORK = '''<net><edge id="in" from="a" to="j">
  <lane id="in_0" index="0" speed="10" length="10" allow="passenger bus" shape="0,0 10,0"/>
  </edge><edge id="out" from="j" to="b">
  <lane id="out_0" index="0" speed="10" length="10" shape="11,0 21,0"/>
  </edge><junction id="j" shape="10,-1 11,-1 11,1 10,1"/>
  <connection from="in" fromLane="0" to="out" toLane="0" tl="controller" linkIndex="2"/>
  </net>'''
# Facts about the two-edge network: (fact without id and sources, the status both modes give it with evidence).
FACTS = [
    ({"kind": "lane_count", "selector": {"edge_ids": ["in"], "vehicle_class": "passenger"}, "expected": 1}, "matched"),
    ({"kind": "lane_count", "selector": {"edge_ids": ["in"], "vehicle_class": "passenger"}, "expected": 2}, "mismatched"),
    ({"kind": "lane_count", "selector": {"edge_ids": ["in"], "vehicle_class": "passenger"}, "expected": None}, "unknown"),
    ({"kind": "lane_permissions", "selector": {"lane_id": "in_0"}, "expected": ["bus", "passenger"]}, "matched"),
    ({"kind": "lane_permissions", "selector": {"lane_id": "in_0"}, "expected": ["bus"]}, "mismatched"),
    ({"kind": "lane_permissions", "selector": {"lane_id": "gone_0"}, "expected": ["bus"]}, "mismatched"),
    ({"kind": "lane_permissions", "selector": {"lane_id": "in_0"}, "expected": None}, "unknown"),
]
SOURCE_STATES = ("as_declared", "other_bytes", "missing")


def _case(directory: Path, facts: list[dict], *, source_state: str = "as_declared", evidence: bool = True):
    directory.mkdir(parents=True, exist_ok=True)
    network, source, facts_file = directory / "network.net.xml", directory / "survey.txt", directory / "facts.json"
    network.write_text(NETWORK, encoding="utf-8")
    source.write_text("Independent survey fixture", encoding="utf-8")
    declared = hashlib.sha256(source.read_bytes()).hexdigest()
    if source_state == "other_bytes":
        source.write_text("Another survey", encoding="utf-8")
    elif source_state == "missing":
        source.unlink()
    table = {"schema": "astra.network-facts/v1", "site_id": "test", "target_date": "2026-10-15",
             "coordinate_system": {"type": "network_xy_m", "location": {}},
             "sources": [{"id": "survey", "path": source.name, "sha256": declared, "source_date": "2026-10-15",
                          "authority": "synthetic test survey", "license": "MIT"}],
             "facts": [{"id": f"fact-{index}", "source_ids": ["survey"] if evidence else [], **fact}
                       for index, fact in enumerate(facts)]}
    facts_file.write_text(json.dumps(table), encoding="utf-8")
    return network, facts_file, directory / "scorecard.json"


def _bytes(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(directory.iterdir()) if path.name != "scorecard.json"}


def _run(paths, mode):
    return evaluate_network_calibration(net_file=paths[0], facts_file=paths[1], output_file=paths[2], mode=mode)


def test_explore_measures_and_warns_where_release_fails_over_every_case(tmp_path):
    """PROVED-EXHAUSTIVE over 7 facts and their 21 pairs x 3 source states x with or without evidence x 2 modes
    (336 runs): explore never fails and its status is ``measured``, with a warning exactly when the source is
    missing or has other bytes; release fails on a missing or changed source and on a known fact without
    evidence, and writes nothing then; a release status is ``pass`` exactly when every fact matched, ``blocked``
    exactly when no fact is known, else ``review_required``; no run changes an input file; the scorecard on disk
    is the returned report; both modes give each fact the same status; the exit code is 0 for ``measured`` and
    ``pass``, 1 for ``review_required`` and 3 for ``blocked``."""
    cases = [[fact] for fact in FACTS] + [list(pair) for pair in itertools.combinations(FACTS, 2)]
    number = 0
    for chosen, source_state, evidence, mode in itertools.product(cases, SOURCE_STATES, (True, False),
                                                                  ("explore", "release")):
        number += 1
        directory = tmp_path / f"case{number}"
        paths = _case(directory, [fact for fact, _status in chosen], source_state=source_state, evidence=evidence)
        before = _bytes(directory)
        known = [status != "unknown" for _fact, status in chosen]
        must_fail = mode == "release" and (source_state != "as_declared" or (any(known) and not evidence))
        if must_fail:
            with pytest.raises((ValueError, OSError)):
                _run(paths, mode)
            assert not paths[2].exists() and _bytes(directory) == before
            continue
        report = _run(paths, mode)
        assert _bytes(directory) == before
        assert json.loads(paths[2].read_text(encoding="utf-8")) == {
            key: value for key, value in report.items() if key != "output_file"}
        assert report["mode"] == mode and report["claim_status"] == "reference_comparison_only"
        statuses = [row["status"] for row in report["facts"]]
        assert statuses == [status for _fact, status in chosen]
        if mode == "explore":
            assert report["status"] == "measured" and cli._exit_code(report) == 0
            assert bool(report["warnings"]) == (source_state != "as_declared")
        else:
            expected = ("blocked" if not any(known) else "pass" if all(status == "matched" for status in statuses)
                        else "review_required")
            assert report["status"] == expected and report["warnings"] == []
            assert cli._exit_code(report) == {"pass": 0, "review_required": 1, "blocked": 3}[expected]
        for layer in report["layers"].values():
            total = layer["matched_facts"] + layer["mismatched_facts"] + layer["unknown_facts"]
            assert total == sum(row["layer"] == name for name, found in report["layers"].items() if found is layer
                                for row in report["facts"])
            assert layer["known_facts"] == layer["matched_facts"] + layer["mismatched_facts"]
    assert number == 28 * 3 * 2 * 2


def test_explore_says_measured_when_nothing_could_be_measured(tmp_path):
    """REFUTED: "explore statuses are measured, no_effect and blocked" as a statement about what happened. The
    explore scorecard is ``measured`` (exit code 0) for a table in which no fact is known, where release says
    ``blocked``, and for a table whose only fact could not be read at all. The per-fact rows say ``unknown``;
    the top-level word does not. Left as it is: which word an empty measurement deserves is the owner's call."""
    unknown = _case(tmp_path / "unknown", [FACTS[2][0]])
    assert _run(unknown, "explore")["status"] == "measured"
    unreadable = _case(tmp_path / "unreadable", [{"kind": "lane_count", "expected": 1,
                                                  "selector": {"edge_ids": ["in"], "vehicle_class": "hovercraft"}}])
    report = _run(unreadable, "explore")
    assert report["status"] == "measured" and [row["status"] for row in report["facts"]] == ["unknown"]
    assert report["facts"][0]["reason"] and report["facts"][0]["metrics"] == {}
    with pytest.raises(ValueError):
        _run(_case(tmp_path / "release", [{"kind": "lane_count", "expected": 1,
                                           "selector": {"edge_ids": ["in"], "vehicle_class": "hovercraft"}}]),
             "release")


def test_a_scorecard_never_replaces_a_file_and_never_is_an_input(tmp_path):
    """PROVED-EXHAUSTIVE over the four files a scorecard path could collide with (the network, the fact table, a
    source, an earlier scorecard) x 2 modes: the run is refused and the file keeps its bytes; an unknown mode is
    refused before anything is read."""
    for number, (target, mode) in enumerate(itertools.product(
            ("network.net.xml", "facts.json", "survey.txt", "earlier.json"), ("explore", "release"))):
        directory = tmp_path / f"case{number}"
        network, facts_file, _output = _case(directory, [FACTS[0][0]])
        (directory / "earlier.json").write_text("{}", encoding="utf-8")
        before = _bytes(directory)
        with pytest.raises(ValueError):
            evaluate_network_calibration(net_file=network, facts_file=facts_file, output_file=directory / target,
                                         mode=mode)
        assert _bytes(directory) == before
    paths = _case(tmp_path / "mode", [FACTS[0][0]])
    for mode in ("", "Explore", "strict", None):
        with pytest.raises(ValueError):
            _run(paths, mode)
    assert not paths[2].exists()


def test_the_same_inputs_give_the_same_scorecard_bytes(tmp_path):
    """TESTED on one table in both modes: two runs into two new paths write the same bytes."""
    for mode in ("explore", "release"):
        network, facts_file, first = _case(tmp_path / mode, [fact for fact, _status in FACTS[:5]])
        second = first.with_name("again.json")
        evaluate_network_calibration(net_file=network, facts_file=facts_file, output_file=first, mode=mode)
        evaluate_network_calibration(net_file=network, facts_file=facts_file, output_file=second, mode=mode)
        assert first.read_bytes() == second.read_bytes()


# scorecard comparison -----------------------------------------------------------------------------------------

_STATUSES = ("matched", "mismatched", "unknown")


def test_scorecard_comparison_over_every_pair_of_fact_statuses():
    """PROVED-EXHAUSTIVE over the nine transitions of one fact, alone and in every pair (81): a fact is a
    regression exactly when it was matched and no longer is, and it lost measurability exactly when it was
    judged (matched or mismatched) and now is unknown; facts in another order are refused."""
    def card(statuses):
        return {"facts": [{"id": f"f{index}", "status": status, "metrics": {}}
                          for index, status in enumerate(statuses)]}
    transitions = list(itertools.product(_STATUSES, repeat=2))
    for pair in itertools.product(transitions, repeat=2):
        before, after = card([old for old, _new in pair]), card([new for _old, new in pair])
        found = compare_calibration_scorecards(before, after)
        assert found["regressed_facts"] == [f"f{index}" for index, (old, new) in enumerate(pair)
                                            if old == "matched" and new != "matched"]
        assert found["measurability_lost"] == [f"f{index}" for index, (old, new) in enumerate(pair)
                                               if old != "unknown" and new == "unknown"]
        assert [row["fact_id"] for row in found["transitions"]] == ["f0", "f1"]
    with pytest.raises(ValueError):
        compare_calibration_scorecards(card(["matched", "matched"]),
                                       {"facts": list(reversed(card(["matched", "matched"])["facts"]))})


_NUMBERS = st.one_of(st.integers(-1000, 1000), st.floats(-1e6, 1e6))
_METRICS = st.recursive(st.dictionaries(st.sampled_from(["a", "b", "c"]), st.one_of(_NUMBERS, st.none(), st.booleans(),
                                                                                    st.just("text")), max_size=3),
                        lambda inner: st.dictionaries(st.sampled_from(["a", "b", "nested"]), st.one_of(_NUMBERS, inner),
                                                      max_size=3), max_leaves=6)


@given(before=_METRICS, after=_METRICS)
def test_metric_deltas_cover_exactly_the_numbers_both_scorecards_hold(before, after):
    """TESTED: a delta exists exactly for a key that is a number (not a boolean) on both sides, and is after
    minus before; nested metrics are compared the same way; a metric against itself has only zero deltas."""
    found = _numeric_deltas(before, after)
    for key, value in after.items():
        previous = before.get(key)
        if type(value) in (int, float) and type(previous) in (int, float):
            assert found[key] == value - previous
        elif isinstance(value, dict) and isinstance(previous, dict):
            assert found[key] == _numeric_deltas(previous, value)
        else:
            assert key not in found
    assert set(found) <= set(after)

    def zeros(deltas) -> bool:
        return all(zeros(value) if isinstance(value, dict) else value == 0 for value in deltas.values())

    assert zeros(_numeric_deltas(after, after))


def test_coordinates_that_are_not_finite_pairs_of_numbers_are_refused():
    """PROVED-EXHAUSTIVE over the kinds of bad coordinate list: too few pairs, a pair of another length, a
    boolean, a value of another type, text that is no number, NaN and infinity all raise; numbers given as text
    are read."""
    for value in (None, "0,0 1,1", [], [[0, 0]], [[0, 0], [1]], [[0, 0], [1, 2, 3]], [[0, 0], [True, 1]],
                  [[0, 0], [None, 1]], [[0, 0], [[1], 1]], [[0, 0], ["x", 1]], [[0, 0], [float("nan"), 1]],
                  [[0, 0], [float("inf"), 1]], [[0, 0], ["nan", 1]], [[0, 0], 5]):
        with pytest.raises(ValueError):
            _points(value)
    assert _points([[0, "1.5"], (2, 3)]) == [(0.0, 1.5), (2.0, 3.0)]
    assert _points([[4, 5]], minimum=1) == [(4.0, 5.0)]
