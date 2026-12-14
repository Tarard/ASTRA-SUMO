"""Properties of the routeability audit: request sampling, endpoint mapping through merged roads and the checks
of native route output.

Each test states the general rule behind one fixed bug; the docstring names the commit.
"""

from __future__ import annotations

import copy
import math
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from hypothesis import assume, given, settings, strategies as st

from astra_sumo.core import routeability_audit as audit
from astra_sumo.core.routeability_od_mapping import map_merged_od_requests


# --- sampling ----------------------------------------------------------------------------------------------------

@st.composite
def turn_graphs(draw):
    """A saved network of one-lane roads with direct turns; some roads and so some turns exclude passenger cars."""
    count = draw(st.integers(2, 7))
    allow = [draw(st.sampled_from(["passenger", "passenger", "passenger bus", "bus"])) for _ in range(count)]
    turns = draw(st.lists(st.tuples(st.integers(0, count - 1), st.integers(0, count - 1)), min_size=2, max_size=14,
                          unique=True))
    root = ET.Element("net", version="1.20")
    ET.SubElement(root, "location", netOffset="0,0", projParameter="!")
    for index in range(count):
        edge = ET.SubElement(root, "edge", {"id": f"e{index}", "from": f"n{index}", "to": f"m{index}"})
        ET.SubElement(edge, "lane", id=f"e{index}_0", index="0", allow=allow[index], length="20",
                      shape=f"0,{index} 20,{index}")
    for first, last in turns:
        ET.SubElement(root, "connection", {"from": f"e{first}", "to": f"e{last}", "fromLane": "0", "toLane": "0"})
    cars = [index for index in range(count) if "passenger" in allow[index]]
    links = {index: {last for first, last in turns if first == index and last in cars} for index in cars}
    sources = draw(st.lists(st.sampled_from(cars), unique=True, min_size=1)) if cars else []
    destinations = draw(st.lists(st.integers(0, count - 1), unique=True, min_size=2))
    return root, links, [f"e{index}" for index in sources], [f"e{index}" for index in destinations]


def _reachable(links, start):
    """Slow reference: roads reachable from ``start`` over passenger turns, by plain search."""
    seen, pending = set(), [start]
    while pending:
        for target in links.get(pending.pop(), ()):
            if target not in seen:
                seen.add(target)
                pending.append(target)
    return seen


@settings(max_examples=60)
@given(turn_graphs(), st.integers(0, 10**6), st.integers(1, 30))
def test_sampled_requests_are_reachable_pairs_of_the_original_network_and_repeat_for_a_seed(graph, seed, count):
    """4908e1c1, 6cd640c7: every sampled request joins a source road to a different destination road that a plain
    search reaches over loaded passenger turns; the reported pair counts are those of that search; the same seed
    writes the same file, a longer sample starts with the shorter one, and the network file is not changed."""
    root, links, sources, destinations = graph
    targets = {source: {f"e{index}" for index in _reachable(links, int(source[1:]))} & set(destinations) - {source}
               for source in sources}
    policy = {"source_edge_ids": sources, "destination_edge_ids": destinations + ["not-in-network"]}
    with tempfile.TemporaryDirectory() as tmp:
        net = Path(tmp) / "source.net.xml"
        ET.ElementTree(root).write(net)
        original = net.read_bytes()
        if not any(targets.values()):
            with pytest.raises(ValueError):
                audit._write_source_reachable_trips(net, policy, Path(tmp) / "trips.xml", vehicle_count=count, seed=seed)
            return
        report = audit._write_source_reachable_trips(net, policy, Path(tmp) / "trips.xml", vehicle_count=count, seed=seed)
        audit._write_source_reachable_trips(net, policy, Path(tmp) / "again.xml", vehicle_count=count, seed=seed)
        audit._write_source_reachable_trips(net, policy, Path(tmp) / "longer.xml", vehicle_count=count + 5, seed=seed)
        assert net.read_bytes() == original
        assert (Path(tmp) / "trips.xml").read_bytes() == (Path(tmp) / "again.xml").read_bytes()
        trips = ET.parse(Path(tmp) / "trips.xml").getroot().findall("trip")
        longer = ET.parse(Path(tmp) / "longer.xml").getroot().findall("trip")
    assert [trip.attrib for trip in longer[:count]] == [trip.attrib for trip in trips]
    assert [trip.get("id") for trip in trips] == [str(index) for index in range(count)]
    assert [trip.get("depart") for trip in trips] == [str(index) for index in range(count)]
    for trip in trips:
        assert trip.get("to") in targets[trip.get("from")] and trip.get("from") != trip.get("to")
    assert report["status"] == "pass" and report["same_edge_trips"] == 0
    assert report["reachable_destination_count_by_source"] == {key: len(value) for key, value in targets.items()}
    assert report["reachable_od_pair_count"] == sum(map(len, targets.values()))
    assert report["sources_without_reachable_destinations"] == sorted(key for key, value in targets.items() if not value)
    usable = set().union(*targets.values())
    assert report["destinations_without_reachable_sources"] == sorted(set(policy["destination_edge_ids"]) - usable)
    assert report["sampled_source_edge_ids"] == sorted({trip.get("from") for trip in trips})
    assert report["sampled_destination_edge_ids"] == sorted({trip.get("to") for trip in trips})
    assert report["sampled_unique_od_pairs"] == len({(trip.get("from"), trip.get("to")) for trip in trips})
    assert report["eligible_destinations_not_sampled"] == sorted(usable - {trip.get("to") for trip in trips})


