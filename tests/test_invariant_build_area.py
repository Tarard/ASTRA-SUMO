"""Invariants of the build area helpers: the box, its tiles, merged downloads, distances, signal clusters and the
driving side (``core/osm_network.py``, ``core/traffic_side.py``, ``core/traffic_side_regions.py``).

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (the whole finite domain is enumerated),
TESTED (hypothesis, evidence only) or REFUTED (a counterexample exists; the test pins it or the fix).
"""
from __future__ import annotations

import itertools
import json
import math
import xml.etree.ElementTree as ET

import pytest
from hypothesis import assume, given, strategies as st

from astra_sumo.core import osm_network as on
from astra_sumo.core import traffic_side as ts
from astra_sumo.core.osm_network import Bbox, haversine_m, parse_bbox, split_bbox
from astra_sumo.core.reference.reference_join_audit import _haversine_m
from astra_sumo.core.traffic_side_regions import MARGIN_DEGREES, side_of_area

_LAT = st.floats(-90, 90)
_LON = st.floats(-180, 180)
EARTH_HALF_M = math.pi * 6371000.0


# the box ------------------------------------------------------------------------------------------------------

@given(west=st.floats(-180, 179), south=st.floats(-90, 89), width=st.floats(1e-6, 30), height=st.floats(1e-6, 30),
       padding=st.sampled_from(["", " ", "\t"]))
def test_a_box_reads_back_as_written(west, south, width, height, padding):
    """TESTED: a box written as west,south,east,north with any padding reads back as the same four numbers when
    it lies on the globe with west < east and south < north."""
    east, north = west + width, south + height
    assume(east <= 180 and north <= 90 and west < east and south < north)
    text = ",".join(f"{padding}{value!r}{padding}" for value in (west, south, east, north))
    assert parse_bbox(text) == Bbox(west, south, east, north)


def test_a_box_that_is_empty_inverted_off_the_globe_or_not_four_numbers_is_refused():
    """PROVED-EXHAUSTIVE over the faults tried: three or five parts, a part that is no number, an empty or
    inverted extent, a longitude or latitude off the globe, NaN and infinity in each position all raise."""
    faults = ["", "1,2,3", "1,2,3,4,5", "9,53,10,54,", "a,53,10,54", "10,53,10,54", "11,53,10,54", "9,54,10,54",
              "9,55,10,54", "-181,53,10,54", "9,53,181,54", "9,-91,10,54", "9,53,10,91"]
    for position, bad in itertools.product(range(4), ("nan", "inf", "-inf")):
        parts = ["9", "53", "10", "54"]
        parts[position] = bad
        faults.append(",".join(parts))
    for text in faults:
        with pytest.raises(ValueError):
            parse_bbox(text)
    assert parse_bbox("-180,-90,180,90") == Bbox(-180.0, -90.0, 180.0, 90.0)


def test_an_area_across_the_date_line_cannot_be_given_as_one_box():
    """REFUTED assumption: every area is a box. West must be smaller than east, so an area across the 180th
    meridian (Taveuni, Fiji) is refused; it takes two builds or a polygon."""
    with pytest.raises(ValueError):
        parse_bbox("179.8,-17.0,-179.8,-16.7")


@given(west=st.floats(-170, 160), south=st.floats(-70, 60), width=st.floats(0.01, 8), height=st.floats(0.01, 8),
       limit=st.sampled_from([25.0, 400.0, 2500.0, 1e9]))
def test_tiles_cover_the_box_exactly_once(west, south, width, height, limit):
    """TESTED: the tiles of a box are a grid: every tile is a real box inside the box, neighbours share their
    edge exactly, the first and last tiles end on the box, and a box under the limit is one tile."""
    box = Bbox(west, south, west + width, south + height)
    tiles = split_bbox(box, max_tile_area_km2=limit)
    rows = sorted({tile.south for tile in tiles})
    columns = sorted({tile.west for tile in tiles})
    assert len(tiles) == len(rows) * len(columns) == len(set(tiles))
    assert rows[0] == box.south and columns[0] == box.west
    assert max(tile.north for tile in tiles) == box.north and max(tile.east for tile in tiles) == box.east
    for tile in tiles:
        assert tile.west < tile.east and tile.south < tile.north
        row, column = rows.index(tile.south), columns.index(tile.west)
        assert tile.north == (rows[row + 1] if row + 1 < len(rows) else box.north)
        assert tile.east == (columns[column + 1] if column + 1 < len(columns) else box.east)
    if limit == 1e9:
        assert tiles == [box]


