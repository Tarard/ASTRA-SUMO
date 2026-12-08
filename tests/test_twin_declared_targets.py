"""Declared target deltas of fragility-fix Build goals (twin/declared_targets.py, goal.create_build_goal(declared=)):
derivation, application, lint, the model-justified merge slot and the frozen goal block. No test starts SUMO; the
store-backed checks read the real F2 goal, candidates and gate profile (skipped when the fragility store is absent)."""

from __future__ import annotations

import copy
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
STORE = Path(r"E:\twin-store\fragility")
LOCATION = '<location netOffset="0.00,0.00" convBoundary="-100,-100,100,100" origBoundary="-100,-100,100,100" ' \
           'projParameter="!"/>'
SCOPE = {"mutable_junction_ids": ["J0"],
         "mutable_edge_ids": ["E_in", "E_out", "N_in", "N_out", "S_in", "S_out", "W_in", "W_out"]}
DELETE = {"operation": "delete_lane_connection", "params": {"from": "W_in", "fromLane": 1, "to": "E_out", "toLane": 1}}
ADD = {"operation": "add_lane_connection", "params": {"from": "W_in", "fromLane": 1, "to": "N_out", "toLane": 2}}


def _derived(*ops: dict) -> dict:
    return {"method": "test", "steps": [{"candidate": f"T{index}", "op": op} for index, op in enumerate(ops)]}


def _without_link(root: ET.Element, from_lane: str, to_lane: str) -> ET.Element:
    """``root`` without one controlled connection, later link indices shifted down and the programs rewritten, as
    netconvert renumbers them."""
    result = copy.deepcopy(root)
    gone = next(row for row in result.findall("connection")
                if f"{row.get('from')}_{row.get('fromLane')}" == from_lane
                and f"{row.get('to')}_{row.get('toLane')}" == to_lane)
    index = int(gone.get("linkIndex"))
    result.remove(gone)
    for row in result.findall("connection"):
        if row.get("tl") and int(row.get("linkIndex")) > index:
            row.set("linkIndex", str(int(row.get("linkIndex")) - 1))
    for phase in result.iter("phase"):
        state = phase.get("state")
        phase.set("state", state[:index] + state[index + 1:])
    return result


def _edge_to(root: ET.Element) -> dict[str, str]:
    return {edge.get("id"): edge.get("to") for edge in root.findall("edge") if edge.get("function") is None}


def _reshaped(root: ET.Element) -> ET.Element:
    """``root`` with link W_in_1 -> E_out_1 removed and the internal lane of W_in_0 -> S_out_0 moved by 1 m north,
    0.5 m longer and slower, as a local re-derivation does to an untouched path."""
    result = _without_link(root, "W_in_1", "E_out_1")
    lane = next(lane for lane in result.iter("lane") if lane.get("id") == ":J0_0_0")
    lane.set("shape", " ".join(f"{float(x):.2f},{float(y) + 1:.2f}" for x, y in
                               (point.split(",") for point in lane.get("shape").split())))
    lane.set("length", f"{float(lane.get('length')) + 0.5:.2f}")
    lane.set("speed", f"{float(lane.get('speed')) - 1:.2f}")
    return result


@pytest.mark.skipif(not (STORE / "gate/F2/step1/profile/profile.full.json").is_file(),
                    reason="the fragility store E:\\twin-store\\fragility has no F2 gate profile")
def test_the_real_f2_profile_justifies_its_declared_merge():
    profile = json.loads((STORE / "gate/F2/step1/profile/profile.full.json").read_text(encoding="utf-8"))
    audit = next(check for check in profile["invariants"] if check["id"] == "INV-AUDIT")
    justified = profile["gate"]["justified_merges"]["candidate"]
    assert audit["pass"] and [row["finding"] for row in justified] == [
        "connection_mode:destination_lane_merge:603103444|73474895|0:1,2"]
    assert justified[0]["evidence"]["label"] == "model-justified (simulation fragility S01), no field evidence"
    assert profile["gate"]["G0"] == "pass" and profile["V"]["cand"] == [0, 0, 0, 0, 0.0]
    assert profile["source_dirty"] is True and "Declared targets (fragility_fix)" in profile["claim"]
    assert "V = 0 holds by construction" in profile["claim"] and "twin-layer exemption" in profile["claim"]
