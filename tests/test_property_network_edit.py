"""Property tests for fixed bugs in the typed network edits behind `astra network verify-edit`.

Each test names the commit that fixed the bug and states the general rule the bug broke. The tests call the
pure helpers of `network_edit_operations` and `network_link_semantics`; none starts netconvert or SUMO.
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
from unittest import mock
import xml.etree.ElementTree as ET

from hypothesis import given, settings, strategies as st

import astra_sumo.core.network_edit_operations as edits
from astra_sumo.core.network.network_link_semantics import (
    _boundary_lane_mapping, _compare, _compare_load_warnings, _remap_lanes, load_warning_messages)
from astra_sumo.core.network_edit_operations import (
    SCOPED_EDIT_TYPES, _classify_protected_green_conflicts, _key, _lane_count_connections, _lane_count_layout,
    _lane_count_members, _lane_count_road_movements, _lane_count_template, _line_shape, _new_lane_service,
    _remap_lane_count_facts, _retained_signal_programs, _road_shape_matches, check_lane_artifact_positions,
    validate_scoped_operation)
from astra_sumo.core.osm_access import _permission_set

VERSION = "1.20"
MODE_SETS = ["passenger", "bus", "passenger bus", "bicycle", "pedestrian", "passenger bicycle"]


def _edge(edge_id, modes, **attributes):
    edge = ET.Element("edge", {"id": edge_id, **attributes})
    for index, allow in enumerate(modes):
        ET.SubElement(edge, "lane", {"id": f"{edge_id}_{index}", "index": str(index), "allow": allow})
    return edge


@st.composite
def lane_count_requests(draw, lanes=None):
    """Lane permissions of one road and a set_lane_count request for it."""
    lanes = lanes or draw(st.lists(st.sampled_from(MODE_SETS), min_size=1, max_size=5))
    old = len(lanes)
    params = {"edge_id": "road"}
    shape = draw(st.sampled_from(["remove", "left", "right", "count"] if old > 1 else ["left", "right", "count"]))
    if shape == "remove":
        params.update(num_lanes=old - 1, remove_index=draw(st.integers(0, old - 1)))
    elif shape == "count":
        params["num_lanes"] = draw(st.integers(1, old + 2))
    else:
        params.update(num_lanes=old + 1, add_side=shape)
    if draw(st.booleans()):
        params["vehicle_class"] = draw(st.sampled_from(["passenger", "bus", "bicycle", "pedestrian"]))
    return lanes, params


@given(case=lane_count_requests())
def test_lane_count_layout_keeps_every_surviving_lane_once_and_in_order(case):
    """1afcd37c, 36265b83, 39fac8c9: a lane-count edit keeps the physical lane correspondence.

    The old-to-new index map is strictly increasing (so one-to-one), covers min(old, new) lanes, removes only
    lanes of the selected class, and puts new lanes directly beside the template lane of that class. A request
    is rejected exactly when the selected class cannot supply the removed lanes.
    """
    lanes, params = case
    edge = _edge("road", lanes)
    old, new = len(lanes), params["num_lanes"]
    members = [index for index, allow in enumerate(lanes)
               if "vehicle_class" not in params or params["vehicle_class"] in allow.split()]
    impossible = (not members or "remove_index" in params and params["remove_index"] not in members
                  or "remove_index" not in params and old - new > len(members))
    try:
        mapping = _lane_count_layout(params, edge, VERSION)
    except ValueError:
        assert impossible
        return
    assert not impossible
    assert _lane_count_members(params, edge, VERSION) == members
    kept = sorted(mapping)
    assert set(kept) <= set(range(old)) and set(mapping.values()) <= set(range(new))
    assert all(mapping[a] < mapping[b] for a, b in zip(kept, kept[1:]))
    assert len(mapping) == min(old, new)
    removed = set(range(old)) - set(mapping)
    assert removed <= set(members)
    if "remove_index" in params:
        assert removed == {params["remove_index"]}
    added = sorted(set(range(new)) - set(mapping.values()))
    template = _lane_count_template(params, edge, VERSION)
    assert template in members
    if added:
        assert added == list(range(added[0], added[-1] + 1))
        assert mapping[template] in (added[0] - 1, added[-1] + 1)
        assert mapping[template] == (added[-1] + 1 if params.get("add_side") == "right" else added[0] - 1)


SAVED = {"shape": "0.00,0.00 5.00,1.00", "keepClear": "false", "speed": "8.33", "visibility": "4.5", "pass": "true"}


@st.composite
def lane_count_networks(draw, uniform=False):
    """Three roads in a row (in -> road -> out) with saved turns, and a lane-count request for the middle one."""
    modes = st.just("passenger bus") if uniform else st.sampled_from(MODE_SETS)
    roads = {name: draw(st.lists(modes, min_size=1, max_size=3 if name != "road" else 4))
             for name in ("in", "road", "out")}
    lanes, params = draw(lane_count_requests(roads["road"]))
    if uniform and params.get("vehicle_class") not in (None, "passenger", "bus"):
        del params["vehicle_class"]
    root = ET.Element("net", {"version": VERSION})
    for name, values in roads.items():
        root.append(_edge(name, values))
    link = 0
    for first, last in (("in", "road"), ("road", "out")):
        pairs = [(a, b) for a in range(len(roads[first])) for b in range(len(roads[last]))]
        for a, b in draw(st.lists(st.sampled_from(pairs), unique=True, max_size=len(pairs))):
            attributes = {"from": first, "fromLane": str(a), "to": last, "toLane": str(b)}
            attributes.update(draw(st.dictionaries(st.sampled_from(sorted(SAVED)), st.none(), max_size=3)
                                   .map(lambda chosen: {key: SAVED[key] for key in chosen})))
            if draw(st.booleans()):
                attributes.update(tl="shared", linkIndex=str(link))
                link += 1
            shared = sorted(set(roads[first][a].split()) & set(roads[last][b].split()))
            if shared and draw(st.booleans()):
                attributes["allow"] = " ".join(draw(st.lists(st.sampled_from(shared), min_size=1, unique=True)))
            ET.SubElement(root, "connection", attributes)
    return root, roads, params


def _layout_or_none(params, root):
    try:
        return _lane_count_layout(params, root.find("edge[@id='road']"), VERSION)
    except ValueError:
        return None


def _new_lane_modes(roads, params, mapping, root):
    """Classes of every resulting lane: its source lane, or the template lane for an added one."""
    template = _lane_count_template(params, root.find("edge[@id='road']"), VERSION)
    origin = {new: old for old, new in mapping.items()}
    road = [set(roads["road"][origin.get(new, template)].split()) for new in range(params["num_lanes"])]
    return {"road": road, **{name: [set(value.split()) for value in roads[name]] for name in ("in", "out")}}


@given(case=lane_count_networks())
def test_lane_count_turns_follow_the_lane_map_and_keep_their_saved_rules(case):
    """a06076ab, 3439ae5c, d3981742: retained turns are renumbered, never rebuilt, dropped or duplicated.

    Every source turn whose lanes survive appears once at the mapped lane pair with its saved shape, driving
    rules, signal binding and effective permissions. Every other written turn lies on lanes that exist after
    the edit and allows only classes that both of its lanes carry, so a removed bus lane cannot hand bus
    access to a car lane.
    """
    root, roads, params = case
    mapping = _layout_or_none(params, root)
    if mapping is None:
        return
    records = _lane_count_connections(params, root)
    keys = [_key(ET.Element("connection", record)) for record in records]
    assert len(set(keys)) == len(keys)
    by_key = dict(zip(keys, records))
    modes = _new_lane_modes(roads, params, mapping, root)
    retained = set()
    for row in root.findall("connection"):
        key = _key(row)
        ends = [(mapping.get(index) if edge == "road" else index) for edge, index in (key[:2], key[2:])]
        if None in ends:
            continue
        target = (key[0], ends[0], key[2], ends[1])
        retained.add(target)
        record = by_key[target]
        for name in (*SAVED, "tl", "linkIndex"):
            assert record.get(name) == row.get(name)
        assert _permission_set(record) == _permission_set(row.attrib, network_version=VERSION)
    for key, record in by_key.items():
        assert key[1] < len(modes[key[0]]) and key[3] < len(modes[key[2]])
        if key not in retained:
            allowed = _permission_set(record)
            assert allowed and "allow" in record
            assert allowed <= modes[key[0]][key[1]] & modes[key[2]][key[3]]
            assert "shape" not in record


@given(case=lane_count_networks(uniform=True))
def test_lane_count_keeps_every_road_turn_and_connects_each_added_lane(case):
    """d3981742: on lanes of one class a lane-count edit keeps every road-to-road turn and serves new lanes.

    The set of (from road, to road) turns is unchanged. An added lane gets the turns of its template lane on
    each side, and a cloned signal-controlled turn inherits the binding of the turn it was cloned from.
    """
    root, roads, params = case
    mapping = _layout_or_none(params, root)
    records = _lane_count_connections(params, root)
    source = {_key(row): row for row in root.findall("connection")}
    assert {(key[0], key[2]) for key in source} == {(row["from"], row["to"]) for row in records}
    template = _lane_count_template(params, root.find("edge[@id='road']"), VERSION)
    added = sorted(set(range(params["num_lanes"])) - set(mapping.values()))
    by_key = {_key(ET.Element("connection", record)): record for record in records}
    for lane in added:
        for key, row in source.items():
            clone = None
            if key[2:] == ("road", template):
                clone = (key[0], key[1], "road", lane)
            elif key[:2] == ("road", template):
                clone = ("road", lane, key[2], key[3])
            if clone is not None:
                assert clone in by_key
                assert (by_key[clone].get("tl"), by_key[clone].get("linkIndex")) == (row.get("tl"), row.get("linkIndex"))


@given(case=lane_count_networks(), data=st.data())
def test_declared_lane_count_turns_are_written_exactly_as_declared(case, data):
    """a06076ab: an explicit turn list is complete; it keeps saved rules of known turns and its own permissions.

    The written turns are the declared pairs in the declared order. A declared `allow` or `disallow` replaces
    the inherited directive; a declared turn that the default layout also has keeps that turn's saved rules.
    """
    root, roads, params = case
    if _layout_or_none(params, root) is None:
        return
    default = {_key(ET.Element("connection", record)): record for record in _lane_count_connections(params, root)}
    count = {"in": len(roads["in"]), "road": params["num_lanes"], "out": len(roads["out"])}
    pairs = [(first, a, last, b) for first, last in (("in", "road"), ("road", "out"))
             for a in range(count[first]) for b in range(count[last])]
    declared = []
    for first, a, last, b in data.draw(st.lists(st.sampled_from(pairs), unique=True, max_size=6)):
        row = {"from": first, "fromLane": a, "to": last, "toLane": b}
        choice = data.draw(st.sampled_from(["inherit", "allow", "disallow"]))
        if choice != "inherit":
            row[choice] = data.draw(st.sampled_from(["bus", "passenger", "bicycle"]))
        declared.append(row)
    records = _lane_count_connections({**params, "connections": declared}, root)
    assert [_key(ET.Element("connection", record)) for record in records] == \
        [(row["from"], row["fromLane"], row["to"], row["toLane"]) for row in declared]
    for row, record in zip(declared, records):
        inherited = default.get((row["from"], row["fromLane"], row["to"], row["toLane"]), {})
        for name in ("allow", "disallow"):
            if {"allow", "disallow"} & row.keys():
                assert record.get(name) == row.get(name)
            else:
                assert record.get(name) == inherited.get(name)
        for name in (*SAVED, "tl", "linkIndex"):
            assert record.get(name) == inherited.get(name)


@st.composite
def signal_networks(draw):
    """One signal that controls every lane of `road` with its own link index."""
    count = draw(st.integers(1, 4))
    states = st.text("Ggry", min_size=count, max_size=count)
    phases = draw(st.lists(st.tuples(st.integers(1, 90), states), min_size=1, max_size=4))
    root = ET.Element("net", {"version": VERSION})
    root.append(_edge("road", ["passenger"] * count))
    root.append(_edge("out", ["passenger"]))
    logic = ET.SubElement(root, "tlLogic", {"id": "shared", "programID": "0", "type": "static", "offset": "0"})
    for duration, state in phases:
        ET.SubElement(logic, "phase", {"duration": str(duration), "state": state})
    for index in range(count):
        ET.SubElement(root, "connection", {"from": "road", "fromLane": str(index), "to": "out", "toLane": "0",
                                           "tl": "shared", "linkIndex": str(index)})
    params = draw(lane_count_requests(["passenger"] * count))[1]
    params.pop("vehicle_class", None)
    return root, count, params


def _renumbered_signal_candidate(before, count, mapping, permutation, number_format):
    """The candidate a correct lane-count edit yields: lanes renumbered, link indices permuted, times reformatted."""
    after = deepcopy(before)
    for row in list(after.findall("connection")):
        old = int(row.get("fromLane"))
        if old not in mapping:
            after.remove(row)
            continue
        row.set("fromLane", str(mapping[old]))
        row.set("linkIndex", str(permutation[old]))
    logic = after.find("tlLogic")
    logic.set("offset", number_format.format(0.0))
    for phase in logic.findall("phase"):
        state = phase.get("state")
        phase.set("state", "".join(state[permutation.index(index)] for index in range(count)))
        phase.set("duration", number_format.format(float(phase.get("duration"))))
    return after


@given(case=signal_networks(), data=st.data(), number_format=st.sampled_from(["{:.0f}", "{:.1f}", "{:.3f}", "{:e}"]))
def test_retained_signal_programs_follow_lanes_not_index_spelling(case, data, number_format):
    """3439ae5c, a06076ab: a retained turn keeps its signal program through lane and link renumbering.

    Renumbered lanes, permuted link indices and reformatted times are not a change; a different state for one
    retained turn is a change of exactly that turn; the state column of a removed lane is not compared.
    """
    before, count, params = case
    mapping = _lane_count_layout(params, before.find("edge[@id='road']"), VERSION)
    permutation = list(data.draw(st.permutations(range(count))))
    operation = {"operation": "set_lane_count", "params": params}
    after = _renumbered_signal_candidate(before, count, mapping, permutation, number_format)
    result = _retained_signal_programs(before, after, operation, {"shared"})
    assert result["status"] == "pass" and not result["differences"]
    assert result["checked_connection_count"] == len(mapping)
    assert result["declared_removed_connection_count"] == count - len(mapping)
    lane = data.draw(st.integers(0, count - 1))
    phase = data.draw(st.sampled_from(after.findall("tlLogic/phase")))
    state = list(phase.get("state"))
    state[permutation[lane]] = "G" if state[permutation[lane]] != "G" else "r"
    phase.set("state", "".join(state))
    changed = _retained_signal_programs(before, after, operation, {"shared"})
    if lane in mapping:
        assert changed["status"] == "fail"
        assert [row["source_connection"] for row in changed["differences"]] == [["road", lane, "out", 0]]
        assert changed["differences"][0]["reason"] == "retained_signal_program_changed"
    else:
        assert changed["status"] == "pass"
    for kind in ("relocate_tls_control", "demote_duplicate_tls"):
        assert _retained_signal_programs(before, after, {"operation": kind, "params": {}}, {"shared"})["status"] == \
            "not_applicable"


@settings(max_examples=25)
@given(case=lane_count_requests(), neighbors=st.lists(st.sampled_from(["road_0", "road_1", "road_x", "roadway", "r"]),
                                                      unique=True, max_size=3), data=st.data())
def test_lane_fact_remap_uses_lane_membership_and_leaves_the_facts_file_alone(case, neighbors, data):
    """c0cf78be, 1afcd37c: facts are renumbered for lanes of the edited road only, by the declared lane map.

    A lane of another road keeps its id even when that road's id starts with the edited road's id. A lane of
    the edited road becomes its mapped lane or is marked removed. The source facts file keeps its bytes.
    """
    lanes, params = case
    edge = _edge("road", lanes)
    try:
        mapping = _lane_count_layout(params, edge, VERSION)
    except ValueError:
        return
    net = ET.Element("net", {"version": VERSION})
    net.append(edge)
    for name in neighbors:
        net.append(_edge(name, ["passenger", "passenger"]))
    lane_ids = [lane.get("id") for lane in net.iter("lane")]
    if len(set(lane_ids)) != len(lane_ids):
        return
    chosen = data.draw(st.lists(st.sampled_from(lane_ids + ["unknown_0"]), min_size=1, max_size=6))
    facts = [{"id": f"f{number}", "kind": "speed", "selector": {"lane_id": lane}, "expected": 10}
             for number, lane in enumerate(chosen)]
    facts.append({"id": "group", "kind": "lane_count", "selector": {"lane_ids": list(chosen)}, "expected": 1})
    with tempfile.TemporaryDirectory() as folder:
        source, table, output = (Path(folder) / name for name in ("source.net.xml", "facts.json", "out.json"))
        source.write_bytes(ET.tostring(net))
        table.write_text(json.dumps({"sources": [], "facts": facts}), encoding="utf-8")
        saved = table.read_bytes()
        plan = {"source": {"path": str(source)}, "operation": {"params": params},
                "lane_index_mapping": {str(old): new for old, new in mapping.items()}}
        record = _remap_lane_count_facts(table, plan, output)
        assert table.read_bytes() == saved
        written = json.loads(output.read_text(encoding="utf-8"))["facts"]

    def expected(lane):
        own = [index for index in range(len(lanes)) if lane == f"road_{index}"]
        if not own:
            return lane
        return f"road_{mapping[own[0]]}" if own[0] in mapping else f"removed-by-edit:{lane}"

    assert [row["selector"]["lane_id"] for row in written[:-1]] == [expected(lane) for lane in chosen]
    assert written[-1]["selector"]["lane_ids"] == [expected(lane) for lane in chosen]
    assert record["lane_id_mapping"] == {lane: expected(lane) for lane in chosen if lane.startswith("road_")
                                         and lane[5:].isdigit() and int(lane[5:]) < len(lanes)}


ROADS = ["in", "road", "out", "side"]
access_tables = st.dictionaries(
    st.tuples(st.sampled_from(ROADS), st.integers(0, 2), st.sampled_from(ROADS), st.integers(0, 2)),
    st.sets(st.sampled_from(["passenger", "bus", "bicycle"]), min_size=1), max_size=8)


@given(source=access_tables, candidate=access_tables, shift=st.integers(0, 3), declared=st.booleans())
def test_lane_count_road_movements_report_every_lost_class_by_road(source, candidate, shift, declared):
    """d3981742: turns at the edited road are compared by road and vehicle class, not by lane number.

    Every class that a source road turn had and the candidate lacks is listed as lost, and nothing else is.
    Lane renumbering changes nothing. A loss fails unless the request declared its turns, which asks for review.
    """
    params = {"edge_id": "road", **({"connections": []} if declared else {})}
    report = _lane_count_road_movements(source, candidate, params)

    def by_road(table):
        result = {}
        for (first, _, last, _), modes in table.items():
            if "road" in (first, last):
                result.setdefault((first, last), set()).update(modes)
        return result

    before, after = by_road(source), by_road(candidate)
    lost = {(row["from"], row["to"]): set(row["vehicle_classes"]) for row in report["lost"]}
    added = {(row["from"], row["to"]): set(row["vehicle_classes"]) for row in report["added"]}
    assert lost == {pair: modes - after.get(pair, set()) for pair, modes in before.items() if modes - after.get(pair, set())}
    assert added == {pair: modes - before.get(pair, set()) for pair, modes in after.items() if modes - before.get(pair, set())}
    assert report["status"] == ("pass" if not lost else "review_required" if declared else "fail")
    renumbered = {(a, i + shift, b, j + 2 * shift): modes for (a, i, b, j), modes in candidate.items()}
    assert _lane_count_road_movements(source, renumbered, params) == report
    swapped = _lane_count_road_movements(candidate, source, params)
    assert (swapped["lost"], swapped["added"]) == (report["added"], report["lost"])


@given(case=lane_count_requests(), source=access_tables, candidate=access_tables, data=st.data())
def test_added_lane_service_counts_only_turns_its_classes_can_use(case, source, candidate, data):
    """95afde28, d3981742: an added lane is served only by a turn that shares a class with the lane itself.

    Retained lanes are never listed. A turn without a shared class changes nothing. Once every added lane has
    a usable turn on each side the report passes; with no added lane it is not_applicable.
    """
    lanes, params = case
    old_edge = _edge("road", lanes)
    try:
        mapping = _lane_count_layout(params, old_edge, VERSION)
    except ValueError:
        return
    template = _lane_count_template(params, old_edge, VERSION)
    origin = {new: old for old, new in mapping.items()}
    new_lanes = [lanes[origin.get(new, template)] for new in range(params["num_lanes"])]
    before, after = ET.Element("net", {"version": VERSION}), ET.Element("net", {"version": VERSION})
    before.append(old_edge)
    after.append(_edge("road", new_lanes))
    plan = {"operation": {"params": params}, "lane_index_mapping": {str(old): new for old, new in mapping.items()}}
    report = _new_lane_service(before, after, plan, source, candidate)
    added = sorted(set(range(params["num_lanes"])) - set(mapping.values()))
    assert [row["lane_index"] for row in report["lanes"]] == added
    assert report["status"] in {"pass", "review_required", "not_applicable"}
    assert (report["status"] == "not_applicable") == (not added)
    assert (report["status"] == "review_required") == any(row["unverified_boundaries"] for row in report["lanes"])
    for row in report["lanes"]:
        assert set(row["vehicle_classes"]) == set(new_lanes[row["lane_index"]].split())
    if not added:
        return
    lane = data.draw(st.sampled_from(added))
    foreign = sorted({"passenger", "bus", "bicycle", "pedestrian", "tram"} - set(new_lanes[lane].split()))
    useless = {**candidate, ("in", 9, "road", lane): {foreign[0]}, ("road", lane, "out", 9): {foreign[0]}}
    assert _new_lane_service(before, after, plan, source, useless) == report
    served = dict(candidate)
    for index in added:
        modes = set(new_lanes[index].split())
        served[("in", 9, "road", index)] = modes
        served[("road", index, "out", 9)] = modes
    assert _new_lane_service(before, after, plan, source, served)["status"] == "pass"


coordinates = st.floats(-5000, 5000, allow_nan=False).map(lambda value: round(value, 6))


@given(points=st.lists(st.tuples(coordinates, coordinates, coordinates), min_size=2, max_size=6, unique_by=lambda p: p[:2]),
       spatial=st.booleans(), lift=st.floats(0.05, 50), data=st.data())
def test_road_shapes_keep_their_dimension_and_elevation(points, spatial, lift, data):
    """4041a90f: a declared road shape is written and checked with the elevation it was given.

    The written text parses back to the declared points with the declared dimension. A candidate with the same
    points matches. For a 3D request a vertex moved only in height does not match, and a 2D request ignores
    height. Mixed dimensions and booleans are rejected.
    """
    declared = [list(point if spatial else point[:2]) for point in points]
    text = _line_shape(declared)
    parsed = [tuple(float(number) for number in token.split(",")) for token in text.split()]
    assert [len(point) for point in parsed] == [len(point) for point in declared]
    assert all(abs(a - b) <= 1e-9 for p, q in zip(parsed, declared) for a, b in zip(p, q))
    assert _road_shape_matches(parsed, declared)
    index = data.draw(st.integers(0, len(points) - 1))
    lifted = [point[:2] + ((point[2] if len(point) == 3 else 0.0) + (lift if position == index else 0.0),)
              for position, point in enumerate(parsed)]
    assert _road_shape_matches(lifted, declared) is (not spatial)
    for invalid in ([declared[0][:2], [*declared[1][:2], 0.0]], [[True, 0.0], [1.0, 1.0]], [declared[0]]):
        try:
            _line_shape(invalid)
        except ValueError:
            continue
        raise AssertionError(f"accepted {invalid}")


LANES = [f"l{number}" for number in range(6)]


@st.composite
def link_records(draw):
    """One junction of a loaded-link snapshot, in the saved (sorted) form."""
    links = {}
    for lane in draw(st.lists(st.sampled_from(LANES), unique=True, min_size=1, max_size=3)):
        rows = []
        for successor, via in draw(st.lists(st.tuples(st.sampled_from(LANES), st.sampled_from(LANES)), unique=True, max_size=3)):
            rows.append({"successor": successor, "via": via, "direction": draw(st.sampled_from("slrt")), "controls": [],
                         "has_priority": draw(st.booleans()), "state": draw(st.sampled_from("MmoO")),
                         "yield_to": sorted(draw(st.sets(st.sampled_from(LANES), max_size=3)))})
        links[lane] = sorted(rows, key=lambda row: (row["successor"], row["via"]))
    foes = {lane: sorted(draw(st.sets(st.sampled_from(LANES), max_size=3)))
            for lane in draw(st.sets(st.sampled_from(LANES), max_size=2))}
    return {"lane_links": links, "internal_foes": foes}


snapshots = st.dictionaries(st.sampled_from(["j0", "j1", "j2", "j3"]), link_records(), min_size=1)


@given(source=snapshots, native=snapshots, renamed=st.permutations(LANES), mutable=st.sets(st.sampled_from(["j0", "j1", "j2", "j3"])),
       data=st.data())
def test_loaded_link_comparison_follows_lane_renaming_and_never_passes_unseen(source, native, renamed, mutable, data):
    """22827f8c, f8dd29a9, 76be6d63: loaded links are compared through the declared lane renaming, per junction.

    Renaming by a one-to-one lane map and back returns the record. A candidate equal to the renamed source
    outside the edit and to the native build inside it passes. One changed stop rule or priority at one
    junction fails that junction with its own reference. A missing observation is unavailable, never a pass.
    """
    forward = {old: f"m{renamed.index(old)}" for old in LANES}
    backward = {new: old for old, new in forward.items()}
    for record in source.values():
        assert _remap_lanes(_remap_lanes(record, forward), backward) == record
    candidate = {node: deepcopy(native[node]) for node in native if node in mutable}
    candidate.update({node: _remap_lanes(record, forward) for node, record in source.items() if node not in mutable})
    native = {node: record for node, record in native.items() if node in mutable}
    observed = {"source": {"junctions": source}, "native": {"junctions": native}, "candidate": {"junctions": candidate}}
    expected_unresolved = sorted(f"native:{node}" for node in mutable & set(candidate) - set(native))
    result = _compare(observed, mutable, lane_mapping=forward)
    assert result["status"] == "pass" and not expected_unresolved
    assert result["compared_junction_counts"] == {"native": len(mutable & set(candidate)),
                                                  "source": len(set(source) - mutable)}
    missing = data.draw(st.sampled_from(["source", "native", "candidate"]))
    for broken in ({name: value for name, value in observed.items() if name != missing},
                   {**observed, missing: {"error": "worker failed"}}, {**observed, missing: None}):
        assert _compare(broken, mutable, lane_mapping=forward)["status"] == "unavailable"
    with_links = sorted(node for node, record in candidate.items() if any(record["lane_links"].values()))
    if with_links:
        node = data.draw(st.sampled_from(with_links))
        changed = deepcopy(candidate)
        lane = data.draw(st.sampled_from(sorted(lane for lane, rows in changed[node]["lane_links"].items() if rows)))
        row = data.draw(st.sampled_from(changed[node]["lane_links"][lane]))
        field = data.draw(st.sampled_from(["state", "has_priority", "direction"]))
        row[field] = {"state": row["state"].swapcase(), "has_priority": not row["has_priority"],
                      "direction": "s" if row["direction"] != "s" else "l"}[field]
        failed = _compare({**observed, "candidate": {"junctions": changed}}, mutable, lane_mapping=forward)
        assert failed["status"] == "fail"
        assert [(row["junction_id"], row["reference"]) for row in failed["differences"]] == \
            [(node, "native" if node in mutable else "source")]


@given(count=st.integers(1, 4), order=st.data(), fault=st.sampled_from(["none", "missing", "duplicate", "shared_target"]))
def test_boundary_lane_renaming_uses_declared_lane_indices(count, order, fault):
    """22827f8c: a renamed boundary road maps lanes by their `index`, in any document order, or not at all.

    With equal index sets every source lane maps to the candidate lane of the same index. A missing or
    repeated index, or two source roads sent to one candidate road, yields an error and no lane pairs.
    """
    source, candidate = ET.Element("net"), ET.Element("net")
    source.append(_edge("old", ["passenger"] * count))
    source.append(_edge("other", ["passenger"]))
    new = ET.SubElement(candidate, "edge", {"id": "new"})
    indices = list(order.draw(st.permutations(range(count))))
    if fault == "missing":
        indices = indices[1:]
    for index in indices:
        ET.SubElement(new, "lane", {"id": f"renamed_{index}", "index": str(index)})
    if fault == "duplicate":
        ET.SubElement(new, "lane", {"id": "again", "index": str(indices[0])})
    edge_map = {"old": "new", **({"other": "new"} if fault == "shared_target" else {})}
    mapping, errors = _boundary_lane_mapping(source, candidate, edge_map)
    if fault == "none":
        assert not errors and mapping == {f"old_{index}": f"renamed_{index}" for index in range(count)}
    else:
        assert errors and mapping == {}


warning_lines = st.lists(st.sampled_from([f"Warning: {text}" for text in ("a", "b", "c", "d")]), max_size=8)


@given(source=warning_lines, candidate=warning_lines, missing=st.sampled_from([None, "source", "candidate"]),
       errors=st.dictionaries(st.sampled_from(["source", "candidate", "native"]), st.text("abc", min_size=1, max_size=4)))
def test_load_warning_comparison_counts_every_line_once(source, candidate, missing, errors):
    """6b0bc0fd, fddd5482, 738c7263, 53faada9: load warnings are compared as multisets and gaps stay visible.

    Inherited plus source-only lines are all source lines, inherited plus candidate-only all candidate lines,
    repeats included. Without both observations nothing is counted. A message names new warnings only when
    there are some, and each failed observation is reported when the comparison is unavailable.
    """
    observed = {"snapshots": {"source": {}, "candidate": {}},
                "load_logs": {"source": {"warnings": source}, "candidate": {"warnings": candidate}}}
    if missing:
        del observed["snapshots"][missing]
    result = _compare_load_warnings(observed)
    if missing:
        assert result["status"] == "unavailable" and result["missing_observations"] == [missing]
        assert not {"inherited", "source_only", "candidate_only"} & result.keys()
    else:
        assert result["status"] == "measured"
        for name, lines in (("source_only", source), ("candidate_only", candidate)):
            assert result["inherited"]["count"] + result[name]["count"] == len(lines)
            assert all(result["inherited"]["lines"].get(line, 0) + result[name]["lines"].get(line, 0) == lines.count(line)
                       for line in set(lines))
        assert all(count > 0 for name in ("inherited", "source_only", "candidate_only")
                   for count in result[name]["lines"].values())
    for status in ("pass", "unavailable"):
        report = {"status": status, "load_warning_comparison": result, "observation_errors": errors}
        messages = load_warning_messages(report)
        new = result.get("candidate_only", {}).get("count", 0)
        assert len(messages) == bool(new) + (len(errors) if status == "unavailable" else 0)
        if status == "unavailable":
            assert all(any(name in message and text in message for message in messages) for name, text in errors.items())
        assert not new or str(new) in messages[0]


@st.composite
def lane_artifacts(draw):
    """Lane lengths and lane-bound additional elements, each with the verdict a reader of SUMO's rules expects."""
    lengths = {f"e_{index}": draw(st.floats(1, 500).map(lambda value: round(value, 2)))
               for index in range(draw(st.integers(1, 3)))}
    position = st.floats(-600, 600).map(lambda value: round(value, 2))
    root, verdicts = ET.Element("additional"), []
    for number in range(draw(st.integers(0, 6))):
        lane = draw(st.sampled_from([*lengths, "gone_0"]))
        kind = draw(st.sampled_from(["inductionLoop", "laneAreaDetector", "busStop", "parkingArea", "multi", "route"]))
        attributes = {"id": f"a{number}", "lane": lane}
        if draw(st.booleans()):
            attributes["friendlyPos"] = "true"
        values = []
        if kind == "route":
            ET.SubElement(root, "route", {"id": f"a{number}", "edges": "e"})
            continue
        if kind == "multi":
            ET.SubElement(root, "laneAreaDetector", {"id": f"a{number}", "lanes": " ".join(lengths), "pos": "0"})
            verdicts.append(None)
            continue
        if kind in {"inductionLoop", "laneAreaDetector"}:
            values.append(draw(position))
            attributes["pos"] = str(values[0])
        else:
            values.extend(draw(st.lists(position, min_size=1, max_size=2)))
            attributes.update(zip(("startPos", "endPos"), map(str, values)))
        length = lengths.get(lane)
        resolved = [value + length if value < 0 else value for value in values] if length is not None else []
        if kind == "laneAreaDetector" and length is not None:
            extent = draw(st.floats(0, 50).map(lambda value: round(value, 2)))
            attributes["length"] = str(extent)
            resolved.append(resolved[0] + extent)
        ET.SubElement(root, kind, attributes)
        verdicts.append(length is not None and all(0 <= value <= length for value in resolved))
    return lengths, root, verdicts