def test_a_tile_of_a_tall_box_can_be_larger_than_the_limit():
    """REFUTED assumption: no tile is larger than ``max_tile_area_km2``. The tile size comes from the mean
    latitude of the whole box, so the tiles nearer the equator are wider: a box from the equator to 60 degrees
    north has tiles of 2774 square kilometres under a limit of 2500. A city box is a few tenths of a degree
    tall, where the excess is under one part in a thousand."""
    def area_km2(tile: Bbox) -> float:
        mean = math.radians((tile.south + tile.north) / 2.0)
        return (tile.east - tile.west) * 111.32 * math.cos(mean) * (tile.north - tile.south) * 111.32

    assert max(area_km2(tile) for tile in split_bbox(Bbox(0.0, 0.0, 1.0, 60.0))) > 2700.0
    assert max(area_km2(tile) for tile in split_bbox(Bbox(9.0, 50.0, 10.0, 51.0))) <= 2500.0
    with pytest.raises(ValueError):
        split_bbox(Bbox(0.0, 0.0, 1.0, 1.0), max_tile_area_km2=0.0)


# merged downloads ---------------------------------------------------------------------------------------------

_ELEMENTS = st.lists(st.tuples(st.sampled_from(["node", "way", "relation"]), st.integers(1, 6)), max_size=8)


def _payload(elements, marker: str) -> bytes:
    root = ET.Element("osm", {"version": "0.6", "generator": marker})
    ET.SubElement(root, "bounds", {"minlat": "0"})
    for tag, number in elements:
        ET.SubElement(root, tag, {"id": str(number), "from": marker})
    return ET.tostring(root)


@given(tiles=st.lists(_ELEMENTS, min_size=1, max_size=4))
def test_merged_downloads_hold_every_object_once_in_first_seen_order(tiles):
    """TESTED: the merge holds each node, way and relation of the tiles exactly once, the copy of the first tile
    that had it, in the order first seen; nodes, ways and relations with one number stay apart; the bounds of
    the tiles are dropped; merging the result again changes nothing."""
    payloads = [_payload(elements, f"tile{index}") for index, elements in enumerate(tiles)]
    merged = ET.fromstring(on.merge_osm_xml_payloads(payloads))
    expected, seen = [], set()
    for index, elements in enumerate(tiles):
        for tag, number in elements:
            if (tag, number) not in seen:
                seen.add((tag, number))
                expected.append((tag, str(number), f"tile{index}"))
    assert [(child.tag, child.get("id"), child.get("from")) for child in merged] == expected
    assert merged.get("generator") == "tile0" and merged.find("bounds") is None
    again = on.merge_osm_xml_payloads([ET.tostring(merged), ET.tostring(merged)])
    assert [(child.tag, child.get("id")) for child in ET.fromstring(again)] == [row[:2] for row in expected]


def test_no_download_is_an_error():
    """PROVED-EXHAUSTIVE over the one case: an empty list of payloads raises instead of giving an empty map."""
    with pytest.raises(ValueError):
        on.merge_osm_xml_payloads([])


# distances ----------------------------------------------------------------------------------------------------

def test_points_on_opposite_sides_of_the_globe_have_a_distance():
    """REFUTED, fixed: ``haversine_m`` (and its copy in ``reference_join_audit``) raised ``math domain error``
    for some nearly antipodal points, where rounding lifts the haversine term above 1. The term is now capped
    at 1."""
    for function in (haversine_m, _haversine_m):
        assert function(1.0, 153.0, -0.9999999991132865, -27.0) == pytest.approx(EARTH_HALF_M, rel=1e-9)
        assert function(0.0, 0.0, 0.0, 180.0) == pytest.approx(EARTH_HALF_M, rel=1e-12)
        assert function(90.0, 0.0, -90.0, 0.0) == pytest.approx(EARTH_HALF_M, rel=1e-12)


