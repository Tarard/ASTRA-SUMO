"""Property-based tests for fixed bugs and formal Z3 proofs of implicit invariants.

Covers:
- Z3 SMT proofs (and explicit counterexamples for missing preconditions) of the algebraic and
  geometric invariants in twin_metrics, twin_capacity, surface_overlap_audit, lane_movements,
  and observed_signals.
- Hypothesis property tests turning fixed bugs (from PRs #33-#49 and newly uncovered defects)
  and optimization equivalences (spatial grids, linear sweeps, streaming XML) into executable
  regression properties.
"""
from __future__ import annotations

import csv
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st

from astra_sumo.core import lane_movements, observed_signals, plain_network, surface_overlap_audit, twin_capacity, twin_metrics
from astra_sumo.core.network import aerial_junctions
from astra_sumo.core.osm_access import SUMO_VEHICLE_CLASSES, _permission_set
from astra_sumo.core.reference import reference_hierarchy, reference_join_audit


# ---------------------------------------------------------------------------
# 1. Formal Z3 SMT proofs & counterexamples of implicit invariants
# ---------------------------------------------------------------------------


def test_z3_geh_symmetry_nonnegativity_and_hourly_scaling_law() -> None:
    z3 = pytest.importorskip("z3")
    o, s, k = z3.Reals("o s k")

    # GEH^2(o, s) = 2 * (s - o)^2 / (o + s) for o + s > 0
    def geh2(a: Any, b: Any) -> Any:
        return 2 * (b - a) * (b - a) / (a + b)

    # Prove non-negativity, symmetry, and strict positivity when o != s
    solver = z3.Solver()
    solver.add(o >= 0, s >= 0, o + s > 0)
    solver.add(z3.Or(geh2(o, s) < 0, geh2(o, s) != geh2(s, o), z3.And(o != s, geh2(o, s) <= 0)))
    assert solver.check() == z3.unsat

    # Prove scaling law: GEH(k*o, k*s)^2 == k * GEH(o, s)^2 for all k > 0
    # (proves why 15-min counts must be scaled by 4 to hourly flow; unscaled GEH is off by sqrt(4) = 2x)
    solver_scale = z3.Solver()
    solver_scale.add(o >= 0, s >= 0, o + s > 0, k > 0)
    solver_scale.add(geh2(k * o, k * s) != k * geh2(o, s))
    assert solver_scale.check() == z3.unsat


def test_z3_theil_decomposition_sums_to_one_and_is_bounded() -> None:
    z3 = pytest.importorskip("z3")
    # 1) Prove U_M + U_S + U_C == 1 and U_M, U_S, U_C >= 0 over arbitrary 3-element real vectors (o, s) with MSE > 0.
    o = [z3.Real(f"o{i}") for i in range(3)]
    s = [z3.Real(f"s{i}") for i in range(3)]
    n = 3
    mean_o = sum(o) / n
    mean_s = sum(s) / n
    mse = sum((si - oi) * (si - oi) for oi, si in zip(o, s)) / n
    var_o = sum((oi - mean_o) * (oi - mean_o) for oi in o) / n
    var_s = sum((si - mean_s) * (si - mean_s) for si in s) / n
    cov = sum((oi - mean_o) * (si - mean_s) for oi, si in zip(o, s)) / n

    sd_o, sd_s = z3.Reals("sd_o sd_s")
    solver = z3.Solver()
    solver.add(mse > 0, sd_o >= 0, sd_s >= 0, sd_o * sd_o == var_o, sd_s * sd_s == var_s)
    u_m = (mean_s - mean_o) * (mean_s - mean_o)
    u_s = (sd_s - sd_o) * (sd_s - sd_o)
    u_c = 2 * (sd_o * sd_s - cov)
    solver.add(z3.Or(u_m + u_s + u_c != mse, u_m < 0, u_s < 0, u_c < 0))
    assert solver.check() == z3.unsat

    # 2) Prove 0 <= theil_U <= 1: since rmse >= 0 and root_o + root_s > 0,
    #    rmse / (root_o + root_s) <= 1  <==>  mse <= (root_o + root_s)^2.
    ms_o = sum(oi * oi for oi in o) / n
    ms_s = sum(si * si for si in s) / n
    root_o, root_s = z3.Reals("root_o root_s")
    solver_u = z3.Solver()
    solver_u.add(
        root_o >= 0, root_s >= 0,
        root_o * root_o == ms_o, root_s * root_s == ms_s,
        root_o + root_s > 0,
        z3.Or(mse < 0, mse > (root_o + root_s) * (root_o + root_s)),
    )
    assert solver_u.check() == z3.unsat


def test_z3_actuated_green_share_monotonicity_and_precondition_counterexample() -> None:
    z3 = pytest.importorskip("z3")
    # 3-phase signal: phase 0 green, phases 1..2 not green.
    d0, d1, d2 = z3.Reals("d0 d1 d2")
    lo0, lo1, lo2 = z3.Reals("lo0 lo1 lo2")
    hi0, hi1, hi2 = z3.Reals("hi0 hi1 hi2")

    written = d0 / (d0 + d1 + d2)
    largest = hi0 / (hi0 + lo1 + lo2)

    # Proof: under 0 <= minDur <= duration <= maxDur and cycle > 0, 0 <= written <= largest <= 1.
    proof = z3.Solver()
    proof.add(
        lo0 >= 0, lo1 >= 0, lo2 >= 0,
        lo0 <= d0, d0 <= hi0,
        lo1 <= d1, d1 <= hi1,
        lo2 <= d2, d2 <= hi2,
        d0 + d1 + d2 > 0,
        hi0 + lo1 + lo2 > 0,
    )
    proof.add(z3.Or(written < 0, largest > 1, written > largest))
    assert proof.check() == z3.unsat

    # Counterexample when implicit precondition minDur <= duration <= maxDur is violated:
    cex = z3.Solver()
    cex.add(d0 > 0, d1 > 0, d2 > 0, hi0 > 0, lo1 >= 0, lo2 >= 0, written > largest)
    assert cex.check() == z3.sat


def test_z3_bbox_spatial_grid_and_point_radius_soundness() -> None:
    z3 = pytest.importorskip("z3")
    # Prove 1D projection of _BBoxGrid: if [a0, a1] overlaps [b0, b1], their floor(x / c) cell ranges overlap.
    a0, a1, b0, b1, c = z3.Reals("a0 a1 b0 b1 c")
    fa0, fa1, fb0, fb1 = z3.Ints("fa0 fa1 fb0 fb1")

    def floor_ax(x: Any, fx: Any) -> Any:
        return z3.And(z3.ToReal(fx) <= x, x < z3.ToReal(fx) + 1)

    solver = z3.Solver()
    solver.add(
        c > 0, a0 <= a1, b0 <= b1,
        a1 >= b0, b1 >= a0,  # boxes overlap
        floor_ax(a0 / c, fa0), floor_ax(a1 / c, fa1),
        floor_ax(b0 / c, fb0), floor_ax(b1 / c, fb1),
        z3.Or(fa1 < fb0, fb1 < fa0),  # cell ranges disjoint?
    )
    assert solver.check() == z3.unsat

    # Prove bind_lanes 3x3 cell search: |p - e| <= R ==> |floor(p/R) - floor(e/R)| <= 1
    p, e, r = z3.Reals("p e r")
    fp, fe = z3.Ints("fp fe")
    solver2 = z3.Solver()
    solver2.add(
        r > 0, p - e <= r, e - p <= r,
        floor_ax(p / r, fp), floor_ax(e / r, fe),
        z3.Or(fp - fe > 1, fe - fp > 1),
    )
    assert solver2.check() == z3.unsat


