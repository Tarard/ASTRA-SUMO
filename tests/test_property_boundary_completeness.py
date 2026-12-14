"""Properties of the boundary completeness audit, drawn from the bugs fixed in ``core/boundary_completeness.py``."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import random
import tempfile
import xml.etree.ElementTree as ET

from hypothesis import assume, given, settings, strategies as st
import pytest

from astra_sumo.core.boundary_completeness import (
    _assign_trips,
    _boundary_area,
    _classify_endpoints,
    _finding,
    _load_outcome,
    _loadable,
    _mask,
    _reachability,
    _write_overlay,
    _write_trips,
)

shapely = pytest.importorskip("shapely")
pytest.importorskip("scipy")

_CLASSES = {"cut_boundary", "dead_end", "interior_gap"}
_KINDS = ("passenger", "passenger", "passenger", "bus", "footway")


@st.composite
def networks(draw):
    """What ``_read_network`` returns for a small network: car roads, bus-only roads, footways and passenger turns."""
    names = [f"n{index}" for index in range(draw(st.integers(2, 6)))]
    nodes = {name: (float(draw(st.integers(-2, 12)) * 10 + 5), float(draw(st.integers(-2, 12)) * 10 + 5))
             for name in names}
    edges, lane_km, motor = {}, {}, set()
    for index in range(draw(st.integers(1, 10))):
        start, end = draw(st.permutations(names))[:2]
        kind = draw(st.sampled_from(_KINDS))
        name = f"e_{index}"
        edges[name] = (start, end, f"highway.{kind}", [(kind, None, 100.0)])
        if kind == "passenger":
            lane_km[name] = 0.1
        if kind != "footway":
            motor.add(name)
    assume(lane_km)
    links = {(first, second) for first in lane_km for second in lane_km
             if first != second and edges[first][1] == edges[second][0] and draw(st.booleans())}
    return {"edges": edges, "nodes": nodes, "location": {}, "lane_km": lane_km, "motor": motor, "links": links}


def _area():
    area = shapely.geometry.box(0.0, 0.0, 100.0, 100.0)
    shapely.prepare(area)
    return area


def _turnaround(network, first: str, second: str) -> bool:
    edges = network["edges"]
    return edges[second][:2] == edges[first][:2][::-1]


@given(networks())
def test_every_passenger_road_without_a_feeding_or_a_following_turn_is_classified_exactly_once(network):
    """13a47aea, 9557016d: a passenger road is an entry exactly when no turn other than a turnaround leads into it and
    an exit exactly when none leads out, each listed once with one class: cut outside the area, a cul-de-sac where
    every motor road at the node runs to the one neighbour and the road runs both ways, an interior gap otherwise."""
    entries, exits = _classify_endpoints(network, _area())
    edges, links = network["edges"], network["links"]
    fed = {second for first, second in links if not _turnaround(network, first, second)}
    followed = {first for first, second in links if not _turnaround(network, first, second)}
    assert sorted(row["edge"] for row in entries) == sorted(set(network["lane_km"]) - fed)
    assert sorted(row["edge"] for row in exits) == sorted(set(network["lane_km"]) - followed)
    for row in [*entries, *exits]:
        start, end = edges[row["edge"]][:2]
        node, far = (start, end) if row["role"] == "entry" else (end, start)
        x, y = network["nodes"][node]
        assert (row["node"], row["x"], row["y"]) == (node, x, y)
        turned = any(_turnaround(network, first, second) and row["edge"] == (second if row["role"] == "entry" else first)
                     for first, second in links)
        assert row["has_turnaround"] == turned
        motor_neighbours = {other for name in network["motor"] for here, other in (edges[name][:2], edges[name][:2][::-1])
                            if here == node}
        two_way = any(edges[name][:2] == (end, start) for name in network["lane_km"])
        if not (0 < x < 100 and 0 < y < 100):
            expected = "cut_boundary"
        elif motor_neighbours == {far} and two_way:
            expected = "dead_end"
        else:
            expected = "interior_gap"
        assert row["class"] == expected and row["class"] in _CLASSES
        if expected == "dead_end":
            assert row["reason"] == ("covered_by_turnaround" if turned else "dead_end_without_turnaround")
        elif expected == "interior_gap":
            assert row["reason"] in {"no_passenger_connection", "no_other_passenger_edge"}


@given(networks(), st.data())
def test_footways_and_cycleways_never_change_how_an_endpoint_is_classified(network, data):
    """9557016d: roads no motor vehicle may use, added anywhere, leave every entry and exit with its class and reason:
    a footway or cycleway past a cul-de-sac does not make it an interior gap."""
    before = _classify_endpoints(network, _area())
    names = sorted(network["nodes"])
    extended = {**network, "edges": dict(network["edges"])}
    for index in range(data.draw(st.integers(1, 4))):
        start, end = data.draw(st.permutations(names))[:2]
        extended["edges"][f"walk_{index}"] = (start, end, "highway.footway", [("pedestrian bicycle", None, 50.0)])
    assert _classify_endpoints(extended, _area()) == before


def _reachable(network, start: str) -> set[str]:
    seen, pending = {start}, [start]
    while pending:
        here = pending.pop()
        for first, second in network["links"]:
            if first == here and second not in seen:
                seen.add(second)
                pending.append(second)
    return seen


def _loaded_masks(entries, exits, reach):
    loadable_entries, loadable_exits = _mask(entries, _loadable), _mask(exits, _loadable)
    loaded_entries = sum(1 << bit for bit, mask in enumerate(reach["entry_reach"])
                         if loadable_entries >> bit & 1 and mask & loadable_exits)
    loaded_exits = sum(1 << bit for bit, mask in enumerate(reach["exit_reach"])
                       if loadable_exits >> bit & 1 and mask & loadable_entries)
    return loaded_entries, loaded_exits


@given(networks())
def test_reachable_pairs_agree_with_a_search_over_the_passenger_turns(network):
    """13a47aea: an entry reaches an exit exactly when a search over the passenger turns gets from the entry road to
    the exit road and the exit does not end at the node where the entry starts; the exit side lists the same pairs,
    and the largest strong component is as large as the largest set of mutually reachable roads."""
    entries, exits = _classify_endpoints(network, _area())
    reach = _reachability(network, entries, exits)
    closure = {name: _reachable(network, name) for name in network["lane_km"]}
    for bit, entry in enumerate(entries):
        expected = {index for index, row in enumerate(exits)
                    if row["edge"] in closure[entry["edge"]] and row["node"] != entry["node"]}
        assert {index for index in range(len(exits)) if reach["entry_reach"][bit] >> index & 1} == expected
    for bit, row in enumerate(exits):
        expected = {index for index, entry in enumerate(entries)
                    if row["edge"] in closure[entry["edge"]] and row["node"] != entry["node"]}
        assert {index for index in range(len(entries)) if reach["exit_reach"][bit] >> index & 1} == expected
    largest = max(sum(1 for other in closure[name] if name in closure[other]) for name in closure)
    assert reach["largest"]["edge_count"] == largest


@settings(max_examples=50)
@given(networks(), st.integers(1, 4), st.integers(1, 3), st.integers(0, 5), st.integers(1, 600))
def test_every_loaded_endpoint_gets_its_trips_over_reachable_pairs_and_the_same_seed_gives_the_same_file(
        network, per_entry, per_exit, seed, demand_seconds):
    """13a47aea, 9557016d: every loaded entry gets at least its quota and every loaded exit at least its minimum,
    each trip joins a loaded entry to a loaded exit it reaches, the written trips are the assigned ones ordered by
    a departure inside the demand window, and a second run with the same seed writes the same bytes."""
    entries, exits = _classify_endpoints(network, _area())
    reach = _reachability(network, entries, exits)
    loaded_entries, loaded_exits = _loaded_masks(entries, exits, reach)
    assume(loaded_entries)

    def run(folder: Path):
        generator = random.Random(seed)
        assigned = _assign_trips(entries, exits, reach["entry_reach"], reach["exit_reach"], loaded_entries, loaded_exits,
                                 vehicles_per_entry=per_entry, min_vehicles_per_exit=per_exit, generator=generator)
        rows = _write_trips(folder / "trips.xml", assigned, demand_seconds=demand_seconds, generator=generator)
        return assigned, rows, (folder / "trips.xml").read_bytes()

    with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
        assigned, rows, written = run(Path(first))
        assert run(Path(second)) == (assigned, rows, written)
        trips = ET.fromstring(written).findall("trip")
    entry_bit = {row["edge"]: bit for bit, row in enumerate(entries)}
    exit_bit = {row["edge"]: bit for bit, row in enumerate(exits)}
    from_entry, to_exit = Counter(entry for entry, _ in assigned), Counter(target for _, target in assigned)
    for entry, target in assigned:
        assert loaded_entries >> entry_bit[entry] & 1 and loaded_exits >> exit_bit[target] & 1
        assert reach["entry_reach"][entry_bit[entry]] >> exit_bit[target] & 1
    for bit, row in enumerate(entries):
        assert from_entry[row["edge"]] >= per_entry if loaded_entries >> bit & 1 else from_entry[row["edge"]] == 0
    for bit, row in enumerate(exits):
        assert to_exit[row["edge"]] >= per_exit if loaded_exits >> bit & 1 else to_exit[row["edge"]] == 0
    assert Counter((row["entry"], row["exit"]) for row in rows) == Counter(assigned)
    assert [row["id"] for row in rows] == [f"b{number}" for number in range(len(assigned))]
    departs = [row["depart"] for row in rows]
    assert departs == sorted(departs) and all(0 <= depart < demand_seconds for depart in departs)
    assert [(trip.get("id"), int(trip.get("depart")), trip.get("from"), trip.get("to")) for trip in trips] == [
        (row["id"], row["depart"], row["entry"], row["exit"]) for row in rows]


@given(networks(), st.integers(-50, 50), st.integers(-50, 50), st.integers(0, 60), st.integers(0, 60),
       st.integers(0, 30), st.sampled_from(["line_x", "line_y", "box"]))
def test_the_network_extent_cuts_every_endpoint_of_a_straight_network_and_shrinks_by_the_margin(network, x0, y0, width,
                                                                                               height, margin, shape):
    """9557016d: a network extent without area never blocks the audit: it contains no point, so every endpoint is
    cut. An extent with area contains exactly the points further inside than the margin."""
    x1 = x0 if shape == "line_x" else x0 + width + 1
    y1 = y0 if shape == "line_y" else y0 + height + 1
    area, source, size = _boundary_area(None, {"convBoundary": f"{x0},{y0},{x1},{y1}"}, float(margin))
    assert source == "network_extent" and size == (x1 - x0) * (y1 - y0)
    if shape != "box":
        entries, exits = _classify_endpoints(network, area)
        assert {row["class"] for row in [*entries, *exits]} <= {"cut_boundary"}
    for x, y in network["nodes"].values():
        inside = x0 + margin < x < x1 - margin and y0 + margin < y < y1 - margin
        assert bool(shapely.contains_xy(area, x, y)) == (inside and shape == "box")


@st.composite
def load_cases(draw):
    """Trips of a boundary load with what SUMO wrote about each vehicle in the final attempt."""
    vehicles = []
    for number in range(draw(st.integers(1, 8))):
        fate = draw(st.sampled_from(["arrived", "arrived", "arrived", "vaporized", "running", "not_inserted"]))
        vehicles.append({"id": f"b{number}", "entry": "in_0", "exit": "out_0", "depart": number, "fate": fate,
                         "collision": draw(st.sampled_from([None, None, None, "collider", "victim"])),
                         "teleport": draw(st.sampled_from([None, None, None, "mid_1_0"])),
                         "route_failure": draw(st.sampled_from([None, None, None, "route_incomplete"]))})
    return vehicles


@settings(max_examples=60)
@given(load_cases(), st.booleans())
def test_a_boundary_vehicle_is_complete_only_when_it_arrived_without_a_collision_a_teleport_or_a_failed_route(vehicles,
                                                                                                           ran):
    """9557016d: of the final attempt, a vehicle counts as complete exactly when it arrived and neither collided, as
    collider or victim, nor teleported nor failed its route check; a collided or teleported vehicle is listed with
    that state and the edge where it happened even when it arrived, and without a final attempt nothing is run."""
    with tempfile.TemporaryDirectory() as folder:
        tripinfo, routes = ET.Element("tripinfos"), ET.Element("routes")
        collisions = ET.Element("collisions")
        warnings = []
        for row in vehicles:
            if row["fate"] in {"arrived", "vaporized"}:
                ET.SubElement(tripinfo, "tripinfo", id=row["id"], vaporized="" if row["fate"] == "arrived" else "end")
            if row["fate"] == "running":
                vehicle = ET.SubElement(routes, "vehicle", id=row["id"], depart="1.00")
                ET.SubElement(vehicle, "route", edges="in_0 mid_1 out_0", exitTimes="5.00 -1 -1")
            if row["collision"]:
                other = "collider" if row["collision"] == "victim" else "victim"
                ET.SubElement(collisions, "collision", {row["collision"]: row["id"], other: "", "lane": "mid_2_1"})
            if row["teleport"]:
                warnings.append(f"Warning: Teleporting vehicle '{row['id']}'; waited too long (yield), "
                                f"lane='{row['teleport']}', time=99.00.")
        paths = {}
        for name, root in (("tripinfo", tripinfo), ("routes", routes), ("collisions", collisions)):
            paths[name] = Path(folder) / f"{name}.xml"
            ET.ElementTree(root).write(paths[name])
        final = {"tripinfo_file": str(paths["tripinfo"]), "vehicle_route_file": str(paths["routes"]),
                 "diagnostic_outputs": {"collisions": str(paths["collisions"])},
                 "command": {"status": "pass", "stderr": "\n".join(warnings)},
                 "vehicle_routes": {"failures": [{"vehicle_id": row["id"], "reason": row["route_failure"]}
                                                 for row in vehicles if row["route_failure"]]}}
        trips = [{key: row[key] for key in ("id", "entry", "exit", "depart")} for row in vehicles]
        outcome = _load_outcome({"final_attempt": final} if ran else {}, trips)
    listed = {row["vehicle_id"]: row for row in outcome["vehicles"]}
    if not ran:
        assert outcome["complete"] == set() and {row["state"] for row in listed.values()} == {"not_run"}
        assert sorted(listed) == sorted(row["id"] for row in vehicles)
        return
    for row in vehicles:
        clean = not (row["collision"] or row["teleport"] or row["route_failure"])
        assert (row["id"] in outcome["complete"]) == (row["fate"] == "arrived" and clean)
        assert (row["id"] in listed) != (row["id"] in outcome["complete"])
        if row["collision"]:
            assert (listed[row["id"]]["state"], listed[row["id"]]["last_edge"]) == ("collision", "mid_2")
        elif row["teleport"]:
            assert (listed[row["id"]]["state"], listed[row["id"]]["last_edge"]) == ("teleported", "mid_1")
        elif row["id"] in listed:
            expected = {"not_inserted": "not_inserted", "running": "unfinished", "vaporized": "unfinished",
                        "arrived": row["route_failure"]}[row["fate"]]
            assert listed[row["id"]]["state"] == expected
            if row["fate"] == "running":
                assert listed[row["id"]]["last_edge"] == "mid_1"


@settings(max_examples=40)
@given(networks(), st.data())
def test_the_review_overlay_of_any_findings_holds_display_elements_only(network, data):
    """9557016d, AGENTS rule 4: whatever findings the audit has, the review overlay is an ``additional`` file of
    ``poi`` markers with ``param`` rows, one per finding at its endpoint node, and says that it changes nothing."""
    entries, exits = _classify_endpoints(network, _area())
    reasons = ["cut_entry_without_cut_exit", "interior_gap", "dead_end_without_turnaround", "boundary_load_incomplete"]
    findings = [_finding(row, data.draw(st.sampled_from(reasons)), data.draw(st.sampled_from(["", "1/4 arrived", "a<b&c"])))
                for row in [*entries, *exits] if data.draw(st.booleans())]
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "review.add.xml"
        _write_overlay(path, findings, source_sha256="0" * 64)
        root = ET.parse(path).getroot()
    assert root.tag == "additional" and {element.tag for element in root.iter()} <= {"additional", "poi", "param"}
    assert len(root) == len(findings)
    for poi, finding in zip(root, findings):
        values = {row.get("key"): row.get("value") for row in poi}
        assert (float(poi.get("x")), float(poi.get("y"))) == (finding["x"], finding["y"])
        assert (values["edge"], values["role"], values["reason"], values["detail"]) == (
            finding["edge"], finding["role"], finding["reason"], finding["detail"])
        assert (values["display_only"], values["operational_change"]) == ("true", "none")
        assert finding["status"] == "review_required"
