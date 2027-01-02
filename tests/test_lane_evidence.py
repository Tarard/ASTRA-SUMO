"""Lanes seen on aerial photos: which readings count, what of it becomes evidence, and how it is stated on the map."""
from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from astra_sumo.core.network.lane_decisions import write_decision_page
from astra_sumo.core.network.lane_readings import _leads_as_painted, audit_lane_readings, cars_of, what_counts
from astra_sumo.core.osm_lane_evidence import state_lane_evidence

LAT = 50.0
EAST = 111_320.0 * math.cos(math.radians(LAT))


def lane(kind: str = "car", arrow: str = "unreadable", from_m: float | None = None) -> dict[str, Any]:
    return {"kind": kind, "arrow": arrow, "from_m": from_m}


def reading(name: str, *lanes: dict[str, Any], sure: str = "clear", beyond: int = 0, stop: float | None = 0.0) -> dict[str, Any]:
    return {"id": name, "lanes": list(lanes), "stop_line_m": stop, "beyond_island": beyond, "sure": sure, "seen": "lines"}


# Which readings count


def test_two_readings_with_one_number_count_and_keep_what_both_saw() -> None:
    counts, basis = what_counts(reading("1", lane(arrow="left", from_m=36.0), lane(arrow="through")),
                                reading("1", lane(arrow="left", from_m=44.0), lane(arrow="through;right"), lane("cycle"), sure="likely"))
    assert basis == "two_readings" and cars_of(counts) == 2
    # One arrow they share and one they do not; the lane begins between the two places.
    assert [(row["arrow"], row["from_m"]) for row in counts["lanes"]] == [("left", 40.0), ("unreadable", None)]


@pytest.mark.parametrize(("first", "second", "third", "expected"), [
    (reading("1", lane()), reading("1", lane(), lane()), None, (None, "third_reading")),
    (reading("1", lane(), sure="likely"), reading("1", lane(), sure="likely"), None, (None, "third_reading")),  # nobody is clear
    (reading("1", lane()), reading("1", lane(), lane()), reading("1", lane(), lane(), sure="likely"), (2, "third_reading")),
    (reading("1", lane()), reading("1", lane(), sure="no"), reading("1", lane(), sure="no"), (None, "nobody_can_tell")),
    (reading("1", lane()), None, None, (None, "a_reading_is_missing")),
])
def test_readings_that_differ_need_a_third_look(first: Any, second: Any, third: Any, expected: tuple[int | None, str]) -> None:
    counts, basis = what_counts(first, second, third)
    assert (None if counts is None else cars_of(counts), basis) == expected


def test_a_person_counts_before_every_other_reading() -> None:
    both = reading("1", lane(), lane())
    assert what_counts(both, both, person=reading("1", lane()))[1] == "person"
    assert what_counts(both, both, person=reading("1", lane(), sure="no"))[1] == "two_readings"  # a person who cannot tell says nothing


def test_lanes_on_two_roads_side_by_side_are_the_lanes_of_one_street(tmp_path: Path) -> None:
    """The map draws the turning lane as a way of its own: both readers count three lanes wherever they look. A slip road that they count by itself is another thing."""
    lanes, beside = {"1": 2, "2": 1, "3": 1, "4": 1}, {"1": {"e2": 1}, "2": {"e1": 2}, "3": {"e4": 1}, "4": {"e3": 1}}
    seen = [reading("1", lane(), lane(), lane()), reading("2", lane(), lane(), lane()), reading("3", lane(), lane()), reading("4", lane())]
    report = _audit(tmp_path, lanes, seen, seen, beside=beside)
    assert (report["agree_with_the_network"], report["to_be_checked"]) == (3, 1)