def test_z3_lane_continuity_fanout_bottleneck_counterexample() -> None:
    z3 = pytest.importorskip("z3")
    # 2-hop chain: e0 (2 lanes) -> e1 (3 lanes) -> e2 (2 lanes).
    # Hop 1 edges h1[i][j], hop 2 edges h2[j][k].
    h1 = [[z3.Bool(f"h1_{i}_{j}") for j in range(3)] for i in range(2)]
    h2 = [[z3.Bool(f"h2_{j}_{k}") for k in range(2)] for j in range(3)]

    fwd1 = [z3.Or(h1[0][j], h1[1][j]) for j in range(3)]
    fwd2 = [z3.Or(*(z3.And(fwd1[j], h2[j][k]) for j in range(3))) for k in range(2)]
    live1 = [z3.And(fwd1[j], z3.Or(h2[j][0], h2[j][1])) for j in range(3)]
    live0 = [z3.Or(*(z3.And(h1[i][j], live1[j]) for j in range(3))) for i in range(2)]

    # Forward-only hop feeders/reached counts:
    hop1_feeders = sum(z3.If(z3.Or(*h1[i]), 1, 0) for i in range(2))
    hop1_reached = sum(z3.If(fwd1[j], 1, 0) for j in range(3))
    hop2_feeders = sum(z3.If(live1[j], 1, 0) for j in range(3))
    hop2_reached = sum(z3.If(fwd2[k], 1, 0) for k in range(2))
    live0_cnt = sum(z3.If(live0[i], 1, 0) for i in range(2))

    # Counterexample proving forward-only per-hop min(feeders, reached) misses a 2-hop bottleneck:
    # every hop sees >= 2 feeders and >= 2 reached, yet only 1 lane of e0 actually reaches e2!
    cex = z3.Solver()
    cex.add(hop1_feeders >= 2, hop1_reached >= 2, hop2_feeders >= 2, hop2_reached >= 2, live0_cnt == 1)
    assert cex.check() == z3.sat

    # Proof that backward-pruned live0[i] is True iff there exists an actual 2-hop path from lane i of e0 to e2.
    proof = z3.Solver()
    for i in range(2):
        has_path = z3.Or(*(z3.And(h1[i][j], h2[j][k]) for j in range(3) for k in range(2)))
        proof.add(z3.Not(live0[i] == has_path))
        assert proof.check() == z3.unsat
        proof.reset()


def test_z3_aggregate_nondivisible_width_counterexample() -> None:
    z3 = pytest.importorskip("z3")
    # Implicit precondition of twin_metrics.aggregate: width_s % interval_s == 0.
    # When width_s = 10 and interval_s = 4, ceil(10/4) = 3, but block [10, 20) only holds timestamps {12, 16} (size 2).
    w, iv = z3.Ints("w iv")
    ceil_cnt = (w + iv - 1) / iv
    floor_cnt = w / iv
    s = z3.Solver()
    s.add(w > 0, iv > 0, w % iv != 0, ceil_cnt > floor_cnt)
    assert s.check() == z3.sat


# ---------------------------------------------------------------------------
# 2. Hypothesis property tests: observed_signals (duration drift, fast sweeps)
# ---------------------------------------------------------------------------


_event_strategy = st.lists(
    st.tuples(
        st.floats(min_value=-100.0, max_value=200000.0, allow_nan=False, allow_infinity=False),
        st.sampled_from(["r", "u", "G", "y", "o", "O"]),
    ),
    min_size=1,
    max_size=25,
)


def _normalize_events(raw: list[tuple[float, str]]) -> list[tuple[float, str]]:
    ordered = sorted(raw, key=lambda x: x[0])
    out = [ordered[0]]
    for item in ordered[1:]:
        if item[1] != out[-1][1]:
            out.append(item)
    return out


def _oracle_state_at(events: list[tuple[float, str]], time_s: float) -> str:
    chosen = events[0][1]
    for t, st_char in events:
        if t <= time_s:
            chosen = st_char
        else:
            break
    return chosen


@given(first=_event_strategy, second=_event_strategy, begin=st.floats(0.0, 50000.0, allow_nan=False), span=st.floats(1.0, 150000.0, allow_nan=False))
@settings(max_examples=80, deadline=None)
def test_property_observed_signals_fast_sweep_matches_oracle(
    first: list[tuple[float, str]],
    second: list[tuple[float, str]],
    begin: float,
    span: float,
) -> None:
    e1, e2 = _normalize_events(first), _normalize_events(second)
    end = begin + span

    # Brute-force reference for _green_share
    times1 = sorted({begin, end, *(t for t, _ in e1 if begin < t < end)})
    oracle_gs = sum(b - a for a, b in zip(times1, times1[1:]) if _oracle_state_at(e1, a) in "GO") / (end - begin)
    got_gs = observed_signals._green_share(e1, begin, end)
    assert 0.0 <= got_gs <= 1.0 + 1e-12
    assert math.isclose(got_gs, oracle_gs, rel_tol=1e-11, abs_tol=1e-11)

    # Brute-force reference for _longest_common_green + symmetry
    times12 = sorted({begin, end, *(t for ev in (e1, e2) for t, _ in ev if begin < t < end)})
    longest = run = 0.0
    for a, b in zip(times12, times12[1:]):
        run = run + (b - a) if _oracle_state_at(e1, a) == "G" == _oracle_state_at(e2, a) else 0.0
        longest = max(longest, run)
    got_ab = observed_signals._longest_common_green(e1, e2, begin, end)
    got_ba = observed_signals._longest_common_green(e2, e1, begin, end)
    assert math.isclose(got_ab, longest, rel_tol=1e-11, abs_tol=1e-11)
    assert math.isclose(got_ab, got_ba, rel_tol=1e-11, abs_tol=1e-11)
    assert 0.0 <= got_ab <= end - begin + 1e-9