@settings(max_examples=20)
@given(turn_graphs(), st.sampled_from([0, -1, True, 1.5, None]), st.sampled_from([0, -3]))
def test_sampling_refuses_bad_counts_seeds_and_an_output_that_is_the_network(graph, seed, count):
    """4908e1c1: a nonpositive request count, a seed that is not a nonnegative integer, or a trip file that is the
    reference network raise before anything is written."""
    root, _, sources, destinations = graph
    policy = {"source_edge_ids": sources, "destination_edge_ids": destinations}
    with tempfile.TemporaryDirectory() as tmp:
        net = Path(tmp) / "source.net.xml"
        ET.ElementTree(root).write(net)
        original = net.read_bytes()
        for arguments in ({"vehicle_count": count, "seed": 1}, {"vehicle_count": 3, "seed": seed} if seed != 0 else None):
            if arguments is not None:
                with pytest.raises(ValueError):
                    audit._write_source_reachable_trips(net, policy, Path(tmp) / "trips.xml", **arguments)
        with pytest.raises(ValueError):
            audit._write_source_reachable_trips(net, policy, net, vehicle_count=3, seed=1)
        assert net.read_bytes() == original and not (Path(tmp) / "trips.xml").exists()


@settings(max_examples=50)
@given(turn_graphs(), st.data())
def test_od_policy_keeps_the_original_roles_when_a_candidate_loses_turns(graph, data):
    """6cdc45d5, b135e7ab: the shared request pool takes its source and destination roles from the first network
    only. A candidate that lost turns cannot shrink the pool; the loss is listed and the decision is
    review_required. The excluded counts equal the listed roads and no file is changed."""
    root, _, _, _ = graph
    candidate = copy.deepcopy(root)
    turns = candidate.findall("connection")
    lost = data.draw(st.lists(st.sampled_from(turns), unique_by=id)) if turns else []
    for row in lost:
        candidate.remove(row)
    with tempfile.TemporaryDirectory() as tmp:
        first, second = Path(tmp) / "source.net.xml", Path(tmp) / "candidate.net.xml"
        ET.ElementTree(root).write(first)
        ET.ElementTree(candidate).write(second)
        before = first.read_bytes(), second.read_bytes()
        alone = audit.build_routeability_od_policy([first])
        shared = audit.build_routeability_od_policy([first, second])
        assert before == (first.read_bytes(), second.read_bytes())
    cars = {edge.get("id") for edge in root.findall("edge") if "passenger" in edge.find("lane").get("allow")}
    assert alone["source_edge_ids"] == sorted(cars & {row.get("from") for row in root.findall("connection")})
    assert alone["destination_edge_ids"] == sorted(cars & {row.get("to") for row in root.findall("connection")})
    assert shared["source_edge_ids"] == alone["source_edge_ids"]
    assert shared["destination_edge_ids"] == alone["destination_edge_ids"]
    difference = shared["connection_eligibility_differences"][0]
    kept_from = {row.get("from") for row in candidate.findall("connection")}
    kept_to = {row.get("to") for row in candidate.findall("connection")}
    assert difference["source_edges_missing_connections"] == sorted(set(alone["source_edge_ids"]) - kept_from)
    assert difference["destination_edges_missing_connections"] == sorted(set(alone["destination_edge_ids"]) - kept_to)
    missing = difference["source_edges_missing_connections"] or difference["destination_edges_missing_connections"]
    for policy in (alone, shared):
        assert policy["decision"] in {"pass", "review_required"}
        for row in policy["eligibility_differences"]:
            assert row["source_excluded_count"] == len(row["source_edges_outside_common_pool"])
            assert row["destination_excluded_count"] == len(row["destination_edges_outside_common_pool"])
    if missing:
        assert shared["decision"] == "review_required"


