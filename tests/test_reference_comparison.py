from __future__ import annotations

import json
from pathlib import Path

import pytest

from astra_sumo.core.reference import reference_comparison
from astra_sumo.core.reference.reference_comparison import compare_with_reference


def _patch(monkeypatch, **reports):
    """Replace the five audits; each keyword is the report (or exception) one of them returns."""
    defaults = {
        "hierarchy": {"status": "pass", "reference_hierarchy_status": "pass"},
        "scope": {"status": "pass", "reference_scope_status": "pass"},
        "joins": {"status": "pass", "junction_pattern_comparison_status": "pass"},
        "connectivity": {"status": "pass"},
        "topology": [{"suspicious_cluster_count": 1}, {"suspicious_cluster_count": 1}],
        "clip": {"status": "pass", "variant_file": ""},
    }
    defaults.update(reports)

    def answer(name):
        def run(*args, **kwargs):
            value = defaults[name]
            if isinstance(value, Exception):
                raise value
            if name == "topology":
                return value[0] if kwargs["prefix"].startswith("candidate") else value[1]
            return value
        return run

    monkeypatch.setattr(reference_comparison, "audit_reference_hierarchy", answer("hierarchy"))
    monkeypatch.setattr(reference_comparison, "audit_reference_scope", answer("scope"))
    monkeypatch.setattr(reference_comparison, "audit_reference_join_patterns", answer("joins"))
    monkeypatch.setattr(reference_comparison, "audit_road_connectivity_parity", answer("connectivity"))
    monkeypatch.setattr(reference_comparison, "audit_topology_fragmentation", answer("topology"))
    monkeypatch.setattr(reference_comparison, "build_reference_bbox_variant", answer("clip"))


@pytest.fixture
def nets(tmp_path: Path) -> tuple[Path, Path]:
    built, reference = tmp_path / "built.net.xml", tmp_path / "reference.net.xml"
    built.write_text("<net/>", encoding="utf-8")
    reference.write_text("<net/>", encoding="utf-8")
    return built, reference


def test_equal_networks_pass_and_leave_both_inputs_untouched(monkeypatch, tmp_path, nets) -> None:
    _patch(monkeypatch)
    built, reference = nets

    report = compare_with_reference(net_file=built, reference_net_file=reference, output_dir=tmp_path / "out")

    assert report["status"] == "pass"
    assert report["check_status"]["reference_bbox_scope"] == "not_applicable"
    assert built.read_text(encoding="utf-8") == reference.read_text(encoding="utf-8") == "<net/>"
    assert json.loads((tmp_path / "out/reference-comparison.json").read_text(encoding="utf-8"))["status"] == "pass"


def test_a_difference_is_a_review_item_even_when_the_audit_calls_itself_blocked(monkeypatch, tmp_path, nets) -> None:
    # The hierarchy audit sets status blocked when it finds review cases; that is a finding, not a failed audit.
    _patch(monkeypatch, hierarchy={"status": "blocked", "reference_hierarchy_status": "needs_review"},
           topology=[{"suspicious_cluster_count": 3}, {"suspicious_cluster_count": 1}],
           connectivity={"status": "fail"})
    built, reference = nets

    report = compare_with_reference(net_file=built, reference_net_file=reference, output_dir=tmp_path / "out")

    assert report["status"] == "review_required"
    assert report["review_required_checks"] == ["road_connectivity", "road_hierarchy", "topology"]
    assert report["blocked_checks"] == []


def test_an_audit_that_cannot_run_blocks_the_comparison_and_the_others_still_report(monkeypatch, tmp_path, nets) -> None:
    _patch(monkeypatch, scope=ValueError("no projection"), joins={"status": "pass",
                                                                  "junction_pattern_comparison_status": "skipped"})
    built, reference = nets

    report = compare_with_reference(net_file=built, reference_net_file=reference, output_dir=tmp_path / "out")

    assert report["status"] == "blocked"
    assert report["blocked_checks"] == ["road_scope"]
    assert "no projection" in report["checks"]["road_scope"]["reason"]
    assert report["check_status"]["junction_joins"] == "not_applicable"
    assert report["check_status"]["road_hierarchy"] == "pass"


def test_a_bbox_compares_against_the_clipped_copy_of_the_reference(monkeypatch, tmp_path, nets) -> None:
    built, reference = nets
    clipped = tmp_path / "clipped.net.xml"
    clipped.write_text("<net/>", encoding="utf-8")
    _patch(monkeypatch, clip={"status": "pass", "variant_file": str(clipped)})

    report = compare_with_reference(net_file=built, reference_net_file=reference, output_dir=tmp_path / "out",
                                    bbox="1,2,3,4")

    assert report["compared_reference_net_file"] == str(clipped)
    assert report["reference_net_file"] == str(reference)


def test_a_missing_network_is_blocked_before_anything_is_written(tmp_path) -> None:
    report = compare_with_reference(net_file=tmp_path / "none.net.xml", reference_net_file=tmp_path / "ref.net.xml",
                                    output_dir=tmp_path / "out")

    assert report["status"] == "blocked"
    assert not (tmp_path / "out").exists()