def test_bug_observed_signals_duration_conservation_over_long_window(tmp_path: Path) -> None:
    """Regression test for the :g 6-sig-fig truncation drift bug in observed_programs.

    Over windows > 100,000 s with many merged sub-second intervals, formatting and re-parsing
    ``:g`` dropped 0.04 s on every merge so sum(phase.duration) drifted away from end - begin.
    """
    import sumolib

    proj = "+proj=utm +zone=32 +ellps=WGS84 +datum=WGS84 +units=m +no_defs"
    net_file = tmp_path / "net.net.xml"
    net_file.write_text(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<net version="1.20" junctionCornerDetail="5" limitTurnSpeed="5.50">
    <location netOffset="-566000.00,-5934000.00" convBoundary="0.00,0.00,100.00,100.00" origBoundary="9.9,53.5,10.1,53.6" projParameter="{proj}"/>
    <edge id="in" from="n0" to="j0" priority="1"><lane id="in_0" index="0" allow="passenger" speed="13.89" length="50.0" shape="0.0,0.0 50.0,0.0"/></edge>
    <edge id="out" from="j0" to="n1" priority="1"><lane id="out_0" index="0" allow="passenger" speed="13.89" length="50.0" shape="50.0,0.0 100.0,0.0"/></edge>
    <tlLogic id="j0" type="static" programID="0" offset="0"><phase duration="90" state="G"/></tlLogic>
    <junction id="n0" type="dead_end" x="0.0" y="0.0" incLanes="" intLanes="" shape="0.0,0.0"/>
    <junction id="j0" type="traffic_light" x="50.0" y="0.0" incLanes="in_0" intLanes="" shape="50.0,0.0">
        <request index="0" response="0" foes="0" cont="0"/>
    </junction>
    <junction id="n1" type="dead_end" x="100.0" y="0.0" incLanes="out_0" intLanes="" shape="100.0,0.0"/>
    <connection from="in" to="out" fromLane="0" toLane="0" tl="j0" linkIndex="0" dir="s" state="O"/>
</net>
""",
        encoding="utf-8",
    )
    snet = sumolib.net.readNet(str(net_file), withInternal=False)
    lon, lat = snet.convertXY2LonLat(50.0, 0.0)
    moves = tmp_path / "moves.csv"
    moves.write_text(
        "intersection,lane,lon,lat,heading_deg,exit_lon,exit_lat,exit_heading_deg,signal_group\n"
        f"1,L1,{lon:.8f},{lat:.8f},90.0,{lon:.8f},{lat:.8f},90.0,K1\n",
        encoding="utf-8",
    )
    states = tmp_path / "states.csv"
    states.write_text(
        "intersection,signal_group,time_s,state\n"
        "1,K1,0,G\n"
        "1,K1,100000.04,r\n"
        "1,K1,100010.0,G\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    report = observed_signals.observed_programs(
        net_file=net_file, movements_csv=moves, states_csv=states, output_dir=out, begin=0.0, end=120000.0
    )
    assert report["status"] == "measured"
    root = ET.parse(out / "observed-signals.add.xml").getroot()
    durations = [float(p.get("duration", "0")) for p in root.findall(".//phase")]
    assert math.isclose(sum(durations), 120000.0, abs_tol=1e-6)
    assert math.isclose(durations[0], 100000.04, abs_tol=1e-6)


# ---------------------------------------------------------------------------
# 3. Hypothesis property tests: lane_movements & bind_lane_detectors
# ---------------------------------------------------------------------------


@given(
    a=st.floats(-720.0, 720.0, allow_nan=False, allow_infinity=False),
    b=st.floats(-720.0, 720.0, allow_nan=False, allow_infinity=False),
)
def test_property_heading_angle_apart_invariants(a: float, b: float) -> None:
    d_ab = lane_movements._apart(a, b)
    d_ba = lane_movements._apart(b, a)
    assert 0.0 <= d_ab <= 180.0
    assert math.isclose(d_ab, d_ba, abs_tol=1e-9)
    assert math.isclose(lane_movements._apart(a + 360.0, b), d_ab, abs_tol=1e-9)
    assert math.isclose(lane_movements._apart(a, a), 0.0, abs_tol=1e-9)


class _StubNode:
    def __init__(self, nid: str, ntype: str, inc: int) -> None:
        self._id, self._type, self._inc = nid, ntype, [None] * inc

    def getID(self) -> str:
        return self._id

    def getType(self) -> str:
        return self._type

    def getIncoming(self) -> list[Any]:
        return self._inc


class _StubEdge:
    def __init__(self, eid: str, shape: list[tuple[float, float]], to_node: _StubNode) -> None:
        self._id, self._shape, self._to = eid, shape, to_node

    def getID(self) -> str:
        return self._id

    def allows(self, cls: str) -> bool:
        return cls == "passenger"

    def getShape(self) -> list[tuple[float, float]]:
        return self._shape

    def getToNode(self) -> _StubNode:
        return self._to


class _StubNet:
    def __init__(self, edges: list[_StubEdge]) -> None:
        self._edges = edges

    def getEdges(self) -> list[_StubEdge]:
        return self._edges

    def convertLonLat2XY(self, lon: float, lat: float) -> tuple[float, float]:
        return (lon, lat)


@given(
    edge_coords=st.lists(
        st.tuples(
            st.floats(-120.0, 120.0, allow_nan=False),
            st.floats(-120.0, 120.0, allow_nan=False),
            st.floats(0.0, 359.9, allow_nan=False),
        ),
        min_size=1,
        max_size=25,
    ),
    move_coords=st.lists(
        st.tuples(
            st.floats(-120.0, 120.0, allow_nan=False),
            st.floats(-120.0, 120.0, allow_nan=False),
            st.floats(0.0, 359.9, allow_nan=False),
        ),
        min_size=1,
        max_size=25,
    ),
)
@settings(max_examples=60, deadline=None)
def test_property_bind_lanes_grid_matches_bruteforce_oracle(
    edge_coords: list[tuple[float, float, float]],
    move_coords: list[tuple[float, float, float]],
) -> None:
    edges = []
    for idx, (ex, ey, hdg) in enumerate(edge_coords):
        rad = math.radians(hdg)
        bx, by = ex - 10.0 * math.sin(rad), ey - 10.0 * math.cos(rad)
        edges.append(_StubEdge(f"e{idx}", [(bx, by), (ex, ey)], _StubNode(f"j{idx}", "traffic_light", 2)))
    net = _StubNet(edges)
    movements = [
        {"intersection": "1", "lane": f"L{i}", "lon": mx, "lat": my, "heading_deg": mh}
        for i, (mx, my, mh) in enumerate(move_coords)
    ]

    bound, place, _of, seen = lane_movements.bind_lanes(net, movements)

    # Brute-force reference
    ends = [(e, e.getShape()[-1], lane_movements._heading(e.getShape()[-2], e.getShape()[-1])) for e in edges]
    oracle_seen: dict[tuple[str, str], str | None] = {}
    for row in movements:
        key = (row["intersection"], row["lane"])
        pt = (row["lon"], row["lat"])
        best = None
        for e, end, heading in ends:
            d = math.dist(end, pt)
            if d <= lane_movements.STOP_LINE_M and lane_movements._apart(heading, row["heading_deg"]) <= lane_movements.HEADING_DEG:
                if best is None or d < best[0]:
                    best = (d, e.getID())
        oracle_seen[key] = None if best is None else best[1]

    assert seen == oracle_seen
    for key, eid in seen.items():
        if eid is not None:
            assert key in bound[eid]


def test_bug_bind_lane_detectors_beside_undetected_lane_and_counts_first(tmp_path: Path) -> None:
    """Regression tests for 4 bugs fixed in bind_lane_detectors:
    1. A detector beside an UNDETECTED observed lane of an edge must still disqualify other detectors on that edge.
    2. Second detector on the same lane breaks ties on exact float distance and clears lane_index/pos.
    3. Duplicate detector_id rows must not inflate detectors.csv beyond bound_detectors.
    4. Unbound detector count rows with earlier timestamps must not shift `first` bucket alignment.
    """
    import sumolib

    proj = "+proj=utm +zone=32 +ellps=WGS84 +datum=WGS84 +units=m +no_defs"
    net_file = tmp_path / "net.net.xml"
    net_file.write_text(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<net version="1.20" junctionCornerDetail="5" limitTurnSpeed="5.50">
    <location netOffset="-566000.00,-5934000.00" convBoundary="0.00,0.00,200.00,200.00" origBoundary="9.9,53.5,10.1,53.6" projParameter="{proj}"/>
    <edge id="e1" from="n0" to="j0" priority="1">
        <lane id="e1_0" index="0" allow="passenger" speed="13.89" length="50.0" shape="0.0,-1.6 50.0,-1.6"/>
        <lane id="e1_1" index="1" allow="passenger" speed="13.89" length="50.0" shape="0.0,1.6 50.0,1.6"/>
    </edge>
    <edge id="e2" from="n2" to="j1" priority="1">
        <lane id="e2_0" index="0" allow="passenger" speed="13.89" length="50.0" shape="100.0,0.0 150.0,0.0"/>
    </edge>
    <edge id="out0" from="j0" to="n1" priority="1"><lane id="out0_0" index="0" allow="passenger" speed="13.89" length="50.0" shape="50.0,0.0 100.0,0.0"/></edge>
    <edge id="out1" from="j1" to="n3" priority="1"><lane id="out1_0" index="0" allow="passenger" speed="13.89" length="50.0" shape="150.0,0.0 200.0,0.0"/></edge>
    <junction id="n0" type="dead_end" x="0.0" y="0.0" incLanes="" intLanes="" shape="0.0,0.0"/>
    <junction id="j0" type="traffic_light" x="50.0" y="0.0" incLanes="e1_0 e1_1" intLanes="" shape="50.0,0.0"/>
    <junction id="n1" type="dead_end" x="100.0" y="0.0" incLanes="out0_0" intLanes="" shape="100.0,0.0"/>
    <junction id="n2" type="dead_end" x="100.0" y="0.0" incLanes="" intLanes="" shape="100.0,0.0"/>
    <junction id="j1" type="traffic_light" x="150.0" y="0.0" incLanes="e2_0" intLanes="" shape="150.0,0.0"/>
    <junction id="n3" type="dead_end" x="200.0" y="0.0" incLanes="out1_0" intLanes="" shape="200.0,0.0"/>
    <connection from="e1" to="out0" fromLane="0" toLane="0" dir="s" state="M"/>
    <connection from="e1" to="out0" fromLane="1" toLane="0" dir="s" state="M"/>
    <connection from="e2" to="out1" fromLane="0" toLane="0" dir="s" state="M"/>
</net>
""",
        encoding="utf-8",
    )
    snet = sumolib.net.readNet(str(net_file), withInternal=False)

    def ll(x: float, y: float) -> str:
        lo, la = snet.convertXY2LonLat(x, y)
        return f"{lo:.8f},{la:.8f}"

    moves = tmp_path / "moves.csv"
    moves.write_text(
        "intersection,lane,lon,lat,heading_deg,exit_lon,exit_lat,exit_heading_deg\n"
        f"1,L1,{ll(50.0, -1.6)},90.0,{ll(60.0, 0.0)},90.0\n"
        f"1,L2,{ll(50.0, 1.6)},90.0,{ll(60.0, 0.0)},90.0\n"
        f"2,L1,{ll(150.0, 0.0)},90.0,{ll(160.0, 0.0)},90.0\n",
        encoding="utf-8",
    )
    # Intersection 1: d1 is on L1 (0m), L2 has NO detector, d_beside sits 4.0m beside L2!
    # Intersection 2: a_far (0.14m -> "0.1") has lexicographically smaller ID than z_near (0.06m -> "0.1")!
    dets = tmp_path / "dets.csv"
    dets.write_text(
        "detector_id,intersection,lon,lat\n"
        f"d1,1,{ll(50.0, -1.6)}\n"
        f"d_beside,1,{ll(50.0, 5.6)}\n"
        f"a_far,2,{ll(150.0, 0.14)}\n"
        f"z_near,2,{ll(150.0, 0.06)}\n",
        encoding="utf-8",
    )
    # Counts: unbound detector d1 starts at 300s (off 900s boundary); bound z_near has 0, 300, 600 (1 full 900s block).
    counts = tmp_path / "counts.csv"
    counts.write_text(
        "detector_id,begin,end,count\n"
        "d1,150,450,99\n"
        "z_near,0,300,10\n"
        "z_near,300,600,20\n"
        "z_near,600,900,30\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    rep = lane_movements.bind_lane_detectors(
        net_file=net_file, detectors_csv=dets, movements_csv=moves, output_dir=out, counts_csv=counts, interval_s=900
    )
    assert rep["status"] == "measured"
    rows = {r["detector_id"]: r for r in csv.DictReader((out / "lane-detectors.csv").open())}
    # Bug 1d fixed: d1 disqualified even though d_beside was nearest to undetected L2
    assert rows["d1"]["state"] == "edge_with_a_detector_beside_its_lanes"
    assert rows["d1"]["lane_index"] == ""
    # Bug 1a/1b fixed: z_near (0.06m) beats a_far (0.14m), and a_far has cleared lane_index/pos
    assert rows["z_near"]["state"] == "lane"
    assert rows["a_far"]["state"] == "second_detector_on_the_lane"
    assert rows["a_far"]["lane_index"] == ""
    assert rows["a_far"]["pos"] == ""
    # Bug 2 fixed: z_near's 0..900 block is NOT shifted by unbound d1's begin=150!
    bound_counts = list(csv.DictReader((out / "counts.csv").open()))
    assert bound_counts == [{"detector_id": "z_near", "begin": "0", "end": "900", "count": "60"}]


