import json
from pathlib import Path

from astra_sumo.tools.evidence_tools import (
    sumo_compare_outputs,
)
from astra_sumo.tools.osm_tools import (
    sumo_network_connection_mode_audit,
    sumo_network_connection_mode_regression_audit,
    sumo_network_review_html,
    sumo_network_overlapping_junction_audit,
    sumo_network_routeability_audit,
    sumo_network_topology_audit,
)


FIXTURES = Path(__file__).parent / "fixtures" / "outputs"


def test_sumo_compare_outputs_returns_json_dict() -> None:
    report = sumo_compare_outputs(
        baseline_summary=str(FIXTURES / "baseline-summary.xml"),
        baseline_tripinfo=str(FIXTURES / "baseline-tripinfo.xml"),
        variant_summary=str(FIXTURES / "variant-summary-complete.xml"),
        variant_tripinfo=str(FIXTURES / "variant-tripinfo.xml"),
    )

    assert report["status"] == "pass"
    assert report["claim_status"] == "diagnostic-demo"


def test_sumo_network_routeability_audit_tool_returns_json_compatible_report(monkeypatch, tmp_path: Path) -> None:
    from astra_sumo.tools import osm_tools

    net_file = tmp_path / "network.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")

    def fake_audit(**kwargs):
        assert kwargs["net_file"] == net_file
        assert kwargs["vehicle_count"] == 25
        return {
            "status": "pass",
            "claim_status": "diagnostic-demo",
            "routeability_status": "pass",
            "report_file": str(tmp_path / "audit.json"),
        }

    monkeypatch.setattr(osm_tools, "run_routeability_audit", fake_audit)

    report = sumo_network_routeability_audit(
        net_file=str(net_file),
        output_dir=str(tmp_path / "audit"),
        vehicle_count=25,
    )

    assert report["status"] == "pass"
    assert report["routeability_status"] == "pass"
    json.dumps(report)


def test_sumo_network_topology_audit_tool_returns_json_compatible_report(monkeypatch, tmp_path: Path) -> None:
    from astra_sumo.tools import osm_tools

    net_file = tmp_path / "network.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")

    def fake_audit(**kwargs):
        assert kwargs["net_file"] == net_file
        assert kwargs["cluster_radius_m"] == 25.0
        assert kwargs["min_cluster_nodes"] == 3
        return {
            "status": "blocked",
            "claim_status": "blocked",
            "topology_fragmentation_status": "needs_review",
            "suspicious_cluster_count": 1,
            "clusters_file": str(tmp_path / "clusters.csv"),
        }

    monkeypatch.setattr(osm_tools, "audit_topology_fragmentation", fake_audit)

    report = sumo_network_topology_audit(
        net_file=str(net_file),
        output_dir=str(tmp_path / "topology"),
        cluster_radius_m=25.0,
        min_cluster_nodes=3,
    )

    assert report["status"] == "blocked"
    assert report["topology_fragmentation_status"] == "needs_review"
    json.dumps(report)


def test_sumo_network_review_html_tool_returns_review_artifact(tmp_path: Path) -> None:
    net_file = tmp_path / "partial.net.xml"
    topology_report = tmp_path / "topology.json"
    net_file.write_text("<net/>", encoding="utf-8")
    topology_report.write_text(
        json.dumps(
            {
                "topology_fragmentation_status": "needs_review",
                "suspicious_cluster_count": 2,
                "clusters_file": str(tmp_path / "clusters.csv"),
            }
        ),
        encoding="utf-8",
    )

    report = sumo_network_review_html(
        output_dir=str(tmp_path / "review"),
        net_file=str(net_file),
        title="Partial network review",
        claim_status="construction-invalid",
        topology_audit_report_file=str(topology_report),
    )

    assert report["status"] == "pass"
    assert report["workflow_review_html_status"] == "pass"
    html_file = Path(str(report["workflow_review_html_file"]))
    assert html_file.is_file()
    html = html_file.read_text(encoding="utf-8")
    assert "Partial network review" in html
    assert "Human Review Required" in html
    assert "topology_fragmentation_status" in html
    json.dumps(report)