# --- endpoint values ---------------------------------------------------------------------------------------------

finite = st.floats(-1e6, 1e6, allow_nan=False)
words = st.sampled_from(["max", "base", "random", "free", "last", "stop", "random_free", ""])


@given(finite, finite, words, words)
def test_endpoint_values_compare_as_numbers_within_a_micrometre_and_as_words_otherwise(first, second, word, other):
    """b2810d51: routing may reformat a numeric endpoint but must not change it: two numbers are the same value
    exactly when they differ by at most 1e-6, a word equals only itself, and a number never equals a word."""
    assert audit._same_endpoint_value(repr(first), repr(second)) is (abs(first - second) <= 1e-6)
    assert audit._same_endpoint_value(repr(first), format(first, ".12g")) is (abs(first - float(format(first, ".12g"))) <= 1e-6)
    assert audit._same_endpoint_value(word, other) is (word == other)
    assert audit._same_endpoint_value(repr(first), word) is False
    assert audit._same_endpoint_value(word, repr(first)) is False
    assert audit._same_endpoint_value("5", "nan") is False and audit._same_endpoint_value("5", "inf") is False


@given(st.floats(allow_nan=True, allow_infinity=True) | st.integers(-5, 5), st.text(max_size=5))
def test_only_finite_nonnegative_numbers_are_fixed_endpoint_positions(number, text):
    """b2810d51: an endpoint position is checked against native output only when it is a finite nonnegative
    number; words, negative offsets and non-finite values are never read as one, and no text raises."""
    assert audit._is_nonnegative_position(repr(number)) is (math.isfinite(number) and number >= 0)
    try:
        value = float(text)
    except ValueError:
        value = None
    assert audit._is_nonnegative_position(text) is (value is not None and math.isfinite(value) and value >= 0)


# --- native route output -----------------------------------------------------------------------------------------

ROUTE_FAULTS = [None, None, "route_changed", "late", "early_depart", "missing", "extra", "vaporized", "position",
                "lane", "exit_times", "duplicate", "replaced", "tripinfo_missing", "tripinfo_arrival", "count"]


@st.composite
def completed_cohorts(draw):
    """Approved routes and the vehicle-route and trip outputs of a run in which every vehicle completed them."""
    approved, observed, tripinfos = ET.Element("routes"), ET.Element("routes"), ET.Element("tripinfos")
    end = 600
    for index in range(draw(st.integers(1, 4))):
        edges = draw(st.lists(st.sampled_from(["a", "b", "c", "d"]), min_size=1, max_size=4))
        depart = draw(st.integers(0, 100))
        steps = draw(st.lists(st.integers(1, 50), min_size=len(edges), max_size=len(edges)))
        exits = [depart + sum(steps[:position + 1]) for position in range(len(edges))]
        planned = {"id": f"v{index}", "depart": str(depart)}
        trip = {"id": f"v{index}", "depart": f"{depart}.00", "arrival": f"{exits[-1]}.00", "vaporized": ""}
        if draw(st.booleans()):
            position = draw(st.integers(0, 80))
            planned.update(departPos=str(position), arrivalPos=str(position + 5))
            trip.update(departPos=f"{position}.00", arrivalPos=f"{position + 5}.004")
        if draw(st.booleans()):
            planned.update(departLane="0", arrivalLane="1")
            trip.update(departLane=f"{edges[0]}_0", arrivalLane=f"{edges[-1]}_1")
        ET.SubElement(ET.SubElement(approved, "vehicle", planned), "route", edges=" ".join(edges))
        ET.SubElement(ET.SubElement(observed, "vehicle", id=f"v{index}", depart=f"{depart}.00",
                                    arrival=f"{exits[-1]}.00"),
                      "route", edges=" ".join(edges), exitTimes=" ".join(f"{value}.00" for value in exits))
        ET.SubElement(tripinfos, "tripinfo", trip)
    return approved, observed, tripinfos, end