# ---------------------------------------------------------------------------
# 4. Hypothesis property tests: surface_overlap_audit spatial grid equivalence
# ---------------------------------------------------------------------------


@given(
    boxes=st.lists(
        st.tuples(
            st.floats(-150.0, 150.0, allow_nan=False),
            st.floats(-150.0, 150.0, allow_nan=False),
            st.floats(1.0, 80.0, allow_nan=False),
            st.floats(1.0, 80.0, allow_nan=False),
        ),
        min_size=2,
        max_size=15,
    )
)
@settings(max_examples=60, deadline=None)
def test_property_surface_overlap_grid_matches_bruteforce(boxes: list[tuple[float, float, float, float]]) -> None:
    junctions = {}
    for i, (x, y, w, h) in enumerate(boxes):
        junctions[f"j{i:02d}"] = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]

    got = surface_overlap_audit._junction_overlap_findings(junctions, minimum_overlap_area_m2=0.01)

    # Brute-force reference without spatial grid
    ids = sorted(junctions)
    oracle = []
    for i, a in enumerate(ids):
        ax0, ay0, ax1, ay1 = surface_overlap_audit._bbox(junctions[a])
        for b in ids[i + 1 :]:
            bx0, by0, bx1, by1 = surface_overlap_audit._bbox(junctions[b])
            ox = min(ax1, bx1) - max(ax0, bx0)
            oy = min(ay1, by1) - max(ay0, by0)
            if ox > 0 and oy > 0 and ox * oy > 0.01:
                oracle.append({"first_junction_id": a, "second_junction_id": b, "overlap_area_m2": round(ox * oy, 6)})

    assert len(got) == len(oracle)
    for g, o in zip(got, oracle, strict=True):
        assert g["first_junction_id"] == o["first_junction_id"]
        assert g["second_junction_id"] == o["second_junction_id"]
        assert math.isclose(g["overlap_area_m2"], o["overlap_area_m2"], rel_tol=1e-6, abs_tol=1e-5)