@settings(max_examples=30)
@given(case=lane_artifacts(), affected=st.sets(st.sampled_from(["e_0", "e_1", "e_2"])))
def test_lane_artifacts_are_inside_only_when_every_position_is_on_the_lane(case, affected):
    """302ab165, f6b4447b: lane-bound artifacts are checked against the candidate lane length, each one counted.

    A negative position counts back from the lane end and friendlyPos excuses nothing. An artifact on a
    missing lane is outside. A multi-lane artifact stays unchecked and can never read as a pass. The status is
    blocked exactly when one artifact is outside, and the artifact file keeps its bytes.
    """
    lengths, additional, verdicts = case
    net = ET.Element("net")
    edge = ET.SubElement(net, "edge", {"id": "e"})
    for lane, length in lengths.items():
        ET.SubElement(edge, "lane", {"id": lane, "length": str(length)})
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "detectors.add.xml"
        path.write_bytes(ET.tostring(additional))
        saved = path.read_bytes()
        report = check_lane_artifact_positions(net, [path], affected)
        assert path.read_bytes() == saved
    assert [row["inside"] for row in report["artifacts"]] == verdicts
    assert report["outside_count"] == verdicts.count(False) and report["unchecked_count"] == verdicts.count(None)
    assert report["checked_count"] == len(verdicts) - verdicts.count(None)
    assert (report["status"] == "blocked") == (False in verdicts)
    assert (report["status"] == "pass") == (bool(verdicts) and set(verdicts) == {True})
    assert (report["status"] == "not_applicable") == (not verdicts)
    assert all(row["lane_coordinates_changed"] == (row["lane_id"] in affected)
               for row in report["artifacts"] if row["lane_id"] is not None)