@settings(max_examples=80)
@given(completed_cohorts(), st.sampled_from(ROUTE_FAULTS), st.data())
def test_native_route_check_passes_only_the_exact_approved_cohort(cohort, fault, data):
    """b2810d51, ddedffb2, 642b2f84: the native run passes only when every approved vehicle, and no other, arrived
    inside the window on exactly its approved route, lane and endpoint position with complete exit times and a
    normal trip record. Any single deviation fails; the output files are only read."""
    approved, observed, tripinfos, end = cohort
    count = len(approved)
    vehicle = data.draw(st.sampled_from(observed.findall("vehicle")))
    trip = next(row for row in tripinfos if row.get("id") == vehicle.get("id"))
    route = vehicle.find("route")
    plan = next(row for row in approved if row.get("id") == vehicle.get("id"))
    if fault == "route_changed":
        route.set("edges", route.get("edges") + " z")
        route.set("exitTimes", route.get("exitTimes") + " " + vehicle.get("arrival"))
    elif fault == "late":
        end = int(float(vehicle.get("arrival"))) - 1
    elif fault == "early_depart":
        vehicle.set("depart", str(float(plan.get("depart")) - 1))
        trip.set("depart", vehicle.get("depart"))
    elif fault == "missing":
        observed.remove(vehicle)
    elif fault == "extra":
        ET.SubElement(ET.SubElement(observed, "vehicle", id="ghost", depart="0.00", arrival="5.00"), "route",
                      edges="a", exitTimes="5.00")
    elif fault == "vaporized":
        trip.set("vaporized", data.draw(st.sampled_from(["true", "teleport", "end", "1"])))
    elif fault == "position":
        assume(plan.get("arrivalPos") is not None)
        trip.set("arrivalPos", str(float(plan.get("arrivalPos")) + data.draw(st.sampled_from([0.02, -0.5, 3.0]))))
    elif fault == "lane":
        assume(plan.get("departLane") is not None)
        trip.set("departLane", trip.get("departLane")[:-1] + "1")
    elif fault == "exit_times":
        route.set("exitTimes", " ".join(route.get("exitTimes").split()[:-1]))
    elif fault == "duplicate":
        observed.append(copy.deepcopy(vehicle))
    elif fault == "replaced":
        route.set("replacedOnEdge", "a")
    elif fault == "tripinfo_missing":
        tripinfos.remove(trip)
    elif fault == "tripinfo_arrival":
        trip.set("arrival", str(float(trip.get("arrival")) + 1))
    with tempfile.TemporaryDirectory() as tmp:
        files = [Path(tmp) / name for name in ("approved.rou.xml", "vehroutes.xml", "tripinfo.xml")]
        for path, tree in zip(files, (approved, observed, tripinfos)):
            ET.ElementTree(tree).write(path)
        before = [path.read_bytes() for path in files]
        result = audit._inspect_vehicle_routes(files[0], files[1], count + (fault == "count"), end, files[2])
        assert before == [path.read_bytes() for path in files]
    assert result["status"] == ("pass" if fault is None else "fail"), result
    if fault is None:
        assert result["complete_count"] == result["planned_count"] == result["observed_count"] == count
        assert not result["failures"] and not result["missing_vehicle_ids"] and not result["extra_vehicle_ids"]
    elif "failures" in result:
        assert set(result["missing_vehicle_ids"]) == ({vehicle.get("id")} if fault == "missing" else set())
        assert result["extra_vehicle_ids"] == (["ghost"] if fault == "extra" else [])


@settings(max_examples=60)
@given(st.lists(st.tuples(st.sampled_from(["j", "cluster_1_2", "n-3"]), st.sampled_from(["junction", "junction", "collision"]),
                          st.booleans(), st.sampled_from(["v0", "v1", "v2"]), st.sampled_from(["v0", "v1", "v2"]),
                          st.integers(0, 500)), max_size=4))