def _audit(folder: Path, lanes_in_network: dict[str, int], first: list[dict[str, Any]], second: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "network.json").write_text(json.dumps({"schema": "astra.approach-network/v1", "net_sha256": "0", "approaches": [
        {"approach": name, "edge_id": f"e{name}", "junction_id": "j", "name": "", "lon": 10.0, "lat": LAT, "heading_deg": 90.0, "ways": ["1"], "car_lanes": count,
         "roads_beside": more.get("beside", {}).get(name, {})}
        for name, count in lanes_in_network.items()]}), encoding="utf-8")
    more.pop("beside", None)
    files = []
    for number, rows in enumerate((first, second)):
        files.append(folder / f"reading{number}.json")
        files[-1].write_text(json.dumps({"schema": "astra.lane-readings/v1", "readings": rows}), encoding="utf-8")
    if "checks" in more:
        (folder / "checks.json").write_text(json.dumps({"checks": more.pop("checks")}), encoding="utf-8")
        more["checks_file"] = folder / "checks.json"
    return audit_lane_readings(network_file=folder / "network.json", readings_files=files, output_dir=folder / "out", **more)


def test_a_number_that_differs_is_a_correction_only_after_somebody_tried_to_refute_it(tmp_path: Path) -> None:
    lanes = {"1": 1, "2": 1, "3": 2, "4": 3}
    seen = [reading("1", lane(), lane()), reading("2", lane(), lane()), reading("3", lane(), lane()), reading("4", lane(), lane(), beyond=1)]
    report = _audit(tmp_path / "a", lanes, seen, seen)
    # The fourth road of the network holds the slip road behind the island as well: that is right.
    assert (report["agree_with_the_network"], report["corrections"], report["to_be_checked"]) == (2, 0, 2)
    report = _audit(tmp_path / "b", lanes, seen, seen, checks=[{"id": "1", "stands": True, "why": "two arrows"}, {"id": "2", "stands": False, "why": "parked cars"}])
    assert (report["corrections"], report["more_lanes_than_the_network"], report["open_for_a_person"]) == (1, 1, 1)
    evidence = json.loads(Path(report["evidence_file"]).read_text(encoding="utf-8"))["approaches"]
    assert {row["approach"]: row["verdict"] for row in evidence} == {"1": "corrected", "3": "agrees", "4": "agrees"}
    assert json.loads(Path(report["open_file"]).read_text(encoding="utf-8"))["approaches"] == [{"approach": "2", "why": "parked cars"}]


def test_a_road_without_any_lane_is_not_mended_by_a_number(tmp_path: Path) -> None:
    seen = [reading("1", lane("bus"))]
    report = _audit(tmp_path, {"1": 1}, seen, seen, checks=[{"id": "1", "stands": True, "why": ""}])
    assert (report["corrections"], report["open_for_a_person"]) == (0, 1)


def test_a_photo_does_not_overrule_a_map_that_is_newer(tmp_path: Path) -> None:
    seen, stands = [reading("1", lane(), lane()), reading("2", lane(), lane())], [{"id": name, "stands": True, "why": ""} for name in "12"]
    (tmp_path / "changes.json").write_text('{"1": "2026-09-27", "2": "2023-05-01"}', encoding="utf-8")
    report = _audit(tmp_path / "a", {"1": 1, "2": 1}, seen, seen, checks=stands, map_changes_file=tmp_path / "changes.json", photo_date="2026-03-15")
    assert (report["corrections"], report["open_for_a_person"]) == (1, 1)
    assert json.loads(Path(report["open_file"]).read_text(encoding="utf-8"))["approaches"] == [{"approach": "1", "why": "the_map_is_newer_than_the_photo"}]


def test_a_building_site_goes_to_a_person_and_counts_further_back_need_two_equal_readings(tmp_path: Path) -> None:
    seen, stands = [{**reading("1", lane(), lane()), "works": True}, reading("2", lane(), lane())], [{"id": name, "stands": True, "why": ""} for name in "12"]
    for name, cars in (("a", [2, 2, 1]), ("b", [2, 1, 1])):
        (tmp_path / f"{name}.json").write_text(json.dumps({"places_m": [10, 30, 60], "readings": [{"id": "2", "cars": cars}]}), encoding="utf-8")
    report = _audit(tmp_path / "x", {"1": 1, "2": 1}, seen, seen, checks=stands, behind_files=[tmp_path / "a.json", tmp_path / "b.json"])
    (row,) = json.loads(Path(report["evidence_file"]).read_text(encoding="utf-8"))["approaches"]
    assert (row["approach"], row["behind"]) == ("2", [[10, 2], [60, 1]])
    assert json.loads(Path(report["open_file"]).read_text(encoding="utf-8"))["approaches"] == [{"approach": "1", "why": "a_building_site"}]