# ---------------------------------------------------------------------------
# 5. Hypothesis property tests: twin_metrics & twin_capacity invariants
# ---------------------------------------------------------------------------


@given(
    obs=st.lists(st.floats(0.0, 5000.0, allow_nan=False, allow_subnormal=False), min_size=1, max_size=30),
    sim=st.lists(st.floats(0.0, 5000.0, allow_nan=False, allow_subnormal=False), min_size=1, max_size=30),
)
@settings(max_examples=80, deadline=None)
def test_property_twin_metrics_theil_never_negative_and_sums_to_one(
    obs: list[float], sim: list[float]
) -> None:
    n = min(len(obs), len(sim))
    # Test both arbitrary (uncorrelated / negatively correlated) and perfectly collinear pairs
    for pair_set in (
        [(f"d{i % 3}", i * 900, obs[i], sim[i]) for i in range(n)],
        [(f"d{i % 3}", i * 900, obs[i], obs[i] * 1.3 + 5.0) for i in range(n)],
    ):
        m = twin_metrics.count_metrics(pair_set, interval_s=900)
        assert m["GEH_basis"] == "hourly_flow"
        if m["theil_U"] is not None:
            assert 0.0 <= m["theil_U"] <= 1.0 + 1e-12
        if m["U_C"] is not None:
            assert m["U_M"] >= 0.0
            assert m["U_S"] >= 0.0
            assert m["U_C"] >= 0.0
            scale = max(1.0, m["observed_mean"], m["simulated_total"] / m["bins"])
            if m["RMSE"] > 1e-5 * scale:
                assert math.isclose(m["U_M"] + m["U_S"] + m["U_C"], 1.0, abs_tol=1e-6)


@given(
    missing_idx=st.integers(min_value=0, max_value=3),
    counts=st.lists(st.floats(0.0, 500.0, allow_nan=False), min_size=4, max_size=4),
)
def test_property_aggregate_drops_blocks_with_any_unknown_interval(missing_idx: int, counts: list[float]) -> None:
    """Property test for PR #33 bug 248c839a: missing detector interval is unknown, never zero."""
    full_pairs = [("d1", i * 900, counts[i], counts[i]) for i in range(4)]
    gapped = [row for i, row in enumerate(full_pairs) if i != missing_idx]
    assert len(twin_metrics.aggregate(full_pairs, begin=0, width_s=3600, interval_s=900)) == 1
    assert twin_metrics.aggregate(gapped, begin=0, width_s=3600, interval_s=900) == []


def test_bug_twin_metrics_rejects_nonpositive_intervals() -> None:
    with pytest.raises(ValueError):
        twin_metrics.count_metrics([("d1", 0, 10.0, 10.0)], interval_s=0)
    with pytest.raises(ValueError):
        twin_metrics.aggregate([("d1", 0, 10.0, 10.0)], begin=0, width_s=0, interval_s=900)
    with pytest.raises(ValueError):
        twin_metrics.scorecard([("d1", 0, 10.0, 10.0)], begin=100, end=100, interval_s=900)


@given(
    phases=st.lists(
        st.tuples(
            st.floats(1.0, 60.0, allow_nan=False),
            st.floats(0.0, 1.0, allow_nan=False),
            st.floats(1.0, 2.0, allow_nan=False),
            st.sampled_from(["G", "g", "r", "y"]),
            st.sampled_from(["G", "g", "r", "y"]),
        ),
        min_size=1,
        max_size=10,
    )
)
def test_property_green_shares_bounds_and_negative_link_index_ignored(
    phases: list[tuple[float, float, float, str, str]],
) -> None:
    phase_dicts = [
        {"state": f"{s0}{s1}", "duration": d, "min": d * lo_f, "max": d * hi_f}
        for d, lo_f, hi_f, s0, s1 in phases
    ]
    written, largest = twin_capacity.green_shares(phase_dicts, {0})
    assert 0.0 <= written <= largest + 1e-12 <= 1.0 + 1e-12
    # Bug 6c: uncontrolled linkIndex = -1 must NEVER read state[-1]
    assert twin_capacity.green_shares(phase_dicts, {-1}) == (0.0, 0.0)


@dataclass
class _FakeLane:
    idx: int
    car: bool = True

    def getIndex(self) -> int:
        return self.idx

    def allows(self, cls: str) -> bool:
        return self.car and cls == "passenger"


class _FakeContEdge:
    def __init__(self, eid: str, length: float, lanes: int, to_node: str) -> None:
        self._id, self._len = eid, length
        self._lanes = [_FakeLane(i) for i in range(lanes)]
        self._out: dict[_FakeContEdge, list[Any]] = {}
        self._to = _StubNode(to_node, "priority", 1)

    def getID(self) -> str:
        return self._id

    def getLength(self) -> float:
        return self._len

    def getLanes(self) -> list[_FakeLane]:
        return self._lanes

    def getOutgoing(self) -> dict[_FakeContEdge, list[Any]]:
        return self._out

    def getToNode(self) -> _StubNode:
        return self._to


class _FakeConn:
    def __init__(self, fl: _FakeLane, tl: _FakeLane) -> None:
        self._fl, self._tl = fl, tl

    def getFromLane(self) -> _FakeLane:
        return self._fl

    def getToLane(self) -> _FakeLane:
        return self._tl


class _FakeContNet:
    def __init__(self, edges: list[_FakeContEdge]) -> None:
        self._by_id = {e.getID(): e for e in edges}

    def hasEdge(self, eid: str) -> bool:
        return eid in self._by_id

    def getEdge(self, eid: str) -> _FakeContEdge:
        return self._by_id[eid]


def test_bug_lane_continuity_fanout_dead_lane_and_looped_route_share() -> None:
    """Regression tests for bugs 6a & 6b in twin_capacity.lane_continuity:
    - Dead lane + single-lane fan-out (lane 0 -> lanes 0,1; lane 1 dead) MUST report 1 through lane.
    - Looped routes revisiting an edge MUST NOT produce share_of_its_vehicles > 1.0.
    """
    e0 = _FakeContEdge("e0", 80.0, 2, "j1")
    e1 = _FakeContEdge("e1", 20.0, 2, "j2")
    e2 = _FakeContEdge("e2", 80.0, 2, "j3")
    # e0 lane 0 fans out to BOTH lanes of e1, while e0 lane 1 is DEAD!
    e0._out[e1] = [_FakeConn(e0._lanes[0], e1._lanes[0]), _FakeConn(e0._lanes[0], e1._lanes[1])]
    e1._out[e2] = [_FakeConn(e1._lanes[0], e2._lanes[0]), _FakeConn(e1._lanes[1], e2._lanes[1])]
    net = _FakeContNet([e0, e1, e2])

    # Looped route visits e2 twice after e0
    rep = twin_capacity.lane_continuity(net, [("e0", "e1", "e2", "e1", "e2")], {"e0"})
    assert rep["chains_with_fewer_lanes_through"] == 1
    chain = rep["chains"][0]
    assert chain["lanes_that_carry_through"] == 1
    assert chain["share_of_its_vehicles"] <= 1.0


# ---------------------------------------------------------------------------
# 6. Bug property tests: plain_network, reference UTM +south / 3D shapes,
#    aerial_junctions path traversal, osm_access permissions
# ---------------------------------------------------------------------------


