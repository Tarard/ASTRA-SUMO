import json
from pathlib import Path

import pytest

from astra_sumo.core import osm_workflow
from astra_sumo.core.osm_workflow import run_osm_cleanup_workflow
from astra_sumo.core.traffic_side import LEFT_HAND_COUNTRIES, resolve_traffic_side, side_from_country_tags


def _overpass(*tags: dict[str, str]):
    def download(query, *, url, user_agent, timeout_seconds):
        assert "is_in(" in query and '"admin_level"="2"' in query
        return json.dumps({"elements": [{"type": "relation", "tags": row} for row in tags]}).encode()
    return download


def test_country_tags_give_the_driving_side() -> None:
    assert side_from_country_tags({"ISO3166-1:alpha2": "IE"}) == ("left", "IE")
    assert side_from_country_tags({"ISO3166-1": "de"}) == ("right", "DE")
    # An explicit driving_side tag wins over the code list.
    assert side_from_country_tags({"ISO3166-1:alpha2": "XX", "driving_side": "left"}) == ("left", "XX")
    assert side_from_country_tags({"name": "nowhere"}) == (None, None)
    assert {"GB", "IE", "JP", "AU", "IN", "ZA"} <= LEFT_HAND_COUNTRIES and not {"DE", "FR", "US"} & LEFT_HAND_COUNTRIES


def test_auto_resolves_from_the_country_at_the_bbox_centre() -> None:
    dublin = resolve_traffic_side("auto", "-6.33,53.32,-6.22,53.37", overpass_url="http://x",
                                  download_func=_overpass({"ISO3166-1:alpha2": "IE", "name:en": "Ireland"}))
    assert (dublin["traffic_side"], dublin["country"], dublin["gate"]) == ("left", "IE", "pass")
    assert dublin["point"] == [-6.275, 53.345]
    berlin = resolve_traffic_side("auto", "13.5,52.4,13.6,52.5", overpass_url="http://x",
                                  download_func=_overpass({"ISO3166-1:alpha2": "DE"}))
    assert (berlin["traffic_side"], berlin["gate"]) == ("right", "pass")


def test_an_explicit_side_needs_no_lookup_and_a_failed_lookup_is_a_review_item() -> None:
    def no_network(*args, **kwargs):
        raise AssertionError("explicit sides must not query Overpass")

    assert resolve_traffic_side("left", "1,2,3,4", overpass_url="http://x", download_func=no_network)["traffic_side"] \
        == "left"

    def offline(*args, **kwargs):
        raise OSError("offline")

    pauses: list[float] = []
    failed = resolve_traffic_side("auto", "1,2,3,4", overpass_url="http://x", download_func=offline,
                                  sleep=pauses.append)
    assert (failed["traffic_side"], failed["status"], failed["gate"]) == ("right", "blocked", "review_required")
    assert failed["reason"].startswith("country_lookup_failed") and failed["attempts"] == 4 and pauses == [10.0, 30.0, 60.0]
    # A transient Overpass error is retried.
    answers = iter([OSError("502 Bad Gateway"), json.dumps({"elements": [{"tags": {"ISO3166-1:alpha2": "IE"}}]}).encode()])

    def flaky(*args, **kwargs):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    retried = resolve_traffic_side("auto", "1,2,3,4", overpass_url="http://x", download_func=flaky, sleep=pauses.append)
    assert (retried["traffic_side"], retried["attempts"], retried["gate"]) == ("left", 2, "pass")
    sea = resolve_traffic_side("auto", "1,2,3,4", overpass_url="http://x", download_func=_overpass())
    assert (sea["gate"], sea["reason"]) == ("review_required", "no_country_boundary_at_bbox_centre")
    with pytest.raises(ValueError, match="traffic_side"):
        resolve_traffic_side("middle", "1,2,3,4", overpass_url="http://x")


def test_cleanup_workflow_builds_with_the_resolved_side(tmp_path: Path, monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_build(**kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop after the build call")

    monkeypatch.setattr(osm_workflow.cleanup, "build_osm_network", fake_build)
    monkeypatch.setattr(osm_workflow.cleanup, "resolve_traffic_side", lambda requested, bbox, **kwargs: {
        "requested": requested, "traffic_side": "left", "gate": "pass", "status": "measured"})
    with pytest.raises(RuntimeError, match="stop after the build call"):
        run_osm_cleanup_workflow(output_dir=tmp_path / "out", bbox="-6.33,53.32,-6.22,53.37", profile="standard",
                                 traffic_layers="passenger")
    assert seen["traffic_side"] == "left"
    with pytest.raises(ValueError, match="traffic_side"):
        run_osm_cleanup_workflow(output_dir=tmp_path / "out2", bbox="1,2,3,4", profile="standard",
                                 traffic_layers="passenger", traffic_side="middle")