@given(count=st.integers(1, 3), order=st.data(), phases=st.tuples(st.integers(0, 9), st.integers(0, 9)))
def test_green_conflicts_are_inherited_by_physical_turn_pair_not_by_position(count, order, phases):
    """48a0af92: a protected-green conflict is new only when its physical turn pair was not in the source.

    The same junction, controller, program and turn pair is inherited whatever the order of connections in the
    file, the order inside the finding, the phase number, or the declared renumbering of the edited road's
    lanes. A pair on another lane is new. Without candidate findings the source is not audited.
    """
    lanes = count + 1
    before, after = ET.Element("net"), ET.Element("net")
    for lane in range(lanes):
        ET.SubElement(before, "connection", {"from": "road", "fromLane": str(lane), "to": "x", "toLane": "0"})
    ET.SubElement(before, "connection", {"from": "b", "fromLane": "0", "to": "y", "toLane": "0"})
    remap = {("road", lane): ("road", lane + 1) for lane in range(lanes)}
    rows = [{"from": "road", "fromLane": str(lane + 1), "to": "x", "toLane": "0", "linkIndex": str(lane)} for lane in range(lanes)]
    rows.append({"from": "b", "fromLane": "0", "to": "y", "toLane": "0"})
    shuffled = list(order.draw(st.permutations(range(len(rows)))))
    for index in shuffled:
        ET.SubElement(after, "connection", rows[index])
    old = {"junction_id": "j", "controller_id": "j", "program_id": "0", "phase_index": phases[0],
           "connection_indices": [0, lanes]}
    same = {**old, "phase_index": phases[1], "connection_indices": [shuffled.index(lanes), shuffled.index(0)]}
    other = {**old, "connection_indices": [shuffled.index(1), shuffled.index(lanes)]}
    audit = {"tls_link_binding_audit": {"protected_green_foe_conflicts": [old]}}
    with mock.patch.object(edits, "audit_network_connection_mode", return_value=audit) as audited:
        result = _classify_protected_green_conflicts(before, after, [same, other], remap)
        assert (result["inherited"], result["new"]) == ([same], [other])
        unmapped = _classify_protected_green_conflicts(before, after, [same], {})
        assert (unmapped["inherited"], unmapped["new"]) == ([], [same])
        calls = audited.call_count
        empty = _classify_protected_green_conflicts(before, after, [], remap)
        assert (empty["inherited"], empty["new"]) == ([], []) and audited.call_count == calls


