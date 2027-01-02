"""What readers saw on the photos of the approaches, held against each other and against the network: the audit of the lane numbers.

``approach_photos`` draws the pictures. Readers (a model or a person) say which lanes they see at the stop line, without knowing what the network
has. ``audit_lane_readings`` decides by fixed rules what of it counts, compares it with the network, and writes what the build may use as evidence
(``osm_lane_evidence``):

1. Two blind readings with the same number of car lanes count when neither says that it cannot be told and at least one is clear.
2. Where they do not, a third reader looks, and his number counts when he can tell.
3. Anything else is open and goes to a person. What a person says counts before everything else.
4. A number that counts and is not the network's is a correction only after somebody has tried to show that it is wrong and failed (``checks``).
   A single source changes nothing: in December 2026 two readings without this check repaired 8 approaches and spoilt 6.

The newest source decides. Where the lane tags of the map were changed after the day of the photo (``map_changes_file``), the photo may show the
street as it was before, and the place goes to a person instead (Hamburg, January 2027: 5 of 54 corrections; a main road had got bus lanes).

A road of the network may hold the lanes of a slip road behind an island that the reader counts apart, so a network with both is right as well.
The readings carry their place and direction, not only the id of an edge, and can be used for a later version of the network.

**An official table** (``official_file``) is a second source beside the photo. Where both have the same number it is taken without further checks; where
they differ, or where the photo is silent and the table is not the network's number, a person decides. A table that is used here can not measure
the result any more.

A building site is no evidence for the street as it will be: a correction that rests on a reading with ``works`` goes to a person, too.

**Further back.** How many lanes the road has behind the stop line is a question of its own, asked for the corrections alone and again twice
(``behind_files``: the lanes for cars at some distances). A distance counts where both have the same number.

**Arrows** are judged apart (``arrows``), where the number counts by two readings that have the same arrow for every car lane. Where a lane of the
network leads elsewhere than its arrow they are a correction after the same attempt to refute them (a check with ``"about": "arrows"``).
"""
from __future__ import annotations

import itertools
import json
from collections import Counter
from pathlib import Path
from typing import Any

from ..artifact_io import write_json_atomic
from ..candidate_contracts import file_sha256
from .approach_photos import NETWORK_SCHEMA

READING_SCHEMA, EVIDENCE_SCHEMA = "astra.lane-readings/v1", "astra.lane-evidence/v1"
KINDS = ("car", "bus", "cycle")
ARROWS = ("left", "through", "right", "left;through", "through;right", "left;right", "left;through;right", "none", "unreadable")
SURE = ("clear", "likely", "no")
# The same lane, seen twice, begins at the mean of what both say. Further apart than this the larger number holds, and a lane that runs on beyond the
# picture for one of them does so: that takes away no room to queue.
_SAME_PLACE_M = 15.0

Reading = dict[str, Any]