@given(lat1=_LAT, lon1=_LON, lat2=_LAT, lon2=_LON, flip=st.booleans(), nudge=st.floats(-1e-8, 1e-8))
def test_the_great_circle_distance_is_symmetric_bounded_and_the_same_in_both_copies(lat1, lon1, lat2, lon2, flip, nudge):
    """TESTED, also on nearly antipodal pairs: the distance never raises, is not negative, is at most half the
    circumference, is zero from a point to itself, is the same in both directions and in both copies of the
    function, and does not change by a whole turn of longitude."""
    if flip:
        lat2, lon2 = max(-90.0, min(90.0, -lat1 + nudge)), (lon1 + 180.0 if lon1 <= 0 else lon1 - 180.0)
    distance = haversine_m(lat1, lon1, lat2, lon2)
    assert 0.0 <= distance <= EARTH_HALF_M * (1 + 1e-12)
    assert distance == haversine_m(lat2, lon2, lat1, lon1) == _haversine_m(lat1, lon1, lat2, lon2)
    assert haversine_m(lat1, lon1, lat1, lon1) == 0.0
    assert haversine_m(lat1, lon1 + 360.0, lat2, lon2) == pytest.approx(distance, abs=1e-3)


@given(lat=st.floats(-60, 60), lon=_LON, north_m=st.floats(1, 5000), east_m=st.floats(1, 5000))
def test_short_distances_agree_with_the_flat_map(lat, lon, north_m, east_m):
    """TESTED: within five kilometres and 60 degrees of latitude the distance is that of a flat map of the
    place, to one part in a thousand."""
    dlat = north_m / 111194.93
    dlon = east_m / (111194.93 * math.cos(math.radians(lat)))
    assume(-180 <= lon + dlon <= 180)
    assert haversine_m(lat, lon, lat + dlat, lon + dlon) == pytest.approx(math.hypot(north_m, east_m), rel=1e-3)


# signal clusters ----------------------------------------------------------------------------------------------

_SIGNALS = st.lists(st.tuples(st.integers(0, 12), st.integers(0, 3)), min_size=0, max_size=10, unique=True)


def _rows(cells):
    """Signals on a grid of about 28 m east and 22 m north of central Hamburg."""
    return [{"tls_id": f"t{east}_{north}", "lat": 53.55 + north * 0.0002, "lon": 10.0 + east * 0.00042,
             "incoming_road_names": "Ring" if east % 2 else "Allee; Ring"} for east, north in cells]


@given(cells=_SIGNALS, random=st.randoms(use_true_random=False), radius=st.sampled_from([25.0, 60.0, 100.0]))
def test_signal_clusters_are_the_groups_that_chains_of_near_signals_form(cells, random, radius):
    """TESTED: every signal is in exactly one cluster; two signals in different clusters are further apart than
    the radius; every cluster is connected by steps of at most the radius; the clusters do not depend on the
    order of the rows; each lists its signals sorted and its largest pair distance."""
    rows = _rows(cells)
    clusters = on.cluster_tls_candidates(rows, radius_m=radius)
    members = [cluster["tls_ids"].split(";") for cluster in clusters]
    assert sorted(tls for found in members for tls in found) == sorted(row["tls_id"] for row in rows)
    by_id = {row["tls_id"]: row for row in rows}

    def apart(one: str, other: str) -> float:
        return haversine_m(by_id[one]["lat"], by_id[one]["lon"], by_id[other]["lat"], by_id[other]["lon"])

    for index, found in enumerate(members):
        assert found == sorted(found) and int(clusters[index]["tls_count"]) == len(found)
        for other in members[index + 1:]:
            assert all(apart(a, b) > radius for a in found for b in other)
        reached, frontier = {found[0]}, [found[0]]
        while frontier:
            current = frontier.pop()
            for candidate in found:
                if candidate not in reached and apart(current, candidate) <= radius:
                    reached.add(candidate)
                    frontier.append(candidate)
        assert reached == set(found)
        widest = max((apart(a, b) for a in found for b in found), default=0.0)
        assert float(clusters[index]["max_pair_distance_m"]) == pytest.approx(widest, abs=0.051)
    assert [cluster["cluster_id"] for cluster in clusters] == [f"G{number:03d}" for number in range(1, len(clusters) + 1)]
    shuffled = list(rows)
    random.shuffle(shuffled)
    again = on.cluster_tls_candidates(shuffled, radius_m=radius)
    assert sorted(cluster["tls_ids"] for cluster in again) == sorted(cluster["tls_ids"] for cluster in clusters)