def _fixed_network():
    root = ET.Element("net", {"version": VERSION})
    for name, first, last, count in (("in", "a", "b", 2), ("road", "b", "c", 2), ("out", "c", "d", 1)):
        edge = _edge(name, ["passenger"] * count, **{"from": first, "to": last})
        for lane in edge:
            lane.set("length", "50")
        root.append(edge)
    for node in "abcd":
        ET.SubElement(root, "junction", {"id": node, "type": "priority"})
    ET.SubElement(root, "tlLogic", {"id": "c", "type": "static", "programID": "0"}).append(
        ET.Element("phase", {"duration": "10", "state": "GG"}))
    ET.SubElement(root, "connection", {"from": "in", "fromLane": "0", "to": "road", "toLane": "0", "dir": "s"})
    ET.SubElement(root, "connection", {"from": "road", "fromLane": "0", "to": "out", "toLane": "0", "tl": "c",
                                       "linkIndex": "0", "dir": "t"})
    return root


scalars = st.one_of(st.none(), st.booleans(), st.integers(-3, 5), st.just(10 ** 400), st.floats(allow_nan=True),
                    st.sampled_from(["", "a", "b", "c", "in", "road", "out", "in_0", "road_1", "left", "passenger",
                                     "preserve", "nan", "1e999"]))