def test_sumo_network_overlapping_junction_audit_tool_returns_json_compatible_report(
    monkeypatch, tmp_path: Path
) -> None:
    from astra_sumo.tools import osm_tools

    net_file = tmp_path / "candidate.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    reference_join_file = tmp_path / "reference_join.json"
    reference_join_file.write_text('{"matched_cases": []}', encoding="utf-8")

    def fake_audit(**kwargs):
        assert kwargs["net_file"] == net_file
        assert kwargs["overlap_radius_m"] == 9.0
        assert kwargs["short_edge_length_m"] == 13.0
        assert kwargs["min_group_nodes"] == 3
        assert kwargs["reference_join_audit_report"] == {"matched_cases": []}
        return {
            "status": "pass",
            "claim_status": "diagnostic-demo",
            "overlapping_junction_group_count": 1,
            "summary_file": str(tmp_path / "summary.json"),
        }

    monkeypatch.setattr(osm_tools, "audit_overlapping_junctions", fake_audit)

    report = sumo_network_overlapping_junction_audit(
        net_file=str(net_file),
        output_dir=str(tmp_path / "overlap"),
        overlap_radius_m=9.0,
        short_edge_length_m=13.0,
        min_group_nodes=3,
        reference_join_audit_report_file=str(reference_join_file),
    )

    assert report["status"] == "pass"
    assert report["overlapping_junction_group_count"] == 1
    json.dumps(report)


def test_sumo_network_connection_mode_audit_tool_returns_json_report(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from astra_sumo.tools import osm_tools

    captured = {}

    def fake_audit(net_file: Path, **kwargs):
        captured.update({"net_file": net_file, **kwargs})
        return {
            "status": "review_required",
            "automatic_promotion_gate": "blocked",
            "review_required_count": 1,
        }

    monkeypatch.setattr(osm_tools, "build_network_connection_mode_audit", fake_audit)

    report = sumo_network_connection_mode_audit(
        net_file=str(tmp_path / "source.net.xml"),
        output_dir=str(tmp_path / "connection-review"),
        prefix="probe",
        junction_ids=["J0"],
    )

    assert report["status"] == "review_required"
    assert report["automatic_promotion_gate"] == "blocked"
    assert captured["net_file"] == tmp_path / "source.net.xml"
    assert captured["output_dir"] == tmp_path / "connection-review"
    assert captured["prefix"] == "probe"
    assert captured["junction_ids"] == ["J0"]
    json.dumps(report)


def test_sumo_network_connection_mode_regression_tool_returns_json_report(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from astra_sumo.tools import osm_tools

    captured = {}

    def fake_regression(source_net_file: Path, candidate_net_file: Path, **kwargs):
        captured.update(
            {
                "source_net_file": source_net_file,
                "candidate_net_file": candidate_net_file,
                **kwargs,
            }
        )
        return {
            "status": "fail",
            "automatic_promotion_gate": "blocked",
            "outside_scope_new_review_finding_count": 2,
        }

    monkeypatch.setattr(
        osm_tools,
        "build_connection_mode_regression_audit",
        fake_regression,
    )

    report = sumo_network_connection_mode_regression_audit(
        source_net_file=str(tmp_path / "source.net.xml"),
        candidate_net_file=str(tmp_path / "candidate.net.xml"),
        output_dir=str(tmp_path / "regression"),
        prefix="delta",
        target_source_junction_ids=["old_j"],
        target_candidate_junction_ids=["new_j"],
    )

    assert report["status"] == "fail"
    assert captured["source_net_file"] == tmp_path / "source.net.xml"
    assert captured["candidate_net_file"] == tmp_path / "candidate.net.xml"
    assert captured["target_source_junction_ids"] == ["old_j"]
    assert captured["target_candidate_junction_ids"] == ["new_j"]
    assert captured["prefix"] == "delta"
    json.dumps(report)