def test_junction_collisions_are_listed_only_when_every_collision_is_inside_a_junction(events):
    """1174e350: a run's collisions are a review item only when every one of them is a junction collision on an
    internal lane; then each is listed with its junction, time and the movement of both vehicles from the approved
    routes. One collision anywhere else gives no list at all."""
    net = ET.Element("net")
    for junction in ("j", "cluster_1_2", "n-3"):
        ET.SubElement(net, "edge", {"id": f"in_{junction}", "from": "far", "to": junction})
        ET.SubElement(net, "edge", {"id": f"out_{junction}", "from": junction, "to": "far"})
        ET.SubElement(net, "edge", {"id": f":{junction}_0", "function": "internal"})
    routes = ET.Element("routes")
    plans = {"v0": ["in_j", "out_j"], "v1": ["in_cluster_1_2", "out_cluster_1_2", "in_j", "out_j"], "v2": ["out_n-3"]}
    for name, edges in plans.items():
        ET.SubElement(ET.SubElement(routes, "vehicle", id=name, depart="0"), "route", edges=" ".join(edges))
    collisions = ET.Element("collisions")
    for junction, kind, internal, collider, victim, time in events:
        ET.SubElement(collisions, "collision", type=kind, lane=f":{junction}_3_0" if internal else f"in_{junction}_0",
                      collider=collider, victim=victim, time=str(time))
    with tempfile.TemporaryDirectory() as tmp:
        files = [Path(tmp) / name for name in ("collisions.xml", "net.xml", "routes.xml")]
        for path, tree in zip(files, (collisions, net, routes)):
            ET.ElementTree(tree).write(path)
        rows = audit._junction_collisions(*files)
        assert audit._junction_collisions(Path(tmp) / "absent.xml", files[1], files[2]) is None
    if any(kind != "junction" or not internal for _, kind, internal, _, _, _ in events):
        assert rows is None
        return
    assert len(rows) == len(events)
    for row, (junction, _, _, collider, victim, time) in zip(rows, events):
        assert (row["junction"], row["collider"], row["victim"], row["time_s"]) == (junction, collider, victim, float(time))
        for role, name in (("collider_movement", collider), ("victim_movement", victim)):
            expected = [f"in_{junction}", f"out_{junction}"]
            through = any(plans[name][index:index + 2] == expected for index in range(len(plans[name]) - 1))
            assert row[role] == (expected if through else None)


# --- endpoints through merged roads ------------------------------------------------------------------------------

@st.composite
def merged_requests(draw, rebuild=None, origins=("a", "gone"), targets=("b", "gone")):
    """A chain e0..ek merged into ``m``, a removed road ``gone``, kept roads ``a`` and ``b``, and requests.

    The kept road ``a`` is optionally rebuilt half a metre aside and two metres shorter in the candidate."""
    count, lanes = draw(st.integers(2, 4)), draw(st.integers(1, 2))
    lengths = draw(st.lists(st.integers(6, 30), min_size=count, max_size=count))
    xs = [0]
    for length in lengths:
        xs.append(xs[-1] + length)
    source, candidate = ET.Element("net", version="1.20"), ET.Element("net", version="1.20")
    for root in (source, candidate):
        ET.SubElement(root, "location", netOffset="0,0", projParameter="!")

    def road(root, name, start, end, x0, x1):
        edge = ET.SubElement(root, "edge", {"id": name, "from": start, "to": end, "type": "residential"})
        for lane in range(lanes):
            ET.SubElement(edge, "lane", id=f"{name}_{lane}", index=str(lane), allow="passenger", speed="10",
                          length=str(x1 - x0), shape=f"{x0},{lane * 3} {x1},{lane * 3}")
        return edge

    for root in (source, candidate):
        road(root, "a", "west", "c0", -20, 0)
        road(root, "b", f"c{count}", "east", xs[-1], xs[-1] + 20)
    rebuilt = draw(st.booleans()) if rebuild is None else rebuild
    if rebuilt:
        for lane in candidate.find("edge[@id='a']").findall("lane"):
            lane.set("length", "18")
            lane.set("shape", f"-18,{int(lane.get('index')) * 3 + 0.5} 0,{int(lane.get('index')) * 3 + 0.5}")
    road(source, "gone", "far", "farther", 500, 520)
    for index in range(count):
        road(source, f"e{index}", f"c{index}", f"c{index + 1}", xs[index], xs[index + 1])
    for index in range(count - 1):
        for lane in range(lanes):
            ET.SubElement(source, "connection", {"from": f"e{index}", "to": f"e{index + 1}", "fromLane": str(lane),
                                                 "toLane": str(lane), "dir": "s"})
    merged = road(candidate, "m", "c0", f"c{count}", 0, xs[-1])
    ET.SubElement(merged, "param", key="removedNodeIds", value=" ".join(f"c{index}" for index in range(1, count)))
    length = {"a": 20, "b": 20, "gone": 20, **{f"e{index}": lengths[index] for index in range(count)}}
    chain = [f"e{index}" for index in range(count)]
    requests = ET.Element("routes")
    for number in range(draw(st.integers(1, 5))):
        attrs = {"id": f"v{number}", "depart": str(number),
                 "from": draw(st.sampled_from(list(origins) + (chain if "gone" in origins else []))),
                 "to": draw(st.sampled_from(list(targets) + chain))}
        if draw(st.booleans()):
            attrs["departPos"] = str(draw(st.integers(0, length[attrs["from"]])))
        if draw(st.booleans()):
            attrs["arrivalPos"] = str(draw(st.integers(0, length[attrs["to"]])))
        ET.SubElement(requests, "trip", attrs)
    return source, candidate, requests, {name: xs[index] for index, name in enumerate(chain)}, length, rebuilt