KEYS = sorted(set().union(*edits._PARAMETERS.values()) | {"source", "target", "linkIndex", "tl", "x"})
junk = st.recursive(scalars, lambda children: st.one_of(
    st.lists(children, max_size=4), st.dictionaries(st.sampled_from(KEYS), children, max_size=5)), max_leaves=10)


@given(kind=st.sampled_from([*SCOPED_EDIT_TYPES, "unknown_edit", None]), params=st.one_of(junk, st.dictionaries(
    st.sampled_from(KEYS), junk, max_size=6)), with_network=st.booleans())
def test_edit_validation_reports_malformed_requests_instead_of_raising(kind, params, with_network):
    """4041a90f, 36265b83, de53ba84, 1afcd37c: a malformed typed edit is a reported error, never a crash.

    Whatever JSON a request carries, validation returns a list of `invalid_scoped_edit` records, and an edit
    type outside the published list is always rejected. The network it is checked against is not modified.
    """
    root = _fixed_network() if with_network else None
    saved = ET.tostring(root) if with_network else None
    errors = validate_scoped_operation({"id": "edit", "operation": kind, "params": params}, root)
    assert isinstance(errors, list) and len(errors) <= 1
    assert all(row["code"] == "invalid_scoped_edit" and row["operation_id"] == "edit" for row in errors)
    if kind not in SCOPED_EDIT_TYPES or not isinstance(params, dict):
        assert errors
    if with_network:
        assert ET.tostring(root) == saved