def test_photo_and_official_table_together_settle_a_place_and_a_person_the_rest(tmp_path: Path) -> None:
    """1: both say two where the network has one. 2: they differ. 3: the photo is silent, the table has the network's number. 4: silent, and the table has another."""
    seen = [reading("1", lane(arrow="left"), lane()), reading("2", lane(), lane()), reading("3", lane(), sure="no"), reading("4", lane(), sure="no")]
    (tmp_path / "table.json").write_text('{"1": 2, "2": 3, "3": 1, "4": 2}', encoding="utf-8")
    (tmp_path / "third.json").write_text(json.dumps({"schema": "astra.lane-readings/v1", "readings": seen[2:]}), encoding="utf-8")
    sources = {"official_file": tmp_path / "table.json", "third_file": tmp_path / "third.json"}
    report = _audit(tmp_path / "a", dict.fromkeys("1234", 1), seen, seen, **sources)
    rows = {row["approach"]: row["verdict"] for row in json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))["rows"]}
    assert rows == {"1": "corrected", "2": "open", "3": "agrees", "4": "open"}
    # The person gives numbers alone. What the readers saw of the lanes goes with the number that they share.
    (tmp_path / "person.json").write_text(json.dumps({"schema": "astra.lane-readings/v1", "readings": [{"id": "2", "cars": 2}, {"id": "4", "cars": 0, "sure": "no"}]}), encoding="utf-8")
    report = _audit(tmp_path / "b", dict.fromkeys("1234", 1), seen, seen, person_file=tmp_path / "person.json", **sources)
    evidence = {row["approach"]: row for row in json.loads(Path(report["evidence_file"]).read_text(encoding="utf-8"))["approaches"]}
    assert (evidence["2"]["verdict"], evidence["2"]["basis"], len(evidence["2"]["lanes"])) == ("corrected", "person", 2) and "4" not in evidence


def test_the_page_for_a_person_holds_the_open_places_alone(tmp_path: Path) -> None:
    seen = [reading("1", lane(), lane()), reading("2", lane())]
    (tmp_path / "table.json").write_text('{"1": 3}', encoding="utf-8")
    report = _audit(tmp_path / "a", {"1": 1, "2": 1}, seen, seen, official_file=tmp_path / "table.json")
    photos = tmp_path / "views" / "photos"
    photos.mkdir(parents=True)
    for name in ("1.jpg", "1-back.jpg"):
        (photos / name).write_bytes(b"jpeg")
    (tmp_path / "views" / "approaches.json").write_text(json.dumps({"schema": "astra.approach-photos/v1", "imagery": [{"attribution": "Test <city>", "licence": "CC0"}], "approaches": [
        {"approach": "1", "near": "photos/1.jpg", "back": "photos/1-back.jpg"}, {"approach": "2", "near": "photos/2.jpg", "back": "photos/2-back.jpg"}]}), encoding="utf-8")
    links = [{"label": "View", "url": "https://example.org/@{back_lat},{back_lon}?heading={heading}"}]
    page = write_decision_page(audit_file=report["report_file"], photos_dir=tmp_path / "views", output_dir=tmp_path / "page", links=links)
    text = Path(page["page"]).read_text(encoding="utf-8")
    data = json.loads(text.split('id="data">')[1].split("</script>")[0])
    assert page["approaches"] == 1 and [(item["id"], item["network"], item["readers"], item["official"]) for item in data["items"]] == [("1", 1, 2, 3)]
    # The road leads east: the place to look from lies west of the stop line.
    assert data["items"][0]["links"] == ["https://example.org/@50.000000,9.999860?heading=90"] and "Test &lt;city&gt;, CC0" in text
    with pytest.raises(ValueError, match="https"):
        write_decision_page(audit_file=report["report_file"], photos_dir=tmp_path / "views", output_dir=tmp_path / "other", links=[{"label": "x", "url": "javascript:alert(1)"}])