@given(merged_requests())
def test_requests_keep_their_physical_endpoints_through_a_merge_and_removed_endpoints_are_isolated(case):
    """b2810d51, ddedffb2, 642b2f84, 32734fd8, c8df073f: every original request stays in the mapped file exactly
    once. An endpoint on an unchanged road is untouched; an endpoint on a merged road moves to the merged road at
    the same physical position; a default placement on a rebuilt kept road stays road-relative while an explicit
    position that no longer lies on it is unresolved; a request with an endpoint on a removed road is listed as
    removed, keeps its logical roads and loses its positions; one unresolved request makes the mapping
    review_required, never pass."""
    source, candidate, requests, start, length, rebuilt = case
    before = ET.tostring(source), ET.tostring(candidate), ET.tostring(requests)
    mapped, report = map_merged_od_requests(source, candidate, requests)
    assert (ET.tostring(source), ET.tostring(candidate), ET.tostring(requests)) == before
    trips, rows = requests.findall("trip"), mapped.findall("trip")
    assert [row.get("id") for row in rows] == [trip.get("id") for trip in trips]
    assert report["request_count"] == len(trips) == len(report["requests"])
    failures = {row["vehicle_id"]: row for row in report["unresolved_requests"]}
    removed, unresolved, relative = [], [], []
    for trip, row in zip(trips, rows):
        origin, target = trip.get("from"), trip.get("to")
        alias = {name: "m" if name in start else name for name in (origin, target)}
        depart = start[origin] + float(trip.get("departPos", min(5.1, length[origin]))) if origin in start else None
        arrive = start[target] + float(trip.get("arrivalPos", length[target])) if target in start else None
        assert row.get("depart") == trip.get("depart")
        if "gone" in (origin, target):
            removed.append(trip.get("id"))
        elif (origin in start and target in start and origin != target and arrive < depart - 1e-9
              or rebuilt and origin == "a" and trip.get("departPos") is not None):
            unresolved.append(trip.get("id"))
        else:
            assert trip.get("id") not in failures
            if rebuilt and origin == "a":
                relative.append(trip.get("id"))
            assert (row.get("from"), row.get("to")) == (alias[origin], alias[target])
            for key, expected, name in (("departPos", depart, origin), ("arrivalPos", arrive, target)):
                if expected is None:
                    assert row.get(key) == trip.get(key)
                else:
                    assert float(row.get(key)) == pytest.approx(expected, abs=1e-6)
            continue
        failure = failures[trip.get("id")]
        assert (row.get("from"), row.get("to")) == (alias[origin], alias[target])
        assert row.get("departPos") is None and row.get("arrivalPos") is None
        assert failure["classification"] == ("source_endpoint_removed" if "gone" in (origin, target)
                                             else "physical_position_unresolved")
        assert failure["removed_source_edge_ids"] == [name for name in (origin, target) if name == "gone"]
    assert sorted(failures) == sorted(removed + unresolved)
    assert report["removed_endpoint_vehicle_ids"] == removed
    assert report["removed_endpoint_request_count"] == len(removed)
    assert report["logical_only_request_count"] == len(unresolved)
    assert report["road_relative_request_count"] == len(relative)
    assert report["physical_request_count"] == len(trips) - len(removed) - len(unresolved) - len(relative)
    assert report["status"] == ("review_required" if failures else "pass")
    modes = {row["vehicle_id"]: row["probe_mode"] for row in report["requests"]}
    assert {key for key, mode in modes.items() if mode == "removed_endpoint"} == set(removed)
    assert {key for key, mode in modes.items() if mode == "logical_only"} == set(unresolved)
    assert {key for key, mode in modes.items() if mode == "road_relative_endpoints"} == set(relative)