@given(members=st.lists(st.sampled_from("abcd"), min_size=2, max_size=3, unique=True),
       target=st.sampled_from(["a", "b", "c", "d", "signal", "fresh"]), policy=st.sampled_from([None, "preserve", "rebuild_diagnostic"]))
def test_a_join_never_reuses_a_node_or_rebuilt_controller_id(members, target, policy):
    """de53ba84: a join target must be a new node id, and a rebuilt signal must get a new controller id.

    A target equal to any source node, member or not, is rejected. With a diagnostic signal rebuild a target
    equal to an existing controller is rejected too; without a rebuild that name is not the reason for refusal.
    """
    root = _fixed_network()
    ET.SubElement(root, "tlLogic", {"id": "signal", "type": "static", "programID": "0"})
    params = {"node_ids": members, "join_id": target, **({"signal_policy": policy} if policy else {})}
    errors = validate_scoped_operation({"id": "join", "operation": "join_junctions", "params": params}, root)
    collision = target in "abcd" or target == "signal" and policy == "rebuild_diagnostic"
    assert any("new target node ID" in row["detail"] for row in errors) == collision


@st.composite
def pedestrian_facilities(draw):
    """Crossings and walking areas of one junction with their lane links, plus a reordered copy."""
    roads = ["north", "south", "east"]
    crossings = {f":j_c{index}": draw(st.lists(st.sampled_from(roads), min_size=1, max_size=3, unique=True))
                 for index in range(draw(st.integers(1, 2)))}
    areas = [f":j_w{index}" for index in range(draw(st.integers(1, 3)))]
    pairs = [(area, crossing) for area in areas for crossing in crossings]
    links = draw(st.lists(st.tuples(st.sampled_from(pairs), st.booleans()), unique=True, max_size=4))

    def build(crossed_order, link_order, edge_order):
        root = ET.Element("net", {"version": VERSION})
        elements = []
        for name, crossed in crossings.items():
            edge = ET.Element("edge", {"id": name, "function": "crossing", "crossingEdges": " ".join(crossed_order(crossed))})
            ET.SubElement(edge, "lane", {"id": f"{name}_0", "index": "0", "allow": "pedestrian"})
            elements.append(edge)
        for name in areas:
            edge = ET.Element("edge", {"id": name, "function": "walkingarea"})
            ET.SubElement(edge, "lane", {"id": f"{name}_0", "index": "0", "allow": "pedestrian"})
            elements.append(edge)
        root.extend(edge_order(elements))
        for (area, crossing), outward in link_order(links):
            first, last = (area, crossing) if outward else (crossing, area)
            ET.SubElement(root, "connection", {"from": first, "fromLane": "0", "to": last, "toLane": "0"})
        return root

    plain = build(list, list, list)
    mixed = build(lambda values: draw(st.permutations(values)) + values[:1], lambda values: draw(st.permutations(values)),
                  lambda values: draw(st.permutations(values)))
    return plain, mixed, crossings, links, build


