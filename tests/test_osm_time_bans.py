"""Bans by time: read for the modelled day and hours, written beside the network, and never guessed."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.osm_time_bans import car_bans, holding_intervals, read_window, write_time_bans
from astra_sumo.core.osm_workflow.cleanup import _time_ban_warnings

TUESDAY = read_window("2026-12-01T06:00/2026-12-01T10:00")


def _hours(spans: list[tuple[datetime, datetime]]) -> list[str]:
    return [f"{low:%H:%M}-{high:%H:%M}" for low, high in spans]


@pytest.mark.parametrize("condition,expected", [
    ("05:30-22:00", ["06:00-10:00"]),                     # Langstrasse, Zurich (way 1211302819)
    ("(22:00-03:00)", []),                                # Roggenstrasse, Zurich: a ban at night
    ("(20:00-07:00)", ["06:00-07:00"]),                   # the night before reaches into the morning
    ("(Su 03:00-12:00)", []),                             # Grosse Elbstrasse, Hamburg: Sundays only
    ("(Mo-Fr 07:00-09:00)", ["07:00-09:00"]),
    ("(Sa-Tu 07:00-09:00)", ["07:00-09:00"]),             # a range of days over the end of the week
    ("(Mo,We 07:00-09:00)", []),
    ("(Mo,Tu 07:00-09:00)", ["07:00-09:00"]),
    ("(Mo-Su 00:00-07:00,09:00-24:00)", ["06:00-07:00", "09:00-10:00"]),
    ("(2025 Dec 14-2026 Dec 31)", ["06:00-10:00"]),       # Museumstrasse, Zurich: closed for works
    ("(2025 Dec 10-2026 Nov 30)", []),
    ("(Nov 15-Mar 15)", ["06:00-10:00"]),                 # every winter
    ("(Dec 01 08:00-09:00)", ["08:00-09:00"]),
    ("(Nov-Mar)", ["06:00-10:00"]),
    ("(Nov-Mar 07:00-09:00)", ["07:00-09:00"]),
    ("(Apr-Nov)", []),
    ("24/7", ["06:00-10:00"]),
])
def test_a_condition_holds_at_its_hours_on_its_days(condition: str, expected: list[str]) -> None:
    spans, unread = holding_intervals(condition, *TUESDAY)
    assert _hours(spans) == expected and unread == []


def test_what_is_not_read_is_named_and_closes_nothing() -> None:
    spans, unread = holding_intervals("(Su-Th 21:30-05:30, Fr 21:30-06:30; PH 00:00-07:30,21:30-24:00)", *TUESDAY)
    assert spans == [] and unread == ["ph 00:00-07:30,21:30-24:00"]
    # The weekdays of a list are read although the holidays in it are not.
    for condition in ("(Mo-Fr,PH 07:00-09:00)", "(PH,Mo-Fr 07:00-09:00)"):
        spans, unread = holding_intervals(condition, *TUESDAY)
        assert _hours(spans) == ["07:00-09:00"] and unread == ["ph"]
    assert holding_intervals("(weight>7.5)", *TUESDAY) == ([], ["weight>7.5"])
    assert holding_intervals("(summer)", *TUESDAY) == ([], ["summer"])


@pytest.mark.parametrize("tags,direction,expected", [
    ({"motorcar:conditional": "no @ (07:00-09:00)"}, "forward", ["07:00-09:00"]),
    # The more specific key decides: cars stay allowed although motor vehicles are not.
    ({"motor_vehicle:conditional": "no @ (07:00-09:00)", "motorcar": "yes"}, "forward", []),
    ({"access": "destination", "motor_vehicle:conditional": "no @ (07:00-09:00)"}, "forward", ["07:00-09:00"]),
    # A ban for one direction closes that direction only.
    ({"motor_vehicle:backward:conditional": "no @ (07:00-09:00)"}, "forward", []),
    ({"motor_vehicle:backward:conditional": "no @ (07:00-09:00)"}, "backward", ["07:00-09:00"]),
    # The last clause that holds decides.
    ({"motorcar:conditional": "no @ (06:00-10:00); yes @ (08:00-09:00)"}, None, ["06:00-08:00", "09:00-10:00"]),
    # Who may deliver there is no closure.
    ({"motor_vehicle:conditional": "delivery @ (05:00-11:00)"}, "forward", []),
    # A ban that a condition lifts for some hours: the network keeps such a road open.
    ({"motor_vehicle": "no", "motor_vehicle:conditional": "yes @ (08:00-09:00)"}, "forward", ["06:00-08:00", "09:00-10:00"]),
])
def test_the_most_specific_key_that_holds_decides(tags: dict[str, str], direction: str | None, expected: list[str]) -> None:
    assert _hours(car_bans(tags, direction, *TUESDAY)[0]) == expected


@pytest.mark.parametrize("text", ["2026-12-01", "2026-12-01T10:00/2026-12-01T06:00", "2026-12-01T06:00+01:00/2026-12-01T10:00+01:00", ""])
def test_a_window_that_is_not_two_local_times_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="scenario_window"):
        read_window(text)


def _inputs(tmp_path: Path) -> tuple[Path, Path]:
    osm = tmp_path / "a.osm.xml"
    osm.write_text("""<osm><way id="7"><tag k="highway" v="residential"/><tag k="name" v="Market"/>
        <tag k="motorcar:conditional" v="no @ (07:00-09:00)"/></way>
        <way id="8"><tag k="highway" v="residential"/><tag k="motorcar:conditional" v="no @ (22:00-03:00)"/></way>
        <way id="9"><tag k="highway" v="footway"/><tag k="bicycle:conditional" v="no @ (22:00-03:00)"/></way></osm>""", encoding="utf-8")
    net = tmp_path / "a.net.xml"
    net.write_text("<net>" + "".join(
        f'<edge id="{edge}" from="a" to="b"><lane id="{edge}_0" index="0" allow="{allow}" length="10" speed="9" shape="0,0 10,0"/></edge>'
        for edge, allow in (("7#0", "passenger"), ("-7#0", "passenger"), ("7#1", "bus"), ("8", "passenger"))) + "</net>", encoding="utf-8")
    return osm, net


def test_the_closing_file_holds_the_roads_cars_could_use_for_the_hours_of_the_ban(tmp_path: Path) -> None:
    osm, net = _inputs(tmp_path)
    before = net.read_bytes()
    report = write_time_bans(osm, net, tmp_path / "out" / "bans.add.xml", "2026-12-01T06:00/2026-12-01T10:00")
    assert report["status"] == "measured" and report["closed_edge_count"] == 2 and report["ways_with_a_condition_for_cars"] == 2
    [interval] = ET.parse(report["file"]).getroot().iter("interval")
    assert (interval.get("begin"), interval.get("end")) == ("3600", "10800")
    assert {row.get("id") for row in interval} == {"7#0", "-7#0"} and {row.get("disallow") for row in interval} == {"passenger private"}
    assert net.read_bytes() == before
    assert "Second 0 is 2026-12-01T06:00" in Path(report["file"]).read_text(encoding="utf-8")


def test_a_road_closed_but_for_some_hours_is_named_while_no_hours_are_given(tmp_path: Path) -> None:
    osm, net = _inputs(tmp_path)
    osm.write_text(osm.read_text(encoding="utf-8").replace('<tag k="name" v="Market"/>', '<tag k="motor_vehicle" v="no"/>'), encoding="utf-8")
    report = write_time_bans(osm, net, tmp_path / "bans.add.xml", None)
    assert report["open_although_banned_at_other_hours"] == {"edge_count": 2, "edges": ["7#0", "-7#0"]}
    [warning] = _time_ban_warnings(report)
    assert "scenario_window" in warning and "7#0" in warning
    assert _time_ban_warnings(write_time_bans(osm, net, tmp_path / "bans.add.xml", "2026-12-01T06:00/2026-12-01T10:00"))[0].startswith("OSM closes 2 edges")
    assert _time_ban_warnings(None) == []


def test_a_ban_goes_with_its_road_when_the_network_was_put_together_anew(tmp_path: Path) -> None:
    """Edge 7#0 is a part of edge 5 now, and a piece of it lies on 5#begin, where the road was cut; its other direction kept its name. The ban of
    way 7 holds for all of them. 5 is no id of way 7."""
    osm, old = _inputs(tmp_path)
    new = tmp_path / "new.net.xml"
    new.write_text("<net>" + "".join(
        f'<edge id="{edge}" from="a" to="b"><lane id="{edge}_0" index="0" allow="passenger" length="10" speed="9" shape="0,0 10,0"/></edge>'
        for edge in ("5", "5#begin", "-7#0")) + "</net>", encoding="utf-8")
    table = tmp_path / "new.old-edges.json"
    table.write_text(json.dumps({
        "7#0": {"edge": "5", "from_m": 0.0, "to_m": 9.0, "shift_m": -3.0, "also": [{"edge": "5#begin", "from_m": 6.0, "to_m": 9.0, "shift_m": 6.0}]},
        "8": {"inside": "junction"}}), encoding="utf-8")
    report = write_time_bans(osm, new, tmp_path / "bans.add.xml", "2026-12-01T06:00/2026-12-01T10:00", before=(old, table))
    [interval] = ET.parse(report["file"]).getroot().iter("interval")
    assert {row.get("id") for row in interval} == {"5", "5#begin", "-7#0"} and report["ways_with_a_condition_for_cars"] == 1


def test_without_hours_nothing_is_closed_and_the_ways_are_counted(tmp_path: Path) -> None:
    osm, net = _inputs(tmp_path)
    report = write_time_bans(osm, net, tmp_path / "bans.add.xml", None)
    assert (report["status"], report["reason"], report["file"]) == ("no_effect", "no_scenario_window", None)
    assert report["ways_with_a_condition_for_cars"] == 2 and not (tmp_path / "bans.add.xml").exists()
    night = write_time_bans(osm, net, tmp_path / "bans.add.xml", "2026-12-01T10:00/2026-12-01T12:00")
    assert (night["status"], night["reason"]) == ("no_effect", "no_ban_holds_in_the_window")
