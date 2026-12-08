from __future__ import annotations

from pathlib import Path


from astra_sumo.core.route_sensor_matrix import (
    audit_route_sensor_incidence,
)


def test_route_sensor_matrix_reports_rank_equivalence_and_unobserved_routes(tmp_path: Path) -> None:
    routes = tmp_path / "routes.csv"
    routes.write_text(
        "route_id,edges\n"
        'r0,"a b"\n'
        'r1,"a c"\n'
        'r2,"b d"\n'
        'r3,"x y"\n',
        encoding="utf-8",
    )
    counts = tmp_path / "counts.xml"
    counts.write_text(
        "<data>"
        "<interval begin='0' end='900'><edge id='a' count='2'/><edge id='b' count='2'/></interval>"
        "<interval begin='900' end='1800'><edge id='a' count='1'/><edge id='b' count='1'/></interval>"
        "</data>",
        encoding="utf-8",
    )

    report = audit_route_sensor_incidence(routes, counts)

    assert report["claim_status"] == "underdetermined-unbounded-without-prior"
    assert report["shape"] == {"sensor_rows": 2, "route_columns": 4}
    assert report["rank"] == 2
    assert report["nullity"] == 2
    assert report["distinct_route_signature_count"] == 4
    assert report["unobserved_route_ids"] == ["r3"]
    assert report["sensor_route_overlap"]["matrix"] == [[2, 1], [1, 2]]
    assert report["independent_bin_expansion"] == {
        "variable_count": 8,
        "rank_upper_bound": 4,
        "nullity_lower_bound": 4,
    }


def test_route_sensor_matrix_groups_identical_route_columns(tmp_path: Path) -> None:
    routes = tmp_path / "routes.csv"
    routes.write_text(
        "route_id,edges\n"
        'r0,"a b"\n'
        'r1,"a c b"\n',
        encoding="utf-8",
    )
    counts = tmp_path / "counts.xml"
    counts.write_text(
        "<data><interval begin='0' end='900'><edge id='a' count='2'/><edge id='b' count='2'/></interval></data>",
        encoding="utf-8",
    )

    report = audit_route_sensor_incidence(routes, counts)

    assert report["rank"] == 1
    assert report["distinct_route_signature_count"] == 1
    assert report["equivalent_route_classes"] == [
        {"signature": [1, 1], "route_count": 2, "route_ids": ["r0", "r1"]}
    ]