@given(case=pedestrian_facilities(), data=st.data())
def test_pedestrian_facility_structure_ignores_order_and_sees_every_real_change(case, data):
    """1974a6d9, af18eabd, 8a2d7569: a pedestrian facility is its id, lanes, crossed roads and lane neighbors.

    The order of crossed roads, of connections and of edges in the file does not change the inventory. A
    crossing that crosses another set of roads, a walking area with another neighbor, and a missing facility
    each change exactly the facility concerned.
    """
    from astra_sumo.core.network.network_edit_applicability import _pedestrian_facility_inventory

    plain, mixed, crossings, links, build = case
    inventory = _pedestrian_facility_inventory(plain)
    assert _pedestrian_facility_inventory(mixed) == inventory
    assert set(inventory) == {edge.get("id") for edge in plain.findall("edge")}
    name = data.draw(st.sampled_from(sorted(crossings)))
    other = deepcopy(plain)
    crossed = set(crossings[name])
    crossed ^= {data.draw(st.sampled_from(["north", "south", "east", "west"]))}
    other.find(f"edge[@id='{name}']").set("crossingEdges", " ".join(sorted(crossed)))
    changed = _pedestrian_facility_inventory(other)
    assert {key for key in inventory if inventory[key] != changed[key]} == {name}
    if links:
        (area, crossing), outward = data.draw(st.sampled_from(links))
        without = build(list, lambda values: [row for row in values if row != ((area, crossing), outward)], list)
        fewer = _pedestrian_facility_inventory(without)
        assert {key for key in inventory if inventory[key] != fewer[key]} == {area}
    gone = deepcopy(plain)
    victim = gone.find(f"edge[@id='{name}']")
    for row in [row for row in gone.findall("connection") if name in (row.get("from"), row.get("to"))]:
        gone.remove(row)
    gone.remove(victim)
    assert name not in _pedestrian_facility_inventory(gone)


def _drivable(root):
    """Give the three-road test network the geometry, junctions and frame of a saved SUMO network."""
    root.set("junctionLinkDetail", "5")
    root.insert(0, ET.Element("location", {"netOffset": "0.00,0.00", "convBoundary": "0,0,300,0",
                                           "origBoundary": "0,0,300,0", "projParameter": "!"}))
    ends = {"in": ("a", "j", 0), "road": ("j", "k", 100), "out": ("k", "b", 200)}
    for edge in root.findall("edge"):
        first, last, x = ends[edge.get("id")]
        edge.set("from", first)
        edge.set("to", last)
        for index, lane in enumerate(edge.findall("lane")):
            y = -1.6 - 3.2 * index
            lane.attrib.update(speed="13.89", length="100.00", shape=f"{x:.2f},{y:.2f} {x + 100:.2f},{y:.2f}")
    for node, x in (("a", 0), ("j", 100), ("k", 200), ("b", 300)):
        incoming = " ".join(lane.get("id") for edge in root.findall("edge") if edge.get("to") == node for lane in edge)
        ET.SubElement(root, "junction", {"id": node, "type": "priority", "x": f"{x:.2f}", "y": "0.00", "incLanes": incoming,
                                         "intLanes": "", "shape": f"{x:.2f},0.00 {x:.2f},-9.60 {x - 1:.2f},-9.60 {x - 1:.2f},0.00"})
    for row in root.findall("connection"):
        row.attrib.update(dir="s", state="M")
        for key in ("shape", "tl", "linkIndex"):
            row.attrib.pop(key, None)
    return root


@st.composite
def typed_edits(draw):
    """A saved three-road network and one typed edit for it; some lane-count requests are invalid on purpose."""
    root, roads, lane_count = draw(lane_count_networks())
    _drivable(root)
    lanes = [lane.get("id") for lane in root.iter("lane")]
    kind = draw(st.sampled_from(["set_lane_width", "set_speed", "set_lane_permissions", "move_stop_line", "set_lane_count",
                                 "delete_lane_connection", "set_edge_shape", "set_junction_shape"]))
    if kind == "delete_lane_connection" and not root.findall("connection"):
        kind = "set_speed"
    number = st.integers(100, 4000).map(lambda value: value / 100)
    if kind == "set_lane_count":
        params = lane_count
    elif kind == "delete_lane_connection":
        row = draw(st.sampled_from(root.findall("connection")))
        params = {"from": row.get("from"), "fromLane": int(row.get("fromLane")), "to": row.get("to"), "toLane": int(row.get("toLane"))}
    elif kind == "set_edge_shape":
        params = {"edge_id": draw(st.sampled_from(sorted(roads))), "shape": [[0.0, 0.0], [50.0, draw(number)], [100.0, 0.0]]}
    elif kind == "set_junction_shape":
        params = {"node_id": draw(st.sampled_from("jk")), "shape": [[0.0, 0.0], [draw(number), 0.0], [0.0, draw(number)]]}
    else:
        value = {"set_lane_width": ("width_m", draw(number)), "set_speed": ("speed_m_s", draw(number)),
                 "move_stop_line": ("end_offset_m", draw(number)), "set_lane_permissions": ("allow", draw(st.sampled_from(MODE_SETS)))}[kind]
        params = {"lane_id": draw(st.sampled_from(lanes)), value[0]: value[1]}
    return root, {"id": "edit-1", "operation": kind, "params": params}