def test_a_reading_that_is_not_in_the_form_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not in the form"):
        _audit(tmp_path, {"1": 1}, [reading("1", lane("tram"))], [reading("1", lane())])


@pytest.mark.parametrize(("arrow", "lead", "same"), [("through", "s", True), ("through", "rs", False), ("through;right", "Rs", True), ("left", "L", True), ("left", "s", False),
                                                      ("left", "lt", True), ("right", "", False)])
def test_a_lane_leads_where_its_arrow_points_and_nowhere_else(arrow: str, lead: str, same: bool) -> None:
    assert _leads_as_painted(arrow, lead) is same


# What is stated on the map


def _map(ways: dict[str, tuple[list[tuple[str, float, float]], dict[str, str]]], relations: str = "") -> ET.Element:
    """A map of straight streets: nodes in metres east and north of (10, 50)."""
    nodes = {name: (x, y) for points, _tags in ways.values() for name, x, y in points}
    return ET.fromstring("<osm>" + "".join(f'<node id="{name}" lon="{10 + x / EAST:.9f}" lat="{LAT + y / 110_574.0:.9f}"/>' for name, (x, y) in nodes.items())
                         + "".join(f'<way id="{way}">' + "".join(f'<nd ref="{name}"/>' for name, _x, _y in points)
                                   + "".join(f'<tag k="{key}" v="{value}"/>' for key, value in tags.items()) + "</way>" for way, (points, tags) in ways.items())
                         + relations + "</osm>")


def _state(tmp_path: Path, root: ET.Element, *approaches: dict[str, Any]) -> dict[str, Any]:
    """Each approach: x and y of its stop line in metres, heading, lanes, and the verdict."""
    rows = [{"approach": str(number), "lon": 10 + row["x"] / EAST, "lat": LAT + row["y"] / 110_574.0, "heading_deg": row["heading"], "ways": row.get("ways", []),
             "lanes": row["lanes"], "stop_line_m": row.get("stop", 0.0), "basis": "two_readings", "verdict": row.get("verdict", "corrected"), "arrows": row.get("arrows"), "behind": row.get("behind")}
            for number, row in enumerate(approaches, 1)]
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps({"schema": "astra.lane-evidence/v1", "approaches": rows}), encoding="utf-8")
    return state_lane_evidence(root, path)


def _roads(root: ET.Element) -> list[tuple[list[str], dict[str, str]]]:
    return [([node.get("ref", "") for node in way.findall("nd")], {tag.get("k", ""): tag.get("v", "") for tag in way.findall("tag")}) for way in root.findall("way")]


def _at(root: ET.Element, x: float) -> dict[str, str]:
    """The tags of the street along the axis at ``x`` metres."""
    place = {node.get("id"): (float(node.get("lon", "0")) - 10) * EAST for node in root.findall("node")}
    return next(tags for nodes, tags in _roads(root) if min(place[node] for node in nodes) <= x <= max(place[node] for node in nodes) and tags.get("name") == "A")


MAIN = {"highway": "secondary", "name": "A"}


def test_a_turning_lane_that_the_map_lacks_is_cut_out_where_it_begins(tmp_path: Path) -> None:
    root = _map({"1": ([("1", -300, 0), ("2", 0, 0)], {**MAIN, "lanes": "2"}), "2": ([("3", 0, -100), ("2", 0, 0), ("4", 0, 100)], {"highway": "secondary", "name": "B"})})
    report = _state(tmp_path, root, {"x": -10, "y": 0, "heading": 90, "lanes": [lane(arrow="left", from_m=40), lane(arrow="through;right")]})
    assert (report["approaches_stated"], report["ways_cut"]) == (1, 1)
    near, behind = _at(root, -30), _at(root, -100)
    assert (near["lanes:forward"], near["lanes:backward"], near["lanes"], near["turn:lanes:forward"]) == ("2", "1", "3", "left|through;right")
    assert behind.get("lanes:forward", "1") == "1" and "turn:lanes:forward" not in behind
    # The new lane begins 40 m before the stop line, which lies 10 m before the crossing.
    assert _at(root, -49).get("lanes:forward") == "2" and _at(root, -51).get("lanes:forward") != "2"


