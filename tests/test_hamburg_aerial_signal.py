

from astra_sumo.core.hamburg.hamburg_aerial_signal import (
    allocate_stage_green_seconds,
    build_protected_signal_stages,
)


def test_stage_green_allocation_preserves_cycle_and_minimum() -> None:
    values = allocate_stage_green_seconds(
        ["GGrr", "rrGr", "rrrG"],
        link_flows={0: 100, 1: 80, 2: 40, 3: 20},
        cycle_seconds=90,
        transition_seconds=[8, 8, 8],
        minimum_green_seconds=5,
    )

    assert sum(values) + 24 == 90
    assert all(value >= 5 for value in values)
    assert values[0] > values[1] > values[2]


def test_protected_stages_separate_conflicting_signal_groups() -> None:
    stages = build_protected_signal_stages(
        [
            {"status": "active", "official_signal_group": "K1", "sumo_link_index": 1},
            {"status": "active", "official_signal_group": "K1", "sumo_link_index": 2},
            {"status": "active", "official_signal_group": "K2", "sumo_link_index": 3},
        ],
        conflict_pairs={(1, 3), (2, 3)},
        link_count=4,
    )

    assert stages == ["rGG r".replace(" ", ""), "rrrG"]
    assert all("g" not in state for state in stages)