def _tree(folder):
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


@settings(max_examples=40)
@given(case=typed_edits(), mode=st.sampled_from(["explore", "release"]), stale=st.booleans())
def test_an_edit_plan_never_writes_outside_its_new_directory_or_over_a_file(case, mode, stale):
    """2de375da, a7e8a95f, 61e27237, 91254d68: planning an edit leaves every input as it was.

    The source and the evidence keep their bytes, every written file is new and inside the output directory,
    and each recorded hash is the hash of its file. Every netconvert plan carries its conversion input, and a
    lane-count or connection edit converts a geometry-frozen copy, never the source. A second plan into the
    same directory, a candidate at the source path and an output directory around the source are refused
    without a write. A stale evidence hash stops a release plan and is recorded by an explore plan. An edit
    that validation rejects writes nothing.
    """
    from astra_sumo.core.candidate_contracts import file_sha256

    root, operation = case
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        source, evidence, output = folder / "in" / "source.net.xml", folder / "in" / "note.txt", folder / "out"
        source.parent.mkdir()
        output.mkdir()
        source.write_bytes(ET.tostring(root))
        evidence.write_text("field note", encoding="utf-8")
        declared = "0" * 64 if stale else file_sha256(evidence)
        operation = {**operation, "evidence": [{"path": str(evidence), "sha256": declared}]}
        inputs = _tree(folder)

        def plan(target=output, candidate=None):
            return edits.write_scoped_edit_plan(
                root=ET.parse(source).getroot(), operation=operation, source_file=source,
                candidate_file=candidate or target / "candidate.net.xml", output_dir=target, prefix="p",
                netconvert_binary="netconvert", mode=mode)

        invalid = validate_scoped_operation(operation, ET.parse(source).getroot())
        try:
            result = plan()
        except ValueError:
            assert invalid or stale and mode == "release"
            assert _tree(folder) == inputs
            return
        assert not invalid and not (stale and mode == "release")
        written = _tree(folder)
        assert {key: written[key] for key in inputs} == inputs
        assert all(key.startswith("out/") for key in written.keys() - inputs.keys())
        assert "out/candidate.net.xml" not in written
        assert result["source"] == {"path": str(source), "sha256": file_sha256(source)}
        assert result["evidence_sources"] == [{"path": str(evidence), "sha256": file_sha256(evidence), "declared_sha256": declared}]
        for record in result["patches"].values():
            assert Path(record["path"]).parent == output.resolve() and file_sha256(Path(record["path"])) == record["sha256"]
        saved = json.loads(result["plan_file"].read_text(encoding="utf-8"))
        assert saved == json.loads(json.dumps({key: value for key, value in result.items() if key != "plan_file"}))
        kind = operation["operation"]
        nodes = {node.get("id") for node in root.findall("junction")}
        assert set(result["mutable_junction_ids"]) <= nodes and set(result["mutable_edge_ids"]) <= {"in", "road", "out"}
        if result["materialization_method"] == "netconvert":
            local = result["local_conversion"]
            used = Path(result["command"][result["command"].index("--sumo-net-file") + 1])
            assert used == source.resolve() or used.parent == output.resolve()
            if "input" in local:
                assert Path(local["input"]["path"]) == used and file_sha256(used) == local["input"]["sha256"]
            if kind in {"set_lane_count", "delete_lane_connection"}:
                frozen = result["geometry_frozen_input"]
                assert used == Path(frozen["frozen_input"]["path"]) and used != source.resolve()
                assert frozen["source"] == local["unfrozen_input"]
                assert frozen["mutable_edge_ids"] == (["road"] if kind == "set_lane_count" else [])
        else:
            assert result["command"] == [] and kind in {"set_lane_permissions", "set_speed", "move_stop_line"}
        for refused in (lambda: plan(), lambda: plan(folder / "other", source), lambda: plan(folder)):
            try:
                refused()
            except (ValueError, FileExistsError):
                assert _tree(folder) == written
            else:
                raise AssertionError("a plan overwrote or enclosed an input")


seed_lists = st.one_of(
    st.lists(st.integers(-5, -1), min_size=1, max_size=2), st.lists(st.integers(0, 3), min_size=4, max_size=5),
    st.sampled_from([[True], [1.0], ["42"], [None], [7, 7]]))


@settings(max_examples=25)
@given(case=typed_edits(), seeds=seed_lists, option=st.sampled_from(["seeds", "trips", "facts", "artifacts", "mode", "existing"]))
def test_refused_verification_options_write_nothing(case, seeds, option):
    """f6b4447b, 65045f20: an exploration-only option or a malformed seed list is refused before any work.

    Release refuses seeds, fixed trips, lane artifacts and a fact table; explore refuses seeds that are not
    distinct nonnegative integers and trips for a seed it does not run; an unknown mode and an existing output
    directory are refused. In every case no file is written and the ledger and source keep their bytes.
    """
    from astra_sumo.core.network.network_edit_applicability import verify_network_edit

    root, operation = case
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        source, ledger, extra = folder / "source.net.xml", folder / "ledger.json", folder / "extra.xml"
        source.write_bytes(ET.tostring(root))
        extra.write_text("<additional/>", encoding="utf-8")
        ledger.write_text(json.dumps({"source_net_file": str(source), "operations": [operation]}), encoding="utf-8")
        inputs = _tree(folder)
        release = {"seeds": {"routeability_seeds": tuple(seeds)}, "trips": {"routeability_trip_files": {42: extra}},
                   "facts": {"facts_file": extra}, "artifacts": {"lane_artifact_files": [extra]},
                   "mode": {"mode": "final"}, "existing": {"output_dir": folder}}[option]
        explore = {"seeds": {"routeability_seeds": tuple(seeds)}, "trips": {"routeability_trip_files": {41: extra}},
                   "existing": {"output_dir": folder}}.get(option)
        for options in ({"mode": "release", **release}, {"mode": "explore", **explore} if explore else None):
            if options is None:
                continue
            try:
                verify_network_edit(**{"ledger_file": ledger, "output_dir": folder / "run", **options})
            except ValueError:
                assert _tree(folder) == inputs
            else:
                raise AssertionError(f"accepted {options}")