def test_a_cluster_can_be_much_wider_than_its_radius():
    """REFUTED assumption: a signal cluster is at most one radius across. Clusters are chains: five signals 28 m
    apart in a row are one cluster of 113 m under a radius of 60 m."""
    clusters = on.cluster_tls_candidates(_rows([(east, 0) for east in range(5)]), radius_m=60.0)
    assert len(clusters) == 1 and float(clusters[0]["max_pair_distance_m"]) > 100.0


# map coordinates ----------------------------------------------------------------------------------------------

@given(lat=_LAT, lon=_LON)
def test_the_map_shift_applies_in_mainland_china_only_and_stays_small(lat, lon):
    """TESTED: outside mainland China (and in Hong Kong, Macau and Taiwan) a coordinate is returned as it is;
    inside it moves by less than a hundredth of a degree."""
    shifted = on.wgs84_to_gcj02(lat, lon)
    if on.is_mainland_china_coordinate(lat, lon):
        assert 0 < abs(shifted[0] - lat) + abs(shifted[1] - lon) and abs(shifted[0] - lat) < 0.01
        assert abs(shifted[1] - lon) < 0.01
    else:
        assert shifted == (lat, lon)
    for place in ((22.3, 114.2), (22.2, 113.55), (25.03, 121.56), (53.55, 10.0), (35.68, 139.76)):
        assert on.wgs84_to_gcj02(*place) == place


# driving side -------------------------------------------------------------------------------------------------

def test_the_driving_side_of_a_country_over_every_code_and_tag():
    """PROVED-EXHAUSTIVE over the 76 left-hand codes, 26 x 26 two-letter codes and the values of a
    ``driving_side`` tag: an explicit ``left`` or ``right`` tag wins in any casing; else a code gives left
    exactly when it is in the list; without tag and code there is no side."""
    assert len(ts.LEFT_HAND_COUNTRIES) == 76
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    for code in ("".join(pair) for pair in itertools.product(letters, repeat=2)):
        expected = "left" if code in ts.LEFT_HAND_COUNTRIES else "right"
        assert ts.side_from_country_tags({"ISO3166-1:alpha2": code}) == (expected, code)
        assert ts.side_from_country_tags({"ISO3166-1": f" {code.lower()} "}) == (expected, code)
        for tagged in ("left", "right", " Left ", "RIGHT"):
            assert ts.side_from_country_tags({"ISO3166-1": code, "driving_side": tagged}) \
                == (tagged.strip().lower(), code)
        for other in ("", "both", "unknown"):
            assert ts.side_from_country_tags({"ISO3166-1": code, "driving_side": other}) == (expected, code)
    assert ts.side_from_country_tags({}) == (None, None) == ts.side_from_country_tags({"driving_side": "middle"})
    assert ts.side_from_country_tags({"driving_side": "left"}) == ("left", None)


def _downloads(outcome: str):
    calls = []

    def download(query, **options):
        calls.append(query)
        if outcome == "fails":
            raise OSError("504")
        elements = {"nothing": [], "left_code": [{"tags": {"ISO3166-1": "IE", "name": "Ireland"}}],
                    "right_code": [{"tags": {"ISO3166-1": "DE"}}],
                    "untagged_then_left": [{"tags": {}}, {"tags": {"driving_side": "left"}}],
                    "no_tags": [{}]}[outcome]
        return json.dumps({"elements": elements}).encode()

    return download, calls