def audit_lane_readings(*, network_file: str | Path, readings_files: list[str | Path], output_dir: str | Path, third_file: str | Path | None = None,
                        checks_file: str | Path | None = None, person_file: str | Path | None = None, map_changes_file: str | Path | None = None,
                        photo_date: str | None = None, behind_files: list[str | Path] | None = None, official_file: str | Path | None = None) -> dict[str, Any]:
    """Write ``lane-evidence.json``, ``lane-audit.json`` and ``open.json`` into ``output_dir``.

    ``network_file`` is the ``network.json`` of the pictures. ``readings_files`` are the two blind readings, ``third_file`` and ``person_file``
    readings of the same form, ``checks_file`` what became of the attempts to refute the corrections: ``{"checks": [{"id", "stands", "why"}]}``. ``map_changes_file`` says
    when the lane tags of the map last changed there, ``{"<approach>": "2026-09-27"}``, and ``photo_date`` when the newest photo was taken. ``behind_files``: two files
    ``{"places_m": [10, 20, ...], "readings": [{"id", "cars": [2, 2, null, ...]}]}``. ``official_file``: ``{"<approach>": lanes for cars}``.
    """
    network_file, output_dir = Path(network_file).resolve(strict=True), Path(output_dir).resolve()
    network = json.loads(network_file.read_text(encoding="utf-8"))
    if network.get("schema") != NETWORK_SCHEMA:
        raise ValueError(f"network_file has schema {NETWORK_SCHEMA}")
    if len(readings_files) != 2:
        raise ValueError("readings_files are the two blind readings")
    if (output_dir / "lane-audit.json").exists():
        raise ValueError("output_dir already holds an audit")
    first, second = (read_readings(path) for path in readings_files)
    third, person = (read_readings(path) if path else {} for path in (third_file, person_file))
    checks = {(str(row["id"]), row.get("about", "number")): row for row in json.loads(Path(checks_file).read_text(encoding="utf-8"))["checks"]} if checks_file else {}
    if bool(map_changes_file) != bool(photo_date):
        raise ValueError("map_changes_file and photo_date go together")
    changes = json.loads(Path(map_changes_file).read_text(encoding="utf-8")) if map_changes_file else {}
    official = json.loads(Path(official_file).read_text(encoding="utf-8")) if official_file else {}
    rows = []
    what = {row["edge_id"]: what_counts(*(reader.get(row["approach"]) for reader in (first, second, third, person))) for row in network["approaches"]}
    numbers = {edge: None if counts is None else cars_of(counts) for edge, (counts, _basis) in what.items()}
    for row in network["approaches"]:
        name = row["approach"]
        judged = _judged(row, {"first": first.get(name), "second": second.get(name), "third": third.get(name), "person": person.get(name)}, what[row["edge_id"]],
                         numbers, checks.get((name, "number")))
        if official.get(name) is not None and judged.get("basis") != "person":
            judged = _beside_the_table(judged, int(official[name]))
        arrows = _judged_arrows(judged, row.get("leads"), checks.get((name, "arrows")))
        if str(changes.get(name) or "") > str(photo_date or "9") and judged.get("basis") != "person" and "corrected" in {judged["verdict"], arrows}:
            judged, arrows = {**judged, "verdict": "open" if judged["verdict"] == "corrected" else judged["verdict"], "why": "the_map_is_newer_than_the_photo"}, "unknown"
        elif judged["verdict"] == "corrected" and judged["basis"] != "person" and any(reader.get(name, {}).get("works") for reader in (first, second, third)):
            judged, arrows = {**judged, "verdict": "open", "why": "a_building_site"}, "unknown"
        rows.append({**judged, "arrows": arrows})
    output_dir.mkdir(parents=True, exist_ok=True)
    counted = Counter(row["verdict"] for row in rows)
    files = {"network_file": network_file, "first_reading": Path(readings_files[0]), "second_reading": Path(readings_files[1]),
             **{name: Path(path) for name, path in (("third_reading", third_file), ("checks", checks_file), ("person", person_file),
                                                                ("map_changes", map_changes_file), ("official", official_file)) if path}}
    sources = {name: {"path": str(path), "sha256": file_sha256(path)} for name, path in files.items()}
    # Also the approaches that are right: the build leaves a road alone that leads to one of them.
    behind = _the_same_further_back(behind_files) if behind_files else {}
    told = ("approach", "verdict", "arrows", "basis", "lon", "lat", "heading_deg", "ways", "stop_line_m", "seen", "edge_id", "car_lanes_in_network")
    evidence = [{**{key: row.get(key) for key in told}, "lanes": row.get("lanes", []),
                 **({"behind": behind[row["approach"]]} if behind.get(row["approach"]) and row["verdict"] == "corrected" else {})}
                for row in rows if row["verdict"] in {"corrected", "agrees"}]
    write_json_atomic(output_dir / "lane-evidence.json", {"schema": EVIDENCE_SCHEMA, "net_sha256": network.get("net_sha256"), "sources": sources, "approaches": evidence})
    write_json_atomic(output_dir / "open.json", {"approaches": [{"approach": row["approach"], "why": row["why"]} for row in rows if row["verdict"] in _FOR_A_PERSON]})
    known = counted["agrees"] + counted["corrected"]
    report = {"schema": EVIDENCE_SCHEMA, "status": "measured", "approaches": len(rows), "agree_with_the_network": counted["agrees"],
              "corrections": counted["corrected"], "more_lanes_than_the_network": sum(row["verdict"] == "corrected" and row["cars"] > row["car_lanes_in_network"] for row in rows),
              "to_be_checked": counted["to_be_checked"], "arrows": dict(Counter(row["arrows"] for row in rows)), "open_for_a_person": counted["open"] + counted["refuted"], "needs_a_third_reading": counted["third_reading"],
              "network_right_where_the_number_counts": round(counted["agrees"] / known, 4) if known else None, "sources": sources,
              "evidence_file": str(output_dir / "lane-evidence.json"), "open_file": str(output_dir / "open.json"), "report_file": str(output_dir / "lane-audit.json")}
    write_json_atomic(output_dir / "lane-audit.json", {**report, "rows": rows})
    return report


