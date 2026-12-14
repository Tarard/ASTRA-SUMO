"""Property tests of the driving-side lookup (core/traffic_side.py, core/traffic_side_regions.py)."""
from __future__ import annotations

import gzip
import json
from unittest import mock

import pytest
import shapely
from hypothesis import assume, given, settings, strategies as st

from astra_sumo.core import traffic_side_regions
from astra_sumo.core.traffic_side import LEFT_HAND_COUNTRIES, resolve_traffic_side, side_from_country_tags
from astra_sumo.core.traffic_side_regions import MARGIN_DEGREES, build_regions, side_of_area

# lon, lat of places far inside a country, more than a degree from any land border with the other driving side.
_INSIDE = {
    "left": [(-1.5, 52.6), (-7.9, 53.2), (138.3, 36.2), (134.0, -25.0), (78.5, 22.0), (23.5, -30.0), (170.5, -44.5),
             (101.0, 15.5), (38.0, 0.5)],
    "right": [(10.0, 51.0), (-98.0, 39.0), (-55.0, -10.0), (2.5, 47.0), (60.0, 57.0), (104.0, 35.0), (30.0, 27.0),
              (-105.0, 55.0)],
}
# lon, lat of crossings between a left-hand and a right-hand country.
_BORDERS = [(114.10, 22.54), (102.72, 17.88), (39.05, 3.52), (-59.80, 3.38), (71.09, 34.12), (27.79, -12.26)]
_STATUS_WORDS = {"measured", "blocked", "not_applicable"}
_GATE_WORDS = {"pass", "review_required"}


def _bbox(west: float, south: float, east: float, north: float) -> str:
    return f"{west:.5f},{south:.5f},{east:.5f},{north:.5f}"


def _no_request(*args, **kwargs):
    raise AssertionError("this area must not ask Overpass")


@st.composite
def _boxes_near(draw, places, reach: float):
    lon, lat = draw(st.sampled_from(places))
    west = lon + draw(st.floats(-reach, reach))
    south = lat + draw(st.floats(-reach, reach))
    return west, south, west + draw(st.floats(0.001, 0.2)), south + draw(st.floats(0.001, 0.2))


_WORLD_BOXES = st.tuples(st.floats(-179.0, 178.0), st.floats(-60.0, 75.0), st.floats(0.001, 0.5),
                         st.floats(0.001, 0.5)).map(lambda box: (box[0], box[1], box[0] + box[2], box[1] + box[3]))
_ANY_BOX = st.one_of(_WORLD_BOXES, _boxes_near(_BORDERS, 0.15), _boxes_near(_INSIDE["left"] + _INSIDE["right"], 0.5))


@given(st.sampled_from(["left", "right"]), st.data())
def test_an_area_inside_a_country_gets_its_side_from_the_bundled_boundaries_without_a_request(side, data) -> None:
    """e5f3ff4f, 1078c14b, log 2026-12-08: away from a border between left-hand and right-hand countries the side
    of an 'auto' build comes from the boundaries shipped with the package: left inside a left-hand country, right
    inside a right-hand one, with no request, and the same answer every time."""
    box = data.draw(_boxes_near(_INSIDE[side], 0.3))
    report = resolve_traffic_side("auto", _bbox(*box), overpass_url="http://unused", download_func=_no_request)
    assert (report["traffic_side"], report["source"], report["status"], report["gate"]) == (
        side, "country_boundaries", "measured", "pass")
    assert report == resolve_traffic_side("auto", _bbox(*box), overpass_url="http://unused", download_func=_no_request)


@given(_ANY_BOX, st.sampled_from([{"ISO3166-1:alpha2": "CN"}, {"ISO3166-1:alpha2": "HK"}, {"driving_side": "left"}, {}]))
def test_overpass_is_asked_only_within_the_margin_of_a_left_right_border(box, tags) -> None:
    """e5f3ff4f, log 2026-12-08: an 'auto' lookup asks Overpass exactly when the bundled boundaries do not decide
    the area, and they leave undecided only an area within MARGIN_DEGREES (about 5 km) of left-hand land and of
    right-hand land; the status and gate words stay in their sets."""
    requests = []

    def overpass(query, **kwargs):
        requests.append(query)
        return json.dumps({"elements": [{"tags": tags}]}).encode()

    regions = side_of_area(*(round(value, 5) for value in box))
    report = resolve_traffic_side("auto", _bbox(*box), overpass_url="http://unused", download_func=overpass,
                                  sleep=lambda seconds: None)
    assert report["status"] in _STATUS_WORDS and report["gate"] in _GATE_WORDS and report["traffic_side"] in {"left", "right"}
    if regions["traffic_side"] is None:
        assert len(requests) == 1 and report["source"] in {"osm_country_boundary", "default"}
        assert regions["degrees_to_left_hand_land"] <= MARGIN_DEGREES
        assert regions["degrees_to_right_hand_land"] is not None and regions["degrees_to_right_hand_land"] <= MARGIN_DEGREES
        assert report["traffic_side"] == (side_from_country_tags(tags)[0] or "right")
        assert (report["gate"] == "pass") == (side_from_country_tags(tags)[0] is not None)
    else:
        assert requests == [] and report["traffic_side"] == regions["traffic_side"]
        assert report["source"] == "country_boundaries"