def test_the_other_direction_keeps_its_lanes(tmp_path: Path) -> None:
    root = _map({"1": ([("1", -300, 0), ("2", 0, 0)], {**MAIN, "lanes": "4"})})
    _state(tmp_path, root, {"x": 0, "y": 0, "heading": 90, "lanes": [lane()]})
    assert (_at(root, -50)["lanes:forward"], _at(root, -50)["lanes:backward"], _at(root, -50)["lanes"]) == ("1", "2", "3")


def test_no_lane_is_taken_away_further_back_unless_the_lanes_were_counted_there(tmp_path: Path) -> None:
    def street() -> ET.Element:
        return _map({"1": ([("1", -300, 0), ("2", -30, 0)], {**MAIN, "oneway": "yes", "lanes": "3"}), "2": ([("2", -30, 0), ("3", 0, 0)], {**MAIN, "oneway": "yes", "lanes": "3"})})

    seen = {"x": 0, "y": 0, "heading": 90, "lanes": [lane(), lane()]}
    _state(tmp_path, root := street(), seen)
    assert (_at(root, -10)["lanes"], _at(root, -50)["lanes"]) == ("2", "3")
    _state(tmp_path, root := street(), {**seen, "behind": [[20, 2], [60, 2], [100, 3]]})
    assert [_at(root, x)["lanes"] for x in (-10, -50, -75, -85, -200)] == ["2", "2", "2", "3", "3"]
    # Behind the last place that both counted a lane ends where it was seen to begin.
    _state(tmp_path, root := street(), {**seen, "lanes": [lane(from_m=70), lane()], "behind": [[20, 2], [40, 2]]})
    assert [_at(root, x)["lanes"] for x in (-10, -60, -80)] == ["2", "2", "1"]


def test_where_the_road_parts_nothing_is_said_of_the_road_before(tmp_path: Path) -> None:
    root = _map({"1": ([("1", -300, 0), ("2", -60, 0)], {**MAIN, "oneway": "yes", "lanes": "2"}), "2": ([("2", -60, 0), ("3", 0, 0)], {**MAIN, "oneway": "yes", "lanes": "1"}),
                 "3": ([("2", -60, 0), ("4", 0, -20)], {"highway": "secondary_link", "oneway": "yes", "lanes": "1"})})
    _state(tmp_path, root, {"x": 0, "y": 0, "heading": 90, "lanes": [lane(), lane(), lane()]})
    assert (_at(root, -30)["lanes"], _at(root, -100)["lanes"]) == ("3", "2")


def test_a_bus_lane_that_nobody_tagged_is_closed_to_cars(tmp_path: Path) -> None:
    root = _map({"1": ([("1", -300, 0), ("2", 0, 0)], {**MAIN, "oneway": "yes", "lanes": "3", "turn:lanes": "left|through|none"})})
    _state(tmp_path, root, {"x": 0, "y": 0, "heading": 90, "lanes": [lane(arrow="left"), lane(arrow="through"), lane("bus", "none")]})
    tags = _at(root, -50)
    assert (tags["lanes"], tags["bus:lanes"], tags["vehicle:lanes"], tags["turn:lanes"]) == ("3", "yes|yes|designated", "yes|yes|no", "left|through|none")


def test_arrows_are_stated_where_the_number_is_right_and_the_map_has_others(tmp_path: Path) -> None:
    root = _map({"1": ([("1", -300, 0), ("2", 0, 0)], {**MAIN, "oneway": "yes", "lanes": "2", "turn:lanes": "through|through;right"})})
    seen = {"x": 0, "y": 0, "heading": 90, "lanes": [lane(arrow="through"), lane(arrow="right")], "verdict": "agrees"}
    assert _state(tmp_path, root, seen)["status"] == "no_effect"
    assert _state(tmp_path, root, {**seen, "arrows": "corrected"})["approaches_stated"] == 1
    assert (_at(root, -50)["turn:lanes"], _at(root, -50)["lanes"]) == ("through|right", "2")
    assert _state(tmp_path, root, {**seen, "arrows": "corrected"})["status"] == "no_effect"  # the map has them now