def test_the_resolved_side_over_every_request_region_and_lookup_outcome(monkeypatch):
    """PROVED-EXHAUSTIVE over 3 requests (in three spellings) x 3 answers of the bundled boundaries x 6 outcomes
    of the country lookup (162 runs): the side is always ``left`` or ``right``; an explicit request is used as
    given without a lookup; ``auto`` asks for the country only when the boundaries do not decide; the gate is
    ``review_required`` exactly when the side is the default right-hand one for want of an answer, and then a
    reason is given; the status is ``not_applicable``, ``measured`` or ``blocked``; a failing lookup is tried
    four times."""
    outcomes = ("fails", "nothing", "left_code", "right_code", "untagged_then_left", "no_tags")
    looked_up = {"left_code": "left", "right_code": "right", "untagged_then_left": "left"}
    for requested, region, outcome in itertools.product(("auto", "left", "right"), ("left", "right", None), outcomes):
        for spelling in (requested, requested.upper(), f" {requested} "):
            monkeypatch.setattr(ts, "side_of_area", lambda *box, region=region: {"traffic_side": region})
            download, calls = _downloads(outcome)
            pauses = []
            result = ts.resolve_traffic_side(spelling, "9.9,53.5,10.1,53.6", overpass_url="https://overpass.invalid",
                                             download_func=download, sleep=pauses.append)
            assert result["traffic_side"] in {"left", "right"} and result["requested"] == requested
            assert result["status"] in {"not_applicable", "measured", "blocked"}
            if requested != "auto":
                expected = (requested, "request", "not_applicable", "pass", 0)
            elif region is not None:
                expected = (region, "country_boundaries", "measured", "pass", 0)
            elif outcome in looked_up:
                expected = (looked_up[outcome], "osm_country_boundary", "measured", "pass", 1)
            else:
                expected = ("right", "default", "blocked", "review_required", 4 if outcome == "fails" else 1)
            assert (result["traffic_side"], result["source"], result["status"], result["gate"], len(calls)) == expected
            assert (result["gate"] == "review_required") == (result["source"] == "default") == ("reason" in result)
            assert pauses == ([10.0, 30.0, 60.0] if expected[4] == 4 else [])
    monkeypatch.undo()
    for requested in ("", None):
        assert ts.resolve_traffic_side(requested, "9.9,53.5,10.1,53.6", overpass_url="u")["requested"] == "auto"
    for requested in ("both", "centre", "lefthand"):
        with pytest.raises(ValueError):
            ts.resolve_traffic_side(requested, "9.9,53.5,10.1,53.6", overpass_url="u")


@given(lon=st.floats(-179, 179), lat=st.floats(-60, 75), half=st.sampled_from([0.01, 0.05, 0.2]),
       shrink=st.floats(0.1, 0.9))
def test_the_bundled_boundaries_give_one_side_or_none_and_a_smaller_right_hand_box_stays_right_hand(lon, lat, half,
                                                                                                  shrink):
    """TESTED: any box gets ``left``, ``right`` or no decision, and the same answer when asked again; a box that
    is right-hand (further than the margin from left-hand land) keeps that answer when it shrinks around its
    centre; a box is undecided only within the margin of left-hand land."""
    box = (lon - half, lat - half, lon + half, lat + half)
    answer = side_of_area(*box)
    assert answer["traffic_side"] in {"left", "right", None} and side_of_area(*box) == answer
    assert answer["margin_degrees"] == MARGIN_DEGREES
    if answer["traffic_side"] == "right":
        inner = (lon - half * shrink, lat - half * shrink, lon + half * shrink, lat + half * shrink)
        assert side_of_area(*inner)["traffic_side"] == "right"
        assert answer["degrees_to_left_hand_land"] > MARGIN_DEGREES
    else:
        assert answer["degrees_to_left_hand_land"] <= MARGIN_DEGREES


def test_a_piece_of_sea_inside_a_left_hand_box_is_right_hand():
    """REFUTED assumption: a part of a left-hand area is left-hand. The side is a matter of distance to mapped
    land: London is left-hand, and a box in the North Sea 40 km off Norfolk (no road there) is right-hand. An
    island that the 1:10m boundaries lack and that lies more than 5.5 km from mapped left-hand land would be
    built right-hand without a review item; none was looked for."""
    assert side_of_area(-0.2, 51.4, 0.0, 51.6)["traffic_side"] == "left"
    assert side_of_area(2.3, 53.0, 2.4, 53.1)["traffic_side"] == "right"