def _the_same_further_back(paths: list[str | Path]) -> dict[str, list[tuple[float, int]]]:
    """The lanes at the distances where both readings have the same number, by approach."""
    if len(paths) != 2:
        raise ValueError("behind_files are two readings")
    one, other = (json.loads(Path(path).read_text(encoding="utf-8")) for path in paths)
    if one["places_m"] != other["places_m"]:
        raise ValueError("both files of behind_files are about the same places")
    theirs = {str(row["id"]): row["cars"] for row in other["readings"]}
    return {str(row["id"]): [(metres, cars) for metres, cars, their in zip(one["places_m"], row["cars"], theirs.get(str(row["id"]), ())) if cars is not None and cars == their]
            for row in one["readings"]}


_FOR_A_PERSON = frozenset({"open", "refuted"})
# The turns that SUMO's letter for a link can stand for on the ground: a partial turn may be painted as either.
_TURNS = {"s": {"through"}, "l": {"left"}, "L": {"left", "through"}, "r": {"right"}, "R": {"right", "through"}}


def read_readings(path: str | Path) -> dict[str, Reading]:
    """The readings of one reader by approach. A reading that is not in the form is an error, not a doubt."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema") != READING_SCHEMA or not isinstance(payload.get("readings"), list):
        raise ValueError(f"{path}: readings have schema {READING_SCHEMA} and a list of readings")
    found: dict[str, Reading] = {}
    for row in payload["readings"]:
        name = str(row.get("id"))
        if "lanes" not in row and isinstance(row.get("cars"), int):  # a person gives the number alone
            row = {"sure": "clear", "seen": "", **row, "lanes": [{"kind": "car", "arrow": "unreadable", "from_m": None}] * row["cars"]}
        if name in found:
            raise ValueError(f"{path}: two readings of approach {name}")
        if row.get("sure") not in SURE or not isinstance(row.get("lanes"), list) or any(
                lane.get("kind") not in KINDS or lane.get("arrow") not in ARROWS or not isinstance(lane.get("from_m"), (int, float, type(None))) for lane in row["lanes"]):
            raise ValueError(f"{path}: the reading of approach {name} is not in the form")
        found[name] = row
    return found


def cars_of(reading: Reading) -> int:
    return sum(lane["kind"] == "car" for lane in reading["lanes"])


def what_counts(first: Reading | None, second: Reading | None, third: Reading | None = None, person: Reading | None = None) -> tuple[Reading | None, str]:
    """The reading that counts, and on what it rests: ``person``, ``two_readings``, ``third_reading``; without one, why not."""
    if person is not None and person["sure"] != "no":
        # What the readers say of the lanes goes with the number that the person took for right.
        same = [reading for reading in (first, second, third) if reading is not None and reading["sure"] != "no" and cars_of(reading) == cars_of(person)]
        return (together(*same[:2]) if len(same) > 1 else same[0] if same else person), "person"
    if first is None or second is None:
        return None, "a_reading_is_missing"
    both = {first["sure"], second["sure"]}
    if cars_of(first) == cars_of(second) and "no" not in both and "clear" in both:
        return together(first, second), "two_readings"
    if third is None:
        return None, "third_reading"
    if third["sure"] == "no":
        return None, "nobody_can_tell"
    # Of the readings with the same number the first two say more about the lanes together than the third alone.
    same = [reading for reading in (first, second) if cars_of(reading) == cars_of(third) and reading["sure"] != "no"]
    return (together(third, same[0]) if same else third), "third_reading"


def together(one: Reading, other: Reading) -> Reading:
    """Two readings with the same number of car lanes as one: an arrow where both have the same, and the place where a lane begins."""
    lanes = [dict(lane) for lane in one["lanes"] if lane["kind"] != "cycle"]
    theirs = [lane for lane in other["lanes"] if lane["kind"] != "cycle"]
    if [lane["kind"] for lane in lanes] != [lane["kind"] for lane in theirs]:  # a bus lane that one of them does not see, or sees elsewhere
        sure = [reading for reading in (one, other) if reading["sure"] == "clear"] or [one]
        return {**sure[0], "lanes": [{**lane, "arrow": "unreadable"} for lane in sure[0]["lanes"] if lane["kind"] != "cycle"]}
    for lane, their in zip(lanes, theirs):
        if lane["arrow"] != their["arrow"]:
            lane["arrow"] = "unreadable"
        here, there = lane["from_m"], their["from_m"]
        if here is None or there is None:
            lane["from_m"] = None
        else:
            lane["from_m"] = round((here + there) / 2 if abs(here - there) <= _SAME_PLACE_M else max(here, there), 1)
    places = [reading["stop_line_m"] for reading in (one, other) if reading.get("stop_line_m") is not None]
    return {**one, "lanes": lanes, "stop_line_m": round(sum(places) / len(places), 1) if places else None,
            "beyond_island": min(int(one.get("beyond_island") or 0), int(other.get("beyond_island") or 0))}


def _judged(row: dict[str, Any], readings: dict[str, Reading | None], what: tuple[Reading | None, str], numbers: dict[str, int | None],
            check: dict[str, Any] | None) -> dict[str, Any]:
    """One approach of the network with what counts for it and what follows from that."""
    counts, basis = what
    told = {**{key: row.get(key) for key in ("approach", "edge_id", "junction_id", "name", "lon", "lat", "heading_deg", "ways")}, "car_lanes_in_network": row["car_lanes"],
            "numbers": {name: cars_of(reading) if reading["sure"] != "no" else None for name, reading in readings.items() if reading}}
    if counts is None:
        return {**told, "verdict": "third_reading" if basis == "third_reading" else "open", "why": basis}
    cars, apart = cars_of(counts), int(counts.get("beyond_island") or 0)
    told |= {"basis": basis, "cars": cars, "beyond_island": apart, "lanes": [lane for lane in counts["lanes"] if lane["kind"] != "cycle"],
             "stop_line_m": counts.get("stop_line_m"), "seen": counts.get("seen", "")}
    if row["car_lanes"] in {cars, cars + apart}:
        return {**told, "verdict": "agrees", "why": ""}
    if _on_roads_side_by_side(row, cars, numbers):
        return {**told, "verdict": "agrees", "why": "the_network_has_these_lanes_on_roads_side_by_side"}
    if cars == 0:  # the road itself is in question, not its lanes: nothing that a number could mend
        return {**told, "verdict": "open", "why": "no_lane_for_cars_to_be_seen"}
    if basis == "person":
        return {**told, "verdict": "corrected", "why": "a_person_says_so"}
    if check is None:
        return {**told, "verdict": "to_be_checked", "why": "nobody_has_tried_to_refute_it"}
    return {**told, "verdict": "corrected" if check["stands"] else "refuted", "why": str(check.get("why", ""))}


def _beside_the_table(row: dict[str, Any], lanes: int) -> dict[str, Any]:
    """An approach with the number of an official table beside what the photo says."""
    told = {**row, "official": lanes}
    if row["verdict"] in {"open", "third_reading"}:
        return {**told, "verdict": "agrees", "why": "map_and_table_have_one_number", "basis": "official"} if lanes == row["car_lanes_in_network"] and "cars" not in row else told
    if lanes in {row["cars"], row["cars"] + row["beyond_island"]} or (row["verdict"] == "agrees" and lanes == row["car_lanes_in_network"]):
        return told if row["verdict"] == "agrees" else {**told, "verdict": "corrected", "why": "photo_and_table_have_one_number"}
    return {**told, "verdict": "open", "why": "photo_and_table_differ"}


def _on_roads_side_by_side(row: dict[str, Any], cars: int, numbers: dict[str, int | None]) -> bool:
    """Whether the network has the lanes that were counted on this road and others beside it: the map may draw a turning lane as a way of its own where
    the street has one surface. Then whoever looked at one of these roads counted the lanes of all of them."""
    beside = row.get("roads_beside") or {}
    return isinstance(beside, dict) and any(
        row["car_lanes"] + sum(beside[road] for road in some) == cars and all(numbers.get(road, cars) == cars for road in some)
        for count in range(1, len(beside) + 1) for some in itertools.combinations(beside, count))


def _judged_arrows(row: dict[str, Any], leads: list[str] | None, check: dict[str, Any] | None) -> str:
    """What follows from the arrows of an approach: ``unknown``, ``agree``, ``to_be_checked``, ``corrected`` or ``refuted``."""
    painted = [lane["arrow"] for lane in row.get("lanes") or () if lane["kind"] == "car"]
    if row["verdict"] not in {"agrees", "corrected"} or row["basis"] != "two_readings" or "unreadable" in painted or not set(painted) - {"none"}:
        return "unknown"
    if row["verdict"] == "corrected":
        return "corrected"  # checked with the number
    if leads is None or len(leads) != len(painted) or all(arrow == "none" or _leads_as_painted(arrow, lead) for arrow, lead in zip(painted, leads)):
        return "agree"
    return "to_be_checked" if check is None else "corrected" if check["stands"] else "refuted"


def _leads_as_painted(arrow: str, lead: str) -> bool:
    """Whether a lane leads where its arrow points, and nowhere else. Turning back (``t``) is never painted."""
    turns, ways = set(arrow.split(";")), [_TURNS[letter] for letter in lead if letter in _TURNS]
    return all(any(turn in way for way in ways) for turn in turns) and all(way & turns for way in ways)