def test_behind_a_foot_crossing_with_a_light_the_road_goes_on_as_it_came_but_not_through_a_crossing_of_roads(tmp_path: Path) -> None:
    ways = {"1": ([("1", -400, 0), ("2", 0, 0), ("3", 400, 0)], {**MAIN, "oneway": "yes", "lanes": "1"}), "2": ([("4", -200, -50), ("5", -200, 0)], {"highway": "residential"})}
    root = _map({**ways, "3": ([("6", 300, -50), ("3", 400, 0)], {"highway": "secondary"})})
    _state(tmp_path, root, {"x": 0, "y": 0, "heading": 90, "lanes": [lane(), lane()]})
    assert {_at(root, x)["lanes"] for x in (-390, -100, 50, 390)} == {"2"}
    root = _map({"1": ([("1", -400, 0), ("7", -60, 0), ("2", 0, 0)], {**MAIN, "oneway": "yes", "lanes": "1"}),
                 "2": ([("4", -60, -50), ("7", -60, 0), ("5", -60, 50)], {"highway": "primary"})})
    _state(tmp_path, root, {"x": 0, "y": 0, "heading": 90, "lanes": [lane(), lane()]})
    assert (_at(root, -30)["lanes"], _at(root, -100)["lanes"]) == ("2", "1")


def test_an_approach_that_the_map_has_right_keeps_its_road(tmp_path: Path) -> None:
    """Two lights on one way: at the first two lanes were seen, at the second the map is right with one."""
    root = _map({"1": ([("1", -300, 0), ("2", 0, 0), ("3", 200, 0)], {**MAIN, "oneway": "yes", "lanes": "1"})})
    _state(tmp_path, root, {"x": 0, "y": 0, "heading": 90, "lanes": [lane(), lane()]}, {"x": 200, "y": 0, "heading": 90, "lanes": [lane()], "verdict": "agrees"})
    assert (_at(root, -50)["lanes"], _at(root, 100)["lanes"]) == ("2", "1")


def test_a_restriction_names_the_piece_that_reaches_its_node(tmp_path: Path) -> None:
    relation = ('<relation id="9"><member type="way" ref="1" role="from"/><member type="node" ref="2" role="via"/><member type="way" ref="2" role="to"/>'
                '<tag k="type" v="restriction"/><tag k="restriction" v="no_left_turn"/></relation>')
    root = _map({"1": ([("1", -300, 0), ("2", 0, 0)], {**MAIN, "lanes": "2"}), "2": ([("2", 0, 0), ("4", 0, 100)], {"highway": "secondary", "name": "B"})}, relation)
    _state(tmp_path, root, {"x": 0, "y": 0, "heading": 90, "lanes": [lane(from_m=40), lane()]})
    named = root.find("relation/member").get("ref")
    piece = next(way for way in root.findall("way") if way.get("id") == named)
    assert piece.findall("nd")[-1].get("ref") == "2" and int(named) % 10**12 == 1


def test_nothing_is_changed_where_the_map_has_the_lanes_or_no_road_lies(tmp_path: Path) -> None:
    root = _map({"1": ([("1", -300, 0), ("2", 0, 0)], {**MAIN, "lanes": "3", "lanes:forward": "2", "lanes:backward": "1"})})
    before = ET.tostring(root)
    report = _state(tmp_path, root, {"x": 0, "y": 0, "heading": 90, "lanes": [lane(), lane()]}, {"x": 0, "y": 500, "heading": 90, "lanes": [lane()]})
    assert [row["status"] for row in report["approaches"]] == ["no_effect", "blocked"] and report["status"] == "no_effect"
    assert ET.tostring(root) == before
