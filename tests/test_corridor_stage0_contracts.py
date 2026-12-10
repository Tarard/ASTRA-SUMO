from __future__ import annotations

from pathlib import Path


from astra_sumo.corridor.enums import (
    FindingSeverity,
)
from astra_sumo.corridor.evidence import (
    Finding,
)
from astra_sumo.corridor.ids import (
    canonical_json_bytes,
    make_approach_id,
    make_boundary_port_id,
    make_lane_role_id,
    make_movement_id,
    make_physical_cell_id,
    stable_id,
)


SHA_A = "a" * 64
SHA_B = "b" * 64
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _semantic_fixture() -> dict[str, str]:
    port_a = make_boundary_port_id(
        source_anchor_refs=("osm-way/1",),
        source_geometry_sha256=SHA_A,
        lane_semantic_keys=({"ordinal_from_curb": 0, "role": "through"},),
        traffic_side="right",
    )
    port_b = make_boundary_port_id(
        source_anchor_refs=("osm-way/2",),
        source_geometry_sha256=SHA_B,
        lane_semantic_keys=({"ordinal_from_curb": 0, "role": "through"},),
        traffic_side="right",
    )
    cell = make_physical_cell_id(
        boundary_port_ids=(port_a, port_b),
        grade_separation_signature={"layer": 0, "bridge": False, "tunnel": False},
    )
    approach_a = make_approach_id(
        physical_cell_id=cell,
        boundary_port_id=port_a,
        flow="incoming",
    )
    approach_b = make_approach_id(
        physical_cell_id=cell,
        boundary_port_id=port_b,
        flow="outgoing",
    )
    lane_a = make_lane_role_id(
        approach_id=approach_a,
        ordinal_from_curb=0,
        role="through",
        modes=("passenger",),
        traffic_side="right",
    )
    lane_b = make_lane_role_id(
        approach_id=approach_b,
        ordinal_from_curb=0,
        role="through",
        modes=("passenger",),
        traffic_side="right",
    )
    movement = make_movement_id(
        physical_cell_id=cell,
        source_boundary_port_id=port_a,
        source_lane_role_id=lane_a,
        destination_boundary_port_id=port_b,
        destination_lane_role_id=lane_b,
        mode="passenger",
        turn_class="straight",
    )
    return {
        "port_a": port_a,
        "port_b": port_b,
        "cell": cell,
        "approach_a": approach_a,
        "approach_b": approach_b,
        "lane_a": lane_a,
        "lane_b": lane_b,
        "movement": movement,
        "scope": stable_id("scope", {"cell": cell}),
    }


def test_stable_ids_ignore_mapping_and_set_order_but_preserve_sequence_order() -> None:
    first = canonical_json_bytes({"b": {"truck", "passenger"}, "a": [1, 2]})
    second = canonical_json_bytes({"a": [1, 2], "b": {"passenger", "truck"}})
    reversed_sequence = canonical_json_bytes({"a": [2, 1], "b": {"passenger", "truck"}})

    assert first == second
    assert first != reversed_sequence
    assert stable_id("movement", {"a": 1, "b": 2}) == stable_id(
        "movement", {"b": 2, "a": 1}
    )


def test_stable_movement_id_uses_semantic_roles_not_sumo_internal_ids() -> None:
    ids = _semantic_fixture()

    assert ids["movement"].startswith("movement_")
    assert ":cluster" not in ids["movement"]
    assert len(ids["movement"]) == len("movement_") + 24


def test_finding_requires_stable_witness_identity() -> None:
    ids = _semantic_fixture()
    finding = Finding(
        finding_id=stable_id("finding", {"movement": ids["movement"]}),
        category="internal_path_target_mismatch",
        severity=FindingSeverity.STRUCTURAL,
        subject_id=ids["movement"],
        witness={"declared_target": "lane-role-a", "actual_target": "lane-role-b"},
        witness_signature=stable_id("signature", {"witness": "target-mismatch"}),
        confidence=1.0,
    )

    assert finding.witness["actual_target"] == "lane-role-b"