@given(_ANY_BOX, st.floats(0, 1), st.floats(0, 1), st.floats(0, 1), st.floats(0, 1))
def test_a_part_of_a_right_hand_area_is_right_hand_and_an_area_around_an_undecided_one_is_undecided(
    box, left_cut, bottom_cut, width_share, height_share,
) -> None:
    """e5f3ff4f: the bundled lookup is consistent between an area and its parts. Every part of an area decided
    right-hand is right-hand, so no part of it asks Overpass; an area that holds an undecided part is undecided."""
    west, south, east, north = box
    inner_west = west + left_cut * (east - west) * 0.9
    inner_south = south + bottom_cut * (north - south) * 0.9
    inner = (inner_west, inner_south, inner_west + max(width_share * (east - inner_west), 1e-6),
             inner_south + max(height_share * (north - inner_south), 1e-6))
    whole, part = side_of_area(*box)["traffic_side"], side_of_area(*inner)["traffic_side"]
    if whole == "right":
        assert part == "right"
    if part is None:
        assert whole is None
    assert side_of_area(*box) == side_of_area(*box)


@given(st.sampled_from(["left", "right", "LEFT", " Right ", "\tleft"]), st.text(max_size=12))
def test_an_explicit_side_is_used_as_given_without_any_lookup(requested, bbox) -> None:
    """1078c14b: an explicit left or right is the side of the build whatever the area is, with no boundary lookup
    and no request; the lookup is 'not_applicable' and the gate passes."""
    with mock.patch.object(traffic_side_regions, "side_of_area", _no_request), \
            mock.patch("astra_sumo.core.traffic_side.side_of_area", _no_request):
        report = resolve_traffic_side(requested, bbox, overpass_url="http://unused", download_func=_no_request)
    assert report["traffic_side"] == report["requested"] == requested.strip().lower()
    assert (report["source"], report["status"], report["gate"]) == ("request", "not_applicable", "pass")


@given(st.text("abcdefghilortu -_", min_size=1, max_size=8))
def test_a_word_that_names_no_side_is_refused(requested) -> None:
    """1078c14b: the request is auto, right or left; any other word is a ValueError, not a right-hand build."""
    assume(requested.strip().lower() not in {"auto", "left", "right", ""})
    with pytest.raises(ValueError):
        resolve_traffic_side(requested, "1,2,3,4", overpass_url="http://unused", download_func=_no_request)


_CODES = st.sampled_from(["IE", "GB", "JP", "HK", "MO", "ZA", "DE", "FR", "US", "CN", "LA", "ET", "XX", "ie", " gb ", "de"])
_COUNTRY_TAGS = st.fixed_dictionaries({}, optional={
    "ISO3166-1:alpha2": _CODES, "ISO3166-1": _CODES, "name": st.sampled_from(["Somewhere", "Éire"]),
    "driving_side": st.sampled_from(["left", "right", " LEFT", "Right ", "both", ""])})


def _side_by_the_rule(tags: dict[str, str]) -> tuple[str | None, str | None]:
    code = (tags.get("ISO3166-1:alpha2") or tags.get("ISO3166-1") or "").strip().upper() or None
    tagged = tags.get("driving_side", "").strip().lower()
    if tagged in ("left", "right"):
        return tagged, code
    return (None, None) if code is None else ("left" if code in LEFT_HAND_COUNTRIES else "right", code)


@given(_COUNTRY_TAGS)
def test_country_tags_give_the_tagged_side_else_the_side_of_the_country_code(tags) -> None:
    """1078c14b: a country boundary's driving_side tag (left or right, any case) decides; without one the ISO
    code does, left exactly for the left-hand countries; without both there is no side, so the caller reviews
    instead of building right-hand unseen."""
    assert side_from_country_tags(tags) == _side_by_the_rule(tags)
    side, code = side_from_country_tags(tags)
    assert side in {"left", "right", None} and (code is None or code == code.strip().upper())
    with_tag = {**tags, "driving_side": "left"}
    assert side_from_country_tags(with_tag)[0] == "left"