@given(merged_requests(rebuild=True, origins=("a",), targets=("b",)))
def test_default_placements_on_a_rebuilt_road_stay_road_relative_and_explicit_positions_are_not_guessed(case):
    """32734fd8: on a kept road that was rebuilt, a request with the default departure placement keeps its road
    and its default (the displacement is recorded, no position is invented), while an explicit position that is
    no longer on the road within 0.02 m is unresolved and reported, never silently moved."""
    source, candidate, requests, _, _, _ = case
    mapped, report = map_merged_od_requests(source, candidate, requests)
    records = {row["vehicle_id"]: row for row in report["requests"]}
    for trip, row in zip(requests.findall("trip"), mapped.findall("trip")):
        record = records[trip.get("id")]
        assert row.get("from") == "a" and row.get("departPos") is None
        if trip.get("departPos") is None:
            depart = next(end for end in record["endpoints"] if end["role"] == "depart")
            assert record["probe_mode"] == "road_relative_endpoints"
            assert depart["position_semantics"] == "road_relative_default" and depart["candidate_edge_id"] == "a"
            assert all(lane["point_displacement_m"] == pytest.approx(math.hypot(2.0, 0.5)) for lane in depart["lanes"])
        else:
            assert record["probe_mode"] == "logical_only" and record["endpoints"] == []
    explicit = [trip.get("id") for trip in requests.findall("trip") if trip.get("departPos") is not None]
    assert [row["vehicle_id"] for row in report["unresolved_requests"]] == explicit
    assert report["road_relative_request_count"] == len(records) - len(explicit)
    assert report["status"] == ("review_required" if explicit else "pass")


@given(merged_requests())
def test_requests_on_an_unchanged_network_are_returned_unchanged(case):
    """b2810d51, c8df073f: when no road changed, no request is rewritten: the mapped file is the original file,
    nothing is reported as changed or unresolved, and every request counts as physical."""
    source, _, requests, _, _, _ = case
    mapped, report = map_merged_od_requests(source, copy.deepcopy(source), requests)
    assert ET.tostring(mapped) == ET.tostring(requests)
    assert report["status"] == "pass" and report["changed"] is False and report["unresolved_requests"] == []
    assert report["physical_request_count"] == report["request_count"] == len(requests.findall("trip"))
    assert all(row["endpoints"] == [] and row["candidate"] == row["source"] for row in report["requests"])


@given(merged_requests(), st.sampled_from(["frame", "lane_table", "lane_index", "duplicate_index", "unknown_road"]))
def test_endpoint_mapping_refuses_other_coordinate_frames_and_malformed_lane_correspondence(case, fault):
    """c8df073f, 32734fd8: endpoints are compared only inside one declared coordinate frame, and a declared lane
    correspondence must name existing source roads and lanes and distinct candidate lanes; otherwise the mapping
    raises instead of projecting anything."""
    source, candidate, requests, _, _, _ = case
    lanes = None
    if fault == "frame":
        candidate.find("location").set("netOffset", "1,0")
    elif fault == "lane_table":
        lanes = [("a", {"0": "0"})]
    elif fault == "lane_index":
        lanes = {"a": {"7": "0"}}
    elif fault == "duplicate_index":
        lanes = {"a": {"0": "0", "1": "0"}} if len(source.find("edge").findall("lane")) == 2 else {"a": {"0": 0}}
    else:
        lanes = {"no-such-road": {"0": "0"}}
    with pytest.raises(ValueError):
        map_merged_od_requests(source, candidate, requests, source_lane_indices=lanes)