def test_bug_plain_network_xml_escaped_turn_and_generator_edge_patches(tmp_path: Path) -> None:
    con = tmp_path / "in.con.xml"
    con.write_text(
        '<connections>\n'
        '    <connection from="a&amp;b" to="c&amp;d" fromLane="0" toLane="0"/>\n'
        '    <connection from="a&amp;b" to="c&amp;d" fromLane="1" toLane="1" allow="bicycle"/>\n'
        '</connections>\n',
        encoding="utf-8",
    )
    out = tmp_path / "out.con.xml"
    rep = plain_network.remove_passenger_turns(con, out, [("a&b", "c&d")])
    assert rep["removed_row_count"] == 1
    assert rep["kept_rows_for_other_classes"] == 1

    # Generator edge_patches must not be exhausted before compile_command
    nod = tmp_path / "x.nod.xml"
    edg = tmp_path / "x.edg.xml"
    patch = tmp_path / "w.edg.xml"
    for p in (nod, edg, patch):
        p.write_text("<x/>", encoding="utf-8")
    seen_cmd: list[list[str]] = []

    def fake_runner(cmd: list[str], **_kw: Any) -> dict[str, Any]:
        seen_cmd.append(cmd)
        (tmp_path / "out.net.xml").write_text("<net/>", encoding="utf-8")
        return {"returncode": 0, "stderr": ""}

    res = plain_network.compile_plain(
        netconvert="netconvert",
        plain={"nodes": nod, "edges": edg, "connections": out},
        net_file=tmp_path / "out.net.xml",
        edge_patches=(p for p in [patch]),
        command_runner=fake_runner,
    )
    assert res["status"] == "pass"
    assert str(patch) in seen_cmd[0][seen_cmd[0].index("--edge-files") + 1]
    assert len(res["inputs"]["edge_patches"]) == 1


def test_bug_reference_utm_southern_hemisphere_and_3d_shapes() -> None:
    # Bug 8: +south UTM must produce negative latitude (e.g., Sydney ~ -33.86)
    root = ET.fromstring(
        '<net><location netOffset="0.0,0.0" convBoundary="0,0,1,1" origBoundary="0,0,1,1" '
        'projParameter="+proj=utm +zone=56 +south +ellps=WGS84 +datum=WGS84 +units=m +no_defs"/></net>'
    )
    conv_h = reference_hierarchy._coordinate_converter(root)
    conv_j = reference_join_audit._coordinate_converter(root, Path("unused.net.xml"))
    assert conv_h is not None and conv_j is not None
    lat_h, lon_h = conv_h(334000.0, 6252000.0)
    lat_j, lon_j = conv_j(334000.0, 6252000.0)
    assert -34.5 < lat_h < -33.0 and 150.5 < lon_h < 152.0
    assert math.isclose(lat_h, lat_j, abs_tol=1e-9)
    assert math.isclose(lon_h, lon_j, abs_tol=1e-9)

    # Bug 9: 3D x,y,z shapes must not be silently dropped
    pts = reference_hierarchy._parse_shape("1.0,2.0,3.5 4.0,5.0,6.5")
    assert pts == [(1.0, 2.0), (4.0, 5.0)]