_UNDECIDED = _bbox(114.03, 22.53, 114.07, 22.55)  # Shenzhen Futian, within the margin of Hong Kong


@given(st.integers(0, 5), st.lists(st.sampled_from([0.5, 10.0, 30.0, 60.0]), max_size=3), _COUNTRY_TAGS,
       st.sampled_from(["error", "not json", "no elements"]))
def test_a_failed_country_request_is_repeated_and_then_reviewed_never_built_left_or_right_unseen(
    failures, pauses, tags, failure,
) -> None:
    """1078c14b, e5f3ff4f, log 2026-12-08 (four 502 answers built Dublin right-hand): next to a border the country
    request is repeated once per pause; the first answer decides, by its tags; when every try fails or the answer
    names no side, the build is right-hand with the gate at review_required and the reason in the report."""
    assume(side_of_area(114.03, 22.53, 114.07, 22.55)["traffic_side"] is None)
    calls, slept = [], []

    def overpass(query, **kwargs):
        calls.append(query)
        if len(calls) <= failures:
            if failure == "error":
                raise OSError("502 Bad Gateway")
            return b"<html>busy</html>" if failure == "not json" else b"[]"
        return json.dumps({"elements": [{"tags": {"name": "sea"}}, {"tags": tags}]}).encode()

    report = resolve_traffic_side("auto", _UNDECIDED, overpass_url="http://unused", download_func=overpass,
                                  retry_pauses_seconds=tuple(pauses), sleep=slept.append)
    answered = failures <= len(pauses)
    assert len(calls) == report["attempts"] == (failures + 1 if answered else len(pauses) + 1)
    assert slept == pauses[:len(calls) - 1]
    side = _side_by_the_rule(tags)[0] if answered else None
    assert report["traffic_side"] == (side or "right")
    if side is None:
        assert (report["source"], report["status"], report["gate"]) == ("default", "blocked", "review_required")
        assert report["reason"].startswith("no_country_boundary" if answered else "country_lookup_failed")
    else:
        assert (report["source"], report["status"], report["gate"]) == ("osm_country_boundary", "measured", "pass")


@st.composite
def _country_grids(draw):
    """Countries as one-degree squares in a row of five, each left-hand or right-hand, and a small box in one."""
    codes = draw(st.lists(st.sampled_from(["GB", "IE", "DE", "FR"]), min_size=5, max_size=5).filter(
        lambda row: {"GB", "IE"} & set(row) and {"DE", "FR"} & set(row)))  # the world has both kinds of country
    features = [{"properties": {"ISO_A2_EH": code, "ADMIN": f"country {index}"},
                 "geometry": {"type": "Polygon", "coordinates": [[
                     [index, 40.0], [index + 1, 40.0], [index + 1, 41.0], [index, 41.0], [index, 40.0]]]}}
                for index, code in enumerate(codes)]
    square = draw(st.integers(0, 4))
    west, south = square + draw(st.floats(0.0, 0.9)), 40.0 + draw(st.floats(0.0, 0.9))
    return codes, features, square, (west, south, min(west + draw(st.floats(0.001, 0.1)), square + 1.0),
                                     min(south + draw(st.floats(0.001, 0.1)), 41.0))


@given(_country_grids())
@settings(max_examples=40)
def test_regions_built_from_country_polygons_give_each_inner_area_the_side_of_its_country(case) -> None:
    """e5f3ff4f: the bundled file is built from country polygons and the list of left-hand codes. Read back, an
    area inside one country and further than the margin from a country of the other side gets that country's side;
    within the margin of such a neighbour it is undecided, never the wrong side."""
    codes, features, square, box = case
    data = build_regions(features, LEFT_HAND_COUNTRIES)
    assert data == build_regions(features, LEFT_HAND_COUNTRIES)
    left_land, right_land = shapely.from_wkb(gzip.decompress(data)).geoms
    with mock.patch.object(traffic_side_regions, "_regions", lambda: (left_land, right_land)):
        found = side_of_area(*box)["traffic_side"]
    sides = ["left" if code in LEFT_HAND_COUNTRIES else "right" for code in codes]
    own = sides[square]
    other_borders = [float(index + (index < square)) for index, side in enumerate(sides) if side != own]
    clearance = min((min(abs(box[0] - border), abs(box[2] - border)) for border in other_borders), default=None)
    assert found in {own, None}
    slack = 0.003  # the boundaries are simplified by 0.002 degrees and snapped to 0.0001
    if clearance is None or clearance > MARGIN_DEGREES + slack:
        assert found == own
    elif clearance < MARGIN_DEGREES - slack and own == "left":
        assert found is None
