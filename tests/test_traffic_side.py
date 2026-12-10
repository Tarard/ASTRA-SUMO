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


BORDER = "114.03,22.53,114.07,22.55"  # Shenzhen Futian, within the margin of Hong Kong


def _no_network(*args, **kwargs):
    raise AssertionError("this area must not query Overpass")


@pytest.mark.parametrize(("bbox", "side"), [
    ("-6.33,53.32,-6.22,53.37", "left"),  # Dublin
    ("1.29,51.11,1.34,51.14", "left"),  # Dover
    ("114.15,22.27,114.18,22.29", "left"),  # Hong Kong Central
    ("139.7,35.66,139.75,35.7", "left"),  # Tokyo
    ("-64.95,18.33,-64.92,18.35", "left"),  # Saint Thomas, US Virgin Islands
    ("13.5,52.4,13.6,52.5", "right"),  # Berlin
    ("1.83,50.94,1.9,50.97", "right"),  # Calais
    ("114.0,22.65,114.05,22.7", "right"),  # Shenzhen, north of the margin
    ("-5.36,36.12,-5.34,36.15", "right"),  # Gibraltar
    ("-30,30,-29.9,30.1", "right"),  # open Atlantic
])
def test_auto_reads_the_side_from_the_bundled_country_boundaries(bbox: str, side: str) -> None:
    report = resolve_traffic_side("auto", bbox, overpass_url="http://x", download_func=_no_network)
    assert (report["traffic_side"], report["source"], report["status"], report["gate"]) \
        == (side, "country_boundaries", "measured", "pass")


def test_auto_asks_for_the_country_only_next_to_a_left_right_border() -> None:
    shenzhen = resolve_traffic_side("auto", BORDER, overpass_url="http://x",
                                    download_func=_overpass({"ISO3166-1:alpha2": "CN", "name:en": "China"}))
    assert (shenzhen["traffic_side"], shenzhen["country"], shenzhen["gate"]) == ("right", "CN", "pass")
    assert shenzhen["point"] == [114.05, 22.54] and shenzhen["country_boundaries"]["traffic_side"] is None
    macau = resolve_traffic_side("auto", "113.54,22.19,113.56,22.2", overpass_url="http://x",
                                 download_func=_overpass({"ISO3166-1:alpha2": "MO"}))
    assert (macau["traffic_side"], macau["source"]) == ("left", "osm_country_boundary")


def test_an_explicit_side_needs_no_lookup_and_a_failed_lookup_is_a_review_item() -> None:
    assert resolve_traffic_side("left", "1,2,3,4", overpass_url="http://x", download_func=_no_network)["traffic_side"] \
        == "left"

    def offline(*args, **kwargs):
        raise OSError("offline")

    pauses: list[float] = []
    failed = resolve_traffic_side("auto", BORDER, overpass_url="http://x", download_func=offline,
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

    retried = resolve_traffic_side("auto", BORDER, overpass_url="http://x", download_func=flaky, sleep=pauses.append)
    assert (retried["traffic_side"], retried["attempts"], retried["gate"]) == ("left", 2, "pass")
    sea = resolve_traffic_side("auto", BORDER, overpass_url="http://x", download_func=_overpass())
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