def test_bug_aerial_junctions_rejects_backslash_traversal_and_degenerate_bbox(tmp_path: Path) -> None:
    net = tmp_path / "n.net.xml"
    net.write_text("<net/>", encoding="utf-8")
    edits = tmp_path / "edits.json"
    edits.write_text(
        '{"schema": "astra.aerial-edits/v1", "net_file": "n.net.xml", "edits": [{"id": "a\\\\..\\\\evil"}]}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        aerial_junctions.apply_aerial_edits(edits_file=edits, output_dir=tmp_path / "out")

    img = tmp_path / "tile.png"
    img.write_bytes(b"")
    with pytest.raises(ValueError, match="east > west"):
        aerial_junctions._crop({"path": str(img), "bbox": [10.0, 0.0, 10.0, 10.0]}, (10.0, 0.0, 10.0, 10.0), (10, 10), lambda _: b"")


@given(
    classes=st.lists(st.sampled_from(sorted(SUMO_VEHICLE_CLASSES)), max_size=10),
)
def test_property_osm_access_permission_set_complementarity(classes: list[str]) -> None:
    universe = _permission_set({})
    text = " ".join(classes)
    allowed = _permission_set({"allow": text})
    disallowed = _permission_set({"disallow": text})
    assert allowed <= universe
    assert disallowed <= universe
    if classes:
        assert allowed | disallowed == universe
        assert allowed & disallowed == set()
        assert _permission_set({"allow": " ".join(sorted(allowed))}) == allowed
    else:
        assert disallowed == universe


# ---------------------------------------------------------------------------
# 7. Adversarial review counterexample regressions (Pro + Flash audit)
# ---------------------------------------------------------------------------


def test_review_surface_overlap_lazy_segment_error_and_nested_elements(tmp_path: Path) -> None:
    """Counterexamples from adversarial review:
    1. Segment with dx^2+dy^2 > 1e-18 but hypot(dx, dy) <= 1e-9 must be caught as invalid_external_lane_geometry
       both when no non-owner junction is near AND when one overlaps (never aborting the whole audit).
    2. Nested <junction> inside <taz> must be ignored (only direct children of <net> are audited).
    """
    tiny = "0,0 7.071067811865467e-10,7.071067811865485e-10"
    net_a = tmp_path / "tiny_no_overlap.net.xml"
    net_a.write_text(
        f"""<net version="1.20">
  <junction id="j0" type="priority" x="0" y="0" shape="0,0 2,0 2,2 0,2"/>
  <junction id="j1" type="priority" x="100" y="0" shape="100,0 102,0 102,2 100,2"/>
  <edge id="e0" from="j0" to="j1"><lane id="e0_0" index="0" shape="{tiny}"/></edge>
</net>""",
        encoding="utf-8",
    )
    rep_a = surface_overlap_audit.audit_sumo_lane_junction_surface_overlaps(net_a)
    assert rep_a["status"] == "fail"
    assert rep_a["geometry_error_count"] == 1
    assert rep_a.get("error") is None

    net_b = tmp_path / "tiny_with_overlap.net.xml"
    net_b.write_text(
        f"""<net version="1.20">
  <junction id="j0" type="priority" x="0" y="0" shape="-10,-10 -8,-10 -8,-8 -10,-8"/>
  <junction id="j1" type="priority" x="100" y="0" shape="100,0 102,0 102,2 100,2"/>
  <junction id="j_near" type="priority" x="0" y="0" shape="-1,-1 1,-1 1,1 -1,1"/>
  <edge id="e0" from="j0" to="j1"><lane id="e0_0" index="0" shape="{tiny}"/></edge>
</net>""",
        encoding="utf-8",
    )
    rep_b = surface_overlap_audit.audit_sumo_lane_junction_surface_overlaps(net_b)
    assert rep_b["status"] == "fail"
    assert rep_b["geometry_error_count"] == 1
    assert rep_b["audited_junction_count"] == 3
    assert rep_b.get("error") is None

    net_nested = tmp_path / "nested.net.xml"
    net_nested.write_text(
        """<net version="1.20">
  <taz id="t"><junction id="j_nested" type="priority" shape="0,0 2,0 2,2 0,2"/></taz>
  <junction id="j_top" type="priority" shape="0,0 2,0 2,2 0,2"/>
</net>""",
        encoding="utf-8",
    )
    rep_n = surface_overlap_audit.audit_sumo_lane_junction_surface_overlaps(net_nested)
    assert rep_n["status"] == "pass"
    assert rep_n["audited_junction_count"] == 1
    assert rep_n["junction_junction_overlap_count"] == 0


def test_review_surface_overlap_concave_and_oversized_grid() -> None:
    """Exercise concave L-shaped polygon triangulation and _BBoxGrid _oversized (>64 cells) fallback."""
    l_shape = [(0.0, 0.0), (10.0, 0.0), (10.0, 4.0), (4.0, 4.0), (4.0, 10.0), (0.0, 10.0)]
    giant = [(2.0, 2.0), (400.0, 2.0), (400.0, 400.0), (2.0, 400.0)]  # > 64 cells of 30 m
    findings = surface_overlap_audit._junction_overlap_findings(
        {"j_concave": l_shape, "j_giant": giant}, minimum_overlap_area_m2=0.01
    )
    assert len(findings) == 1
    # Overlap of L-shape (x in [0,10], y in [0,4] U x in [0,4], y in [4,10]) with [2,400]^2:
    # [2,10]x[2,4] = 16 + [2,4]x[4,10] = 12 => exact area = 28.0 m^2.
    assert math.isclose(findings[0]["overlap_area_m2"], 28.0, abs_tol=1e-4)


def test_review_bind_lanes_exact_stop_line_rounding_boundary() -> None:
    """Counterexample: (-1e-16, 0.0) to (30.0, 0.0) has dist == 30.0 but cells -1 and +1 (5x5 required)."""
    edge = _StubEdge("e0", [(-10.0, 0.0), (-1e-16, 0.0)], _StubNode("j0", "traffic_light", 2))
    net = _StubNet([edge])
    bound, _place, _of, seen = lane_movements.bind_lanes(
        net, [{"intersection": "1", "lane": "L0", "lon": 30.0, "lat": 0.0, "heading_deg": 90.0}]
    )
    assert seen[("1", "L0")] == "e0"
    assert ("1", "L0") in bound["e0"]


def test_review_bind_lane_detectors_out_of_reach_and_zero_interval(tmp_path: Path) -> None:
    """Counterexamples: out-of-reach nearest lane outside 3x3 cell window and interval_s=0."""
    import sumolib

    proj = "+proj=utm +zone=32 +ellps=WGS84 +datum=WGS84 +units=m +no_defs"
    net_file = tmp_path / "net.net.xml"
    net_file.write_text(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<net version="1.20" junctionCornerDetail="5" limitTurnSpeed="5.50">
    <location netOffset="-566000.00,-5934000.00" convBoundary="-50.00,-50.00,100.00,100.00" origBoundary="9.9,53.5,10.1,53.6" projParameter="{proj}"/>
    <edge id="e1" from="n0" to="j0" priority="1"><lane id="e1_0" index="0" allow="passenger" speed="13.89" length="50.0" shape="-50.0,0.0 0.0,0.0"/></edge>
    <edge id="out" from="j0" to="n1" priority="1"><lane id="out_0" index="0" allow="passenger" speed="13.89" length="50.0" shape="0.0,0.0 50.0,0.0"/></edge>
    <junction id="n0" type="dead_end" x="-50.0" y="0.0" incLanes="" intLanes="" shape="-50.0,0.0"/>
    <junction id="j0" type="traffic_light" x="0.0" y="0.0" incLanes="e1_0" intLanes="" shape="0.0,0.0"/>
    <junction id="n1" type="dead_end" x="50.0" y="0.0" incLanes="out_0" intLanes="" shape="50.0,0.0"/>
    <connection from="e1" to="out" fromLane="0" toLane="0" dir="s" state="M"/>
</net>
""",
        encoding="utf-8",
    )
    snet = sumolib.net.readNet(str(net_file), withInternal=False)

    def ll(x: float, y: float) -> str:
        lo, la = snet.convertXY2LonLat(x, y)
        return f"{lo:.8f},{la:.8f}"

    # No intersection column in detectors.csv -> exercises place_grid!
    # Detector at (0.5, 0.0): two far lanes at (25.0, 0.0) & (25.5, 0.0) (~24.5m), closer lane at (-9.5, 0.0) (10.0m).
    moves = tmp_path / "moves.csv"
    moves.write_text(
        "intersection,lane,lon,lat,heading_deg,exit_lon,exit_lat,exit_heading_deg\n"
        f"1,L_close,{ll(-9.5, 0.0)},90.0,{ll(10.0, 0.0)},90.0\n"
        f"1,L_far1,{ll(25.0, 0.0)},90.0,{ll(35.0, 0.0)},90.0\n"
        f"1,L_far2,{ll(25.5, 0.0)},90.0,{ll(35.0, 0.0)},90.0\n",
        encoding="utf-8",
    )
    dets = tmp_path / "dets.csv"
    dets.write_text(
        "detector_id,lon,lat\n"
        f"d_out,{ll(0.5, 0.0)}\n"
        f"d_in,{ll(-9.5, 0.0)}\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    lane_movements.bind_lane_detectors(net_file=net_file, detectors_csv=dets, movements_csv=moves, output_dir=out)
    rows = {r["detector_id"]: r for r in csv.DictReader((out / "lane-detectors.csv").open())}
    assert rows["d_out"]["state"] == "no_observed_lane_within_reach"
    assert rows["d_out"]["observed_lane"] == "L_close"
    assert rows["d_out"]["distance_m"] == "10.0"

    counts = tmp_path / "counts.csv"
    counts.write_text("detector_id,begin,end,count\nd_in,0,300,5\n", encoding="utf-8")
    with pytest.raises(ValueError, match="positive"):
        lane_movements.bind_lane_detectors(
            net_file=net_file, detectors_csv=dets, movements_csv=moves, output_dir=tmp_path / "out2",
            counts_csv=counts, interval_s=0,
        )


def test_review_observed_signals_blank_lines_and_nan_time(tmp_path: Path) -> None:
    f = tmp_path / "states.csv"
    f.write_text("intersection,signal_group,time_s,state\n\n1,K1,0,G\n\n1,K1,10,r\n\n", encoding="utf-8")
    got = observed_signals.read_states(f)
    assert got == {("1", "K1"): [(0.0, "G"), (10.0, "r")]}

    f_nan = tmp_path / "nan.csv"
    f_nan.write_text("intersection,signal_group,time_s,state\n1,K1,nan,G\n", encoding="utf-8")
    with pytest.raises(ValueError, match="finite"):
        observed_signals.read_states(f_nan)


def test_review_lane_continuity_multihop_fanout_and_later_dead_lane() -> None:
    """Counterexamples A & B from adversarial review: 2-hop fanout + later dead lane."""
    # Counterexample A: e0 (2 lanes) -> e1 (3 lanes, short) -> e2 (2 lanes); e0.0->{e1.0,e1.1}->{e2.0,e2.1}, e0.1->e1.2->dead
    e0 = _FakeContEdge("e0", 80.0, 2, "j1")
    e1 = _FakeContEdge("e1", 20.0, 3, "j2")
    e2 = _FakeContEdge("e2", 80.0, 2, "j3")
    e0._out[e1] = [_FakeConn(e0._lanes[0], e1._lanes[0]), _FakeConn(e0._lanes[0], e1._lanes[1]), _FakeConn(e0._lanes[1], e1._lanes[2])]
    e1._out[e2] = [_FakeConn(e1._lanes[0], e2._lanes[0]), _FakeConn(e1._lanes[1], e2._lanes[1])]
    rep_a = twin_capacity.lane_continuity(_FakeContNet([e0, e1, e2]), [("e0", "e1", "e2")], {"e0"})
    assert rep_a["chains_with_fewer_lanes_through"] == 1
    assert rep_a["chains"][0]["lanes_that_carry_through"] == 1
    assert rep_a["chains"][0]["at_junction"] == "j2"


def test_review_digital_twin_mapping_boundary_and_nonfinite_max_distance(tmp_path: Path) -> None:
    """Counterexamples: exact max_distance_m float rounding & max_distance_m=inf/nan."""
    from astra_sumo.core import digital_twin_mapping as dtm
    from astra_sumo.core.digital_twin import MapLane

    net_file = tmp_path / "m.net.xml"
    x1 = math.nextafter(-50.0, -math.inf)
    net_file.write_text(
        f"""<net version="1.20">
  <location netOffset="0,0" convBoundary="-100,-100,100,100" origBoundary="-100,-100,100,100" projParameter="!"/>
  <edge id="e1" from="n0" to="n1" priority="1">
    <lane id="e1_0" index="0" allow="passenger" speed="13.89" length="10.0" shape="{x1!r},-5.0 {x1!r},5.0"/>
  </edge>
  <junction id="n0" type="dead_end" x="{x1!r}" y="-5.0" incLanes="" intLanes="" shape="{x1!r},-5.0"/>
  <junction id="n1" type="dead_end" x="{x1!r}" y="5.0" incLanes="e1_0" intLanes="" shape="{x1!r},5.0"/>
</net>""",
        encoding="utf-8",
    )
    anchor_x = -3.552713678800501e-15
    # For ingress lanes, points_m runs away from the stop line so heading points from points[1] -> points[0] (north).
    ml = MapLane(
        node_id="1", lane_id="1", lane_type="vehicle", ingress_approach="1", egress_approach="",
        ref_longitude=0.0, ref_latitude=0.0, points_m=((anchor_x, 0.0), (anchor_x, -5.0)),
    )
    shapes = {("1", "1"): ((anchor_x, 0.0), (anchor_x, -5.0))}
    b_exact = dtm.bind_map_lanes_to_network(net_file, [ml], max_distance_m=50.0, lane_shapes=shapes)
    assert b_exact[0].sumo_lane == "e1_0"
    b_inf = dtm.bind_map_lanes_to_network(net_file, [ml], max_distance_m=math.inf, lane_shapes=shapes)
    assert b_inf[0].sumo_lane == "e1_0"
    b_nan = dtm.bind_map_lanes_to_network(net_file, [ml], max_distance_m=math.nan, lane_shapes=shapes)
    assert b_nan[0].sumo_lane == ""


def test_review_map_review_location_order_nested_and_truncated_xml(tmp_path: Path) -> None:
    from astra_sumo.core import map_review

    proj = "+proj=utm +zone=32 +ellps=WGS84 +datum=WGS84 +units=m +no_defs"
    after_j = tmp_path / "after_j.net.xml"
    after_j.write_text(
        f'<net version="1.20"><junction id="a" type="dead_end" x="0" y="0" incLanes="" intLanes="" shape="0,0"/>'
        f'<location netOffset="0,0" convBoundary="0,0,1,1" origBoundary="0,0,1,1" projParameter="{proj}"/></net>',
        encoding="utf-8",
    )
    conv, status = map_review._coordinate_converter(after_j)
    assert conv is not None and status == "wgs84_from_sumo_projection"

    broken = tmp_path / "broken.net.xml"
    broken.write_text(
        f'<net version="1.20"><location netOffset="0,0" convBoundary="0,0,1,1" origBoundary="0,0,1,1" projParameter="{proj}"/><edge>BROKEN',
        encoding="utf-8",
    )
    conv_b, status_b = map_review._coordinate_converter(broken)
    assert conv_b is None and status_b == "source_net_invalid:ParseError"

    nested = tmp_path / "nested.net.xml"
    nested.write_text(
        f'<net version="1.20"><custom><location netOffset="0,0" convBoundary="0,0,1,1" origBoundary="0,0,1,1" projParameter="{proj}"/></custom></net>',
        encoding="utf-8",
    )
    conv_n, status_n = map_review._coordinate_converter(nested)
    assert conv_n is None and status_n == "unavailable_no_geo_projection"


def test_review_misc_fixes_south_kv_3d_nan_single_quotes_and_aerial_id(tmp_path: Path) -> None:
    # +south=True / +south=1
    root = ET.fromstring(
        '<net><location netOffset="0.0,0.0" convBoundary="0,0,1,1" origBoundary="0,0,1,1" '
        'projParameter="+proj=utm +zone=56 +south=True +ellps=WGS84 +datum=WGS84 +units=m +no_defs"/></net>'
    )
    lat_h, _ = reference_hierarchy._coordinate_converter(root)(334000.0, 6252000.0)
    lat_j, _ = reference_join_audit._coordinate_converter(root, Path("unused.net.xml"))(334000.0, 6252000.0)
    assert -34.5 < lat_h < -33.0 and math.isclose(lat_h, lat_j, abs_tol=1e-9)

    # Malformed 3D point rejected, valid 2D/3D accepted
    assert reference_hierarchy._parse_shape("1,2,bad_z 3,4,5 6,7,8,9 nan,1 10,20") == [(3.0, 4.0), (10.0, 20.0)]

    # NaN guards in twin_metrics
    with pytest.raises(ValueError):
        twin_metrics.scorecard([("d1", 0, 1.0, 1.0)], begin=0, end=float("nan"), interval_s=900)  # type: ignore[arg-type]

    # Single-quoted XML attributes in plain_network
    con = tmp_path / "sq.con.xml"
    con.write_text("<connections>\n    <connection from='a&amp;b' to='c' fromLane='0' toLane='0'/>\n</connections>\n", encoding="utf-8")
    rep = plain_network.remove_passenger_turns(con, tmp_path / "sq_out.con.xml", [("a&b", "c")])
    assert rep["removed_row_count"] == 1

    # aerial_junctions allows "a..b" (no path separator) and rejects infinite bbox
    net = tmp_path / "n.net.xml"
    net.write_text("<net/>", encoding="utf-8")
    edits = tmp_path / "edits.json"
    edits.write_text(
        '{"schema": "astra.aerial-edits/v1", "net_file": "n.net.xml", "edits": '
        '[{"id": "a..b", "junction": "j", "image": "missing.png", "confidence": 0.9, "operation": "set_lane_count", "params": {}}]}',
        encoding="utf-8",
    )
    res = aerial_junctions.apply_aerial_edits(edits_file=edits, output_dir=tmp_path / "ae_out")
    assert res["status"] == "no_effect" and res["left_out"][0]["id"] == "a..b"
    img = tmp_path / "tile.png"
    img.write_bytes(b"")
    with pytest.raises(ValueError, match="finite"):
        aerial_junctions._crop({"path": str(img), "bbox": [-math.inf, 0.0, math.inf, 10.0]}, (0.0, 0.0, 1.0, 1.0), (10, 10), lambda _: b"")
